"""
Image-Morph Installer
Modes: --clean / --check
FFmpeg options: prebuilt download OR guided optimized compile (CPU+Vulkan)
All detections written to data/constants.ini
"""

import os
import sys
import subprocess
import urllib.request
import zipfile
import shutil
import configparser
import time
import argparse
import platform
import re
import threading
import queue
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
VENV = ROOT / "VENV"
OUTPUT = ROOT / "output"
TEMP = ROOT / "temp"

# FFmpeg is compiled here instead of under ROOT. Windows' 260-char MAX_PATH
# limit is easy to hit once FFmpeg's object-file tree (deeply nested
# libavcodec/x86/... paths) is combined with a long install path like
# "C:\Media_Files\Image-Morph\Image-Moph_v0.02\...". A short, fixed,
# top-level path avoids that no matter where the app itself is installed,
# and it persists across clean/reinstalls of the app folder.
TEMP_COMPILE_ROOT = Path(r"C:\TEMP_COMPILE")

# Current known-good URLs (Aug 2026)
FFMPEG_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_7Z  = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.7z"
FFMPEG_GIT_7Z = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-git-essentials.7z"
FFMPEG_SRC = "https://github.com/FFmpeg/FFmpeg/archive/refs/tags/n9.0.1.zip"
FFMPEG_SRC_TAG = "n9.0.1"  # git tag used for the automated compile path
YASM_URL = "https://www.tortall.net/projects/yasm/releases/yasm-1.3.0-win64.exe"
DLIB_MODEL_URL = "http://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2"
SPACY_MODEL = "en_core_web_sm"  # import / spacy.load name
# Models are NOT published on the default PyPI index as en-core-web-sm;
# they live as release assets on explosion/spacy-models. Pin the exact
# wheel that matches spacy 3.8.x (compatibility: >=3.8.0,<3.9.0).
SPACY_MODEL_WHL = (
    "https://github.com/explosion/spacy-models/releases/download/"
    "en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
)

# Pinned versions from a known-good clean install (Aug 2026). Exact pins
# prevent silent drift when PyPI pushes newer wheels that change APIs.
PIP_PACKAGES = {
    "pip": "26.2.1",
    "wheel": "0.48.0",
    "setuptools": "84.0.0",
    "packaging": "26.3",
}
REQUIRED_PACKAGES = [
    "opencv-python==5.0.0.93",
    "numpy==2.5.2",
    "scipy==1.18.1",
    "psutil==7.2.2",
    "spacy==3.8.16",
]
OPTIONAL_PACKAGES = [
    "py-cpuinfo==9.0.0",
    "dlib==20.0.1",
]


def run(cmd, cwd=None, check=True, capture=False):
    print(f"  > {' '.join(str(c) for c in cmd)}")
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=capture, text=True)


def ensure_dirs():
    for d in [DATA, OUTPUT, TEMP]:
        d.mkdir(parents=True, exist_ok=True)


def ensure_temp_compile_dir() -> Path:
    """Create (if needed) the short, fixed compile working directory."""
    TEMP_COMPILE_ROOT.mkdir(parents=True, exist_ok=True)
    return TEMP_COMPILE_ROOT


def venv_python():
    return str(VENV / "Scripts" / "python.exe")


def venv_exists() -> bool:
    return (VENV / "Scripts" / "python.exe").is_file()


# ---------------------------------------------------------------------------
# CPU / thread / feature detection (pure Python + optional helpers)
# ---------------------------------------------------------------------------

def detect_cpu_features() -> dict:
    """Detect logical cores and key SIMD features. Best-effort pure Python."""
    info = {
        "logical_cores": os.cpu_count() or 4,
        "avx": False,
        "avx2": False,
        "f16c": False,
        "fma": False,
        "sse4_2": False,
        "cpu_brand": platform.processor() or "unknown",
        "arch": platform.machine(),
    }

    # Try py-cpuinfo if present in VENV or system
    try:
        import cpuinfo
        ci = cpuinfo.get_cpu_info()
        flags = set(f.lower() for f in ci.get("flags", []))
        info["avx"] = "avx" in flags
        info["avx2"] = "avx2" in flags
        info["f16c"] = "f16c" in flags
        info["fma"] = "fma" in flags or "fma3" in flags
        info["sse4_2"] = "sse4_2" in flags or "sse4.2" in flags
        info["cpu_brand"] = ci.get("brand_raw", info["cpu_brand"])
        info["logical_cores"] = ci.get("count", info["logical_cores"])
        return info
    except Exception:
        pass

    # Fallback: Windows registry + simple heuristics for modern CPUs
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                 r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            brand, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            info["cpu_brand"] = brand.strip()
            winreg.CloseKey(key)
        except Exception:
            pass

        # Most Zen2 / Haswell+ CPUs have these; we mark them likely true
        # and let the user override later if needed. Runtime FFmpeg still
        # does its own cpuid.
        brand_l = info["cpu_brand"].lower()
        if any(x in brand_l for x in ("ryzen", "zen", "epyc", "threadripper",
                                      "core i", "xeon", "intel")):
            info["avx"] = True
            info["avx2"] = True
            info["f16c"] = True
            info["fma"] = True
            info["sse4_2"] = True

    return info


def calc_default_threads(logical_cores: int) -> int:
    """50% of cores, capped at 10, minimum 2, even number preferred."""
    t = max(2, min(10, logical_cores // 2))
    if t % 2:
        t -= 1
    return max(2, t)


def detect_vulkan() -> dict:
    """
    Best-effort multi-GPU Vulkan detection.
    Tries vulkaninfo --summary and full vulkaninfo; parses every GPUN: block.
    """
    vk = {
        "present": False,
        "api_version": "",
        "driver_version": "",
        "device_name": "",
        "devices": 0,
        "device_list": [],
        "selected_index": 0,
    }

    which = shutil.which("vulkaninfo")
    if not which:
        for candidate in [
            Path(os.environ.get("VULKAN_SDK", "")) / "Bin" / "vulkaninfo.exe",
        ]:
            if candidate.is_file():
                which = str(candidate)
                break
        if not which:
            sdk_root = Path(r"C:\VulkanSDK")
            if sdk_root.is_dir():
                for sub in sorted(sdk_root.glob("*/Bin/vulkaninfo.exe"), reverse=True):
                    which = str(sub)
                    break

    raw_outputs = []
    if which:
        for args in ([which, "--summary"], [which]):
            try:
                r = subprocess.run(args, capture_output=True, text=True, timeout=25)
                raw_outputs.append((r.stdout or "") + "\n" + (r.stderr or ""))
            except Exception:
                pass

    device_map = {}  # key -> {name, api, driver}

    def ingest(out: str):
        # Pattern A: GPU0: deviceName = ...
        current = None
        for line in out.splitlines():
            m_hdr = re.match(r"\s*(GPU\d+)\s*:\s*$", line, re.I)
            if m_hdr:
                current = m_hdr.group(1).upper()
                device_map.setdefault(current, {})
                continue
            m = re.match(r"\s*(GPU\d+)\s*:\s*(\w+)\s*=\s*(.+)", line, re.I)
            if m:
                gid = m.group(1).upper()
                key = m.group(2).lower()
                val = m.group(3).strip()
                device_map.setdefault(gid, {})
                if key in ("devicename", "device_name", "name"):
                    device_map[gid]["name"] = val
                elif key in ("apiversion", "api_version"):
                    device_map[gid]["api"] = val
                elif key in ("driverversion", "driver_version"):
                    device_map[gid]["driver"] = val
                continue
            # Inside a GPU block (indented key = value)
            if current:
                m2 = re.match(r"\s+(\w+)\s*=\s*(.+)", line)
                if m2:
                    key = m2.group(1).lower()
                    val = m2.group(2).strip()
                    if key in ("devicename", "device_name", "name"):
                        device_map[current]["name"] = val
                    elif key in ("apiversion", "api_version"):
                        device_map[current]["api"] = val
                    elif key in ("driverversion", "driver_version"):
                        device_map[current]["driver"] = val

        # Pattern B: standalone deviceName lines (count occurrences)
        names = re.findall(r"deviceName\s*=\s*(.+)", out, re.I)
        apis = re.findall(r"apiVersion\s*=\s*([0-9.]+)", out, re.I)
        drvs = re.findall(r"driverVersion\s*=\s*([^\n\r]+)", out, re.I)
        if names and not any(d.get("name") for d in device_map.values()):
            for i, name in enumerate(names):
                gid = f"GPU{i}"
                device_map.setdefault(gid, {})
                device_map[gid]["name"] = name.strip()
                if i < len(apis):
                    device_map[gid]["api"] = apis[i].strip()
                if i < len(drvs):
                    device_map[gid]["driver"] = drvs[i].strip()

    for out in raw_outputs:
        ingest(out)

    # Build ordered list GPU0, GPU1, ...
    ordered_keys = sorted(
        [k for k in device_map if re.match(r"GPU\d+$", k, re.I)],
        key=lambda x: int(re.sub(r"\D", "", x) or 0),
    )
    # Deduplicate by device name (prefer first occurrence)
    seen_names = set()
    device_list = []
    for k in ordered_keys:
        block = device_map[k]
        name = (block.get("name") or k).strip()
        # skip empty / generic duplicates
        key_name = name.lower()
        if key_name in seen_names:
            continue
        seen_names.add(key_name)
        device_list.append({
            "index": len(device_list),
            "name": name,
            "api": (block.get("api") or "").strip(),
            "driver": (block.get("driver") or "").strip(),
        })

    if device_list:
        vk["present"] = True
        vk["device_list"] = device_list
        vk["devices"] = len(device_list)
        vk["device_name"] = device_list[0]["name"]
        vk["api_version"] = device_list[0].get("api", "")
        vk["driver_version"] = device_list[0].get("driver", "")
        vk["selected_index"] = 0
    else:
        # DLL presence only
        for path in [
            Path(r"C:\Windows\System32\vulkan-1.dll"),
            Path(os.environ.get("VULKAN_SDK", "")) / "Bin" / "vulkan-1.dll",
        ]:
            if path.exists():
                vk["present"] = True
                vk["devices"] = 1
                vk["device_list"] = [{
                    "index": 0,
                    "name": "Vulkan device (name unknown – install Vulkan SDK for listing)",
                    "api": "",
                    "driver": "",
                }]
                vk["device_name"] = vk["device_list"][0]["name"]
                break

    return vk


def apply_vulkan_selection(vk: dict, index: int) -> dict:
    """Set selected device fields from device_list[index]."""
    devices = vk.get("device_list") or []
    if not devices:
        return vk
    index = max(0, min(int(index), len(devices) - 1))
    d = devices[index]
    vk["selected_index"] = index
    vk["device_name"] = d["name"]
    if d.get("api"):
        vk["api_version"] = d["api"]
    if d.get("driver"):
        vk["driver_version"] = d["driver"]
    return vk



def download_with_retries(url: str, dest: Path, desc: str, max_attempts: int = 6) -> bool:
    print(f"  Downloading {desc}...")
    print(f"    {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, max_attempts + 1):
        try:
            existing = dest.stat().st_size if dest.exists() else 0
            headers = {}
            mode = "wb"
            if existing > 1024 * 1024:  # only resume if >1 MB
                headers["Range"] = f"bytes={existing}-"
                mode = "ab"
                print(f"    Attempt {attempt}/{max_attempts} – resume from {existing:,} B")
            else:
                print(f"    Attempt {attempt}/{max_attempts}")

            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=90) as resp:
                if existing and resp.status == 200:
                    mode = "wb"
                    existing = 0
                total = resp.headers.get("Content-Length")
                if total is not None:
                    total = int(total) + (existing if mode == "ab" else 0)

                downloaded = existing
                with open(dest, mode) as f:
                    while True:
                        data = resp.read(256 * 1024)
                        if not data:
                            break
                        f.write(data)
                        downloaded += len(data)
                        if total:
                            pct = min(100, downloaded * 100 // total)
                            sys.stdout.write(f"\r    {downloaded:,}/{total:,} ({pct}%)   ")
                            sys.stdout.flush()
                print()

            final = dest.stat().st_size
            if total and final < total * 0.97:
                print(f"    Incomplete ({final:,} < {total:,}). Retry...")
                continue
            print(f"  OK – {final:,} bytes")
            return True
        except Exception as e:
            print(f"    Error: {e}")
            if attempt < max_attempts:
                time.sleep(attempt * 2)
            else:
                print(f"  FAILED after {max_attempts} attempts")
                return False
    return False


# ---------------------------------------------------------------------------
# Package / model helpers
# ---------------------------------------------------------------------------

def _pkg_base(name: str) -> str:
    """Strip ==version / >=version pins so we can map to import names."""
    return re.split(r"[<=>!~]", name, maxsplit=1)[0].strip()


def package_installed(name: str) -> bool:
    if not venv_exists():
        return False
    base = _pkg_base(name)
    import_map = {"opencv-python": "cv2", "numpy": "numpy", "scipy": "scipy",
                  "psutil": "psutil", "spacy": "spacy", "dlib": "dlib",
                  "py-cpuinfo": "cpuinfo"}
    mod = import_map.get(base, base)
    try:
        r = subprocess.run([venv_python(), "-c", f"import {mod}"],
                           capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def spacy_model_present() -> bool:
    if not venv_exists():
        return False
    try:
        r = subprocess.run(
            [venv_python(), "-c", f"import spacy; spacy.load('{SPACY_MODEL}')"],
            capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def ffmpeg_present() -> str:
    for c in [DATA / "ffmpeg" / "bin" / "ffmpeg.exe",
              DATA / "ffmpeg" / "ffmpeg.exe"]:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg") or ""


def dlib_model_present() -> bool:
    return (DATA / "shape_predictor_68_face_landmarks.dat").is_file()


# ---------------------------------------------------------------------------
# VENV + packages
# ---------------------------------------------------------------------------

def create_venv(force: bool = False):
    print("\n=== Virtual environment ===")
    if venv_exists() and not force:
        print("  VENV already exists.")
        return
    if force and VENV.exists():
        print("  Removing existing VENV...")
        shutil.rmtree(VENV, ignore_errors=True)
    print("  Creating VENV...")
    run([sys.executable, "-m", "venv", str(VENV)])
    print("  VENV ready.")


def install_packages(force: bool = False):
    print("\n=== Python packages ===")
    if not venv_exists():
        print("  ERROR: VENV missing.")
        return

    # Pin the packaging toolchain itself so later installs are reproducible.
    print("  Upgrading pip / wheel / setuptools (pinned)...")
    tool_specs = [
        f"pip=={PIP_PACKAGES['pip']}",
        f"wheel=={PIP_PACKAGES['wheel']}",
        f"setuptools=={PIP_PACKAGES['setuptools']}",
        f"packaging=={PIP_PACKAGES['packaging']}",
    ]
    run([venv_python(), "-m", "pip", "install", "--upgrade", *tool_specs])

    # Optional helper for better CPU detection (pinned).
    cpuinfo_spec = next((p for p in OPTIONAL_PACKAGES if p.startswith("py-cpuinfo")), "py-cpuinfo")
    try:
        run([venv_python(), "-m", "pip", "install", cpuinfo_spec], check=False)
    except Exception:
        pass

    for pkg in REQUIRED_PACKAGES:
        if package_installed(pkg) and not force:
            print(f"  {_pkg_base(pkg)}: already installed")
            continue
        print(f"  Installing {pkg}...")
        try:
            run([venv_python(), "-m", "pip", "install", pkg])
        except subprocess.CalledProcessError:
            print(f"  WARNING: failed to install {pkg}")

    dlib_spec = next((p for p in OPTIONAL_PACKAGES if p.startswith("dlib")), "dlib")
    if package_installed("dlib") and not force:
        print("  dlib: already installed")
    else:
        print(f"  Attempting dlib (optional, pinned {dlib_spec})...")
        try:
            run([venv_python(), "-m", "pip", "install", dlib_spec], check=False)
        except Exception:
            print("  dlib skipped.")

    if spacy_model_present() and not force:
        print(f"  spaCy model '{SPACY_MODEL}': present")
    else:
        print(f"  Installing spaCy model en_core_web_sm-3.8.0 (pinned wheel)...")
        try:
            # Single path only: pinned GitHub release wheel. Models are not on
            # the default PyPI index, so pip install en-core-web-sm==… fails
            # with "from versions: none". No alternate download command.
            run([venv_python(), "-m", "pip", "install", SPACY_MODEL_WHL], check=False)
            if not spacy_model_present():
                print("  spaCy model wheel not available – simple label merge will be used.")
        except Exception:
            print("  spaCy model install failed – simple label merge will be used.")


# ---------------------------------------------------------------------------
# FFmpeg prebuilt
# ---------------------------------------------------------------------------

def extract_archive(archive: Path, dest_dir: Path) -> bool:
    """Extract zip or 7z. For 7z tries py7zr or 7z.exe."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive, "r") as z:
            z.extractall(dest_dir)
        return True

    # .7z
    # 1. py7zr
    try:
        import py7zr
        with py7zr.SevenZipFile(archive, mode="r") as z:
            z.extractall(path=dest_dir)
        return True
    except ImportError:
        pass
    except Exception as e:
        print(f"  py7zr failed: {e}")

    # 2. 7z.exe on PATH or common locations
    seven = shutil.which("7z") or shutil.which("7za")
    if not seven:
        for p in [r"C:\Program Files\7-Zip\7z.exe",
                  r"C:\Program Files (x86)\7-Zip\7z.exe"]:
            if Path(p).is_file():
                seven = p
                break
    if seven:
        r = subprocess.run([seven, "x", str(archive), f"-o{dest_dir}", "-y"],
                           capture_output=True, text=True)
        return r.returncode == 0

    print("  Need 7-Zip or 'pip install py7zr' to extract .7z files.")
    return False


def install_ffmpeg_prebuilt(force: bool = False) -> str:
    print("\n=== FFmpeg (pre-built essentials) ===")
    existing = ffmpeg_present()
    if existing and not force:
        print(f"  Already present: {existing}")
        return existing

    if force:
        ffdir = DATA / "ffmpeg"
        if ffdir.exists():
            shutil.rmtree(ffdir, ignore_errors=True)
        for f in DATA.glob("ffmpeg*"):
            if f.is_file():
                f.unlink(missing_ok=True)

    # Prefer zip (no extra tools needed)
    zip_path = DATA / "ffmpeg-essentials.zip"
    ok = download_with_retries(FFMPEG_ZIP, zip_path, "FFmpeg essentials (.zip)")
    archive = zip_path
    if not ok:
        print("  ZIP failed – trying .7z ...")
        seven_path = DATA / "ffmpeg-essentials.7z"
        ok = download_with_retries(FFMPEG_7Z, seven_path, "FFmpeg essentials (.7z)")
        archive = seven_path
    if not ok:
        print("  Release failed – trying git essentials .7z ...")
        git_path = DATA / "ffmpeg-git-essentials.7z"
        ok = download_with_retries(FFMPEG_GIT_7Z, git_path, "FFmpeg git essentials")
        archive = git_path

    if not ok:
        print("  All download attempts failed.")
        print("  Manual: https://www.gyan.dev/ffmpeg/builds/")
        print("  Extract so that data\\ffmpeg\\bin\\ffmpeg.exe exists.")
        return ""

    print("  Extracting...")
    tmp = DATA / "_ffmpeg_extract"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    if not extract_archive(archive, tmp):
        return ""

    # Find the folder that contains bin/ffmpeg.exe
    extracted = None
    for root, dirs, files in os.walk(tmp):
        if "ffmpeg.exe" in files and Path(root).name.lower() == "bin":
            extracted = Path(root).parent
            break
    if not extracted:
        # fallback: first top-level dir
        for item in tmp.iterdir():
            if item.is_dir():
                extracted = item
                break

    ffdir = DATA / "ffmpeg"
    if extracted:
        if ffdir.exists():
            shutil.rmtree(ffdir, ignore_errors=True)
        extracted.rename(ffdir)
    shutil.rmtree(tmp, ignore_errors=True)
    archive.unlink(missing_ok=True)

    exe = ffdir / "bin" / "ffmpeg.exe"
    if exe.is_file():
        print(f"  FFmpeg ready: {exe}")
        return str(exe)
    print("  Extraction finished but ffmpeg.exe not found where expected.")
    return ""


# ---------------------------------------------------------------------------
# FFmpeg compile path (guided)
# ---------------------------------------------------------------------------

def _tail(path: Path, n: int = 40) -> str:
    """Return the last n lines of a text file (for printing inline on failure)."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:]) if lines else "(log is empty)"
    except Exception as e:
        return f"(could not read {path}: {e})"


def _posix_path(p: Path) -> str:
    """Convert a Windows path to the MSYS2/posix form bash expects (C:\\x -> /c/x)."""
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _run_msys_bash(bash_exe: Path, subsystem: str, script: str, log_path: Path, timeout: int) -> bool:
    """
    Run a script inside the MSYS2 environment (ucrt64/mingw64 subsystem) via a
    headless bash.exe -lc invocation (NOT the msys2.exe interactive launcher --
    that one just opens a terminal window and takes no useful CLI args, which
    is why running "msys2 --help" from cmd does nothing visible).
    Output streams live to the console AS IT HAPPENS (line by line) and is
    also appended to log_path, so a 30-90 minute build is watchable in real
    time instead of only visible after the fact. Returns True on exit code 0.
    """
    env = os.environ.copy()
    env["MSYSTEM"] = subsystem.upper()
    env["CHERE_INVOKING"] = "1"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"  $ {script}")
    try:
        with open(log_path, "a", encoding="utf-8", errors="replace") as logf:
            logf.write(f"\n$ {script}\n")
            logf.flush()
            # stdin=DEVNULL is critical: if the real console stays attached as
            # stdin, pacman still prints "Proceed with installation? [Y/n]"
            # and can block waiting for a keypress even with --noconfirm.
            proc = subprocess.Popen(
                [str(bash_exe), "-lc", script], env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )

            # Reading proc.stdout directly would block the timeout check
            # whenever the build goes quiet, so a background thread feeds
            # lines into a queue that the main loop can poll against time.
            q = queue.Queue()

            def _reader():
                for line in iter(proc.stdout.readline, ""):
                    q.put(line)
                q.put(None)

            t = threading.Thread(target=_reader, daemon=True)
            t.start()

            start = time.time()
            while True:
                try:
                    line = q.get(timeout=1.0)
                except queue.Empty:
                    if time.time() - start > timeout:
                        proc.kill()
                        msg = f"!!! TIMED OUT after {timeout}s"
                        print(f"    {msg}")
                        logf.write(f"\n{msg}\n")
                        return False
                    continue
                if line is None:
                    break
                line = line.rstrip("\n")
                print(f"    {line}")
                logf.write(line + "\n")
                logf.flush()

            proc.wait()
        return proc.returncode == 0
    except Exception as e:
        print(f"    !!! EXCEPTION: {e}")
        with open(log_path, "a", encoding="utf-8") as logf:
            logf.write(f"\n!!! EXCEPTION: {e}\n")
        return False


def install_ffmpeg_compile(cpu: dict, vulkan: dict) -> str:
    print("\n=== FFmpeg (compile optimized – advanced) ===")
    print("  This path builds FFmpeg from source with Vulkan + CPU-optimized flags.")
    print("  This can take 20-90+ minutes depending on your machine.")
    print()

    # Record recommended configure flags
    flags = ["--enable-gpl", "--enable-version3", "--enable-runtime-cpudetect",
             "--enable-x86asm", "--disable-debug", "--enable-static",
             "--disable-shared",
             # --enable-static/--disable-shared above only govern FFmpeg's
             # OWN libraries (libavcodec etc.). MSYS2/MinGW still links
             # several small external deps (bzip2, iconv, lzma, libgcc's
             # exception-handling runtime, ...) dynamically by default,
             # which is why a built ffmpeg.exe runs fine inside the MSYS2
             # shell but fails elsewhere with "DLL not found". These two
             # flags tell the linker/pkg-config to prefer static archives
             # for those deps where MSYS2 actually ships one; whatever
             # still ends up dynamic gets bundled alongside ffmpeg.exe
             # after the build (see the DLL-bundling step below).
             "--extra-ldflags=-static", "--pkg-config-flags=--static"]
    if cpu.get("avx2"):
        flags += ["--enable-avx2", "--enable-fma3"]
    elif cpu.get("avx"):
        flags += ["--enable-avx"]
    # Always enable libx264 so the same binary can software-encode when the
    # selected GPU lacks Vulkan Video encode (common on older cards such as
    # RX 470 / GTX 1060, which expose Vulkan for compute/display but not
    # VK_KHR_video_encode_h264). Vulkan remains enabled for GPUs that do
    # support hardware encode.
    flags += ["--enable-libx264"]
    if vulkan.get("present"):
        flags += ["--enable-vulkan"]
        # glslc/shaderc (already installed via MSYS2, confirmed on PATH by
        # the diagnosis screen) is a build-time tool FFmpeg's own build
        # scripts shell out to for compiling embedded Vulkan filter shaders
        # to SPIR-V -- it's auto-detected via PATH, not a configure flag.
        # (There is no "--enable-libshaderc" option; configure rejects it
        # as unknown, same as the earlier --enable-fma issue.)
        print("  Vulkan detected – enabling Vulkan backend + libx264 software fallback.")
    else:
        print("  No Vulkan – enabling libx264 software encode.")

    print("  Configure line for your machine:")
    print()
    print("  ./configure " + " \\\n            ".join(flags))
    print()
    threads = calc_default_threads(cpu["logical_cores"])
    print("  Build threads: make -j" + str(threads))
    print()

    # Check for MSYS2 (PATH + common locations)
    msys_bash = find_msys2_bash()
    msys_root = find_msys2_root()
    if msys_bash is None:
        print("  MSYS2 not found (checked PATH and common install dirs).")
        print("  To compile yourself:")
        print("    1. Install MSYS2 from https://www.msys2.org/")
        print("    2. In MSYS2 UCRT64 shell:")
        print("       pacman -S --needed base-devel mingw-w64-ucrt-x86_64-toolchain \\")
        print("                         mingw-w64-ucrt-x86_64-nasm mingw-w64-ucrt-x86_64-vulkan-devel \\")
        print("                         mingw-w64-ucrt-x86_64-shaderc mingw-w64-ucrt-x86_64-x264 git")
        print("    3. git clone --branch " + FFMPEG_SRC_TAG + " --depth 1 https://github.com/FFmpeg/FFmpeg.git")
        print("    4. Run the configure line above, then make -jN")
        print("  After building, copy ffmpeg.exe into data\\ffmpeg\\bin\\")
        print("  Or: return to the FFmpeg Options menu and choose 'Download for CPU'.")
        return ""

    subsystem = "ucrt64" if (msys_root / "ucrt64" / "bin").is_dir() else "mingw64"
    print(f"  MSYS2 detected: {msys_root}  (using {subsystem})")

    compile_root = ensure_temp_compile_dir()
    print(f"  Compiling in: {compile_root}  (kept short to avoid MAX_PATH issues)")
    log_path = compile_root / "build.log"
    log_path.unlink(missing_ok=True)

    pkg_prefix = "mingw-w64-ucrt-x86_64" if subsystem == "ucrt64" else "mingw-w64-x86_64"
    print("  Syncing MSYS2 package database...")
    # Always non-interactive. --disable-download-timeout avoids the common
    # "Operation too slow" mirror abort on large toolchain deps.
    _run_msys_bash(
        msys_bash, subsystem,
        "pacman -Sy --noconfirm --noprogressbar --disable-download-timeout",
        log_path, timeout=300,
    )

    # Install in batches so a flaky mirror on one optional package does not
    # kill the whole toolchain install. Core first, then Vulkan, then x264.
    core_pkgs = [
        "base-devel", "git", "diffutils", "make", "pkgconf",
        f"{pkg_prefix}-toolchain", f"{pkg_prefix}-nasm",
    ]
    vulkan_pkgs = [
        f"{pkg_prefix}-vulkan-headers", f"{pkg_prefix}-vulkan-loader",
        f"{pkg_prefix}-shaderc",
    ]
    x264_pkgs = [f"{pkg_prefix}-x264"]

    def _pac_install(label: str, pkgs: list, required: bool) -> bool:
        print(f"  Installing MSYS2 packages ({label})...")
        # --noconfirm + closed stdin (see _run_msys_bash) must be enough.
        # `yes` is a belt-and-suspenders feed if any prompt still appears.
        # Flag order matches MSYS2 CI: --noconfirm before -S package list.
        script = (
            "yes 2>/dev/null | pacman --noconfirm --needed --noprogressbar "
            "--disable-download-timeout -S " + " ".join(pkgs)
        )
        ok = False
        for attempt in range(1, 4):
            if _run_msys_bash(msys_bash, subsystem, script, log_path, timeout=1800):
                ok = True
                break
            print(f"  Package batch '{label}' failed (attempt {attempt}/3).")
            if attempt < 3:
                print("  Retrying after short pause (mirror may be slow)...")
                time.sleep(5 * attempt)
                _run_msys_bash(
                    msys_bash, subsystem,
                    "pacman -Sy --noconfirm --noprogressbar --disable-download-timeout",
                    log_path, timeout=300,
                )
        if not ok and required:
            print(f"  Required package batch '{label}' FAILED (see output above).")
            return False
        if not ok:
            print(f"  Optional package batch '{label}' unavailable – continuing.")
        return True

    if not _pac_install("core toolchain", core_pkgs, required=True):
        return ""
    if vulkan.get("present"):
        if not _pac_install("Vulkan", vulkan_pkgs, required=True):
            return ""
    if not _pac_install("x264", x264_pkgs, required=False):
        pass  # optional; software encode can use mpeg4
    print("  Build packages OK.")

    src_dir = compile_root / "ffmpeg-src"
    posix_root = _posix_path(compile_root)
    posix_src = _posix_path(src_dir)

    if not (src_dir / "configure").is_file():
        print(f"  Fetching FFmpeg source ({FFMPEG_SRC_TAG}, shallow clone)...")
        clone_script = (
            f"cd '{posix_root}' && rm -rf ffmpeg-src && "
            f"git clone --branch {FFMPEG_SRC_TAG} --depth 1 "
            f"https://github.com/FFmpeg/FFmpeg.git ffmpeg-src"
        )
        if not _run_msys_bash(msys_bash, subsystem, clone_script, log_path, timeout=900):
            print("  Source download FAILED (see output above).")
            return ""
    else:
        print("  Existing FFmpeg source found, reusing.")

    print("  Configuring (validates flags before the long build step)...")
    configure_script = f"cd '{posix_src}' && ./configure " + " ".join(flags)
    if not _run_msys_bash(msys_bash, subsystem, configure_script, log_path, timeout=600):
        print("  configure FAILED - this system cannot produce this exact build (see output above).")

        # FFmpeg's configure writes its own detailed reasoning to a file that
        # is NOT part of the console output above -- the terminal only shows
        # the short "ERROR: ..." summary, while the real cause (which header
        # or lib check failed and why) lives here.
        ff_config_log = src_dir / "ffbuild" / "config.log"
        if not ff_config_log.is_file():
            ff_config_log = src_dir / "config.log"
        if ff_config_log.is_file():
            print(f"\n  FFmpeg's own config.log (extra detail, not shown above):")
            print("  " + "\n  ".join(_tail(ff_config_log, 25).splitlines()))

        combined = _tail(log_path, 200).lower()
        if ff_config_log.is_file():
            combined += "\n" + _tail(ff_config_log, 200).lower()
        hints = []
        if "vulkan" in combined and any(k in combined for k in ("not found", "too old", "requires", "no package")):
            hints.append("Vulkan headers/loader may be missing, or older than this FFmpeg tag requires.")
        if "shaderc" in combined and any(k in combined for k in ("not found", "too old", "requires", "no package")):
            hints.append("libshaderc may be missing, or its version doesn't match what this FFmpeg tag expects.")
        if hints:
            print("\n  Possible cause(s):")
            for h in hints:
                print(f"    - {h}")
        return ""

    print(f"  Building with make -j{threads}  (this is the long step)...")
    make_script = f"cd '{posix_src}' && make -j{threads}"
    if not _run_msys_bash(msys_bash, subsystem, make_script, log_path, timeout=7200):
        print("  make FAILED - build did not complete (see output above).")
        return ""

    built_exe = src_dir / "ffmpeg.exe"
    if not built_exe.is_file():
        print(f"  Build finished but ffmpeg.exe was not produced. See log: {log_path}")
        return ""

    # Bundle runtime DLL dependencies BEFORE verifying/using the binary --
    # MinGW/MSYS2 builds commonly stay linked against a handful of small
    # external DLLs (bzip2, iconv, lzma, the SEH exception-handling runtime,
    # ...) even with --enable-static, since MSYS2 doesn't ship a true static
    # archive for every package. Running ffmpeg.exe as-is (including our own
    # verification call right below) would otherwise hit Windows' "DLL not
    # found" popups. ldd tells us exactly which DLLs are actually needed and
    # where MSYS2 resolves them, so we copy just those (skipping anything
    # already provided by Windows itself) next to the binary.
    print("  Checking runtime DLL dependencies (ldd)...")
    posix_exe = _posix_path(built_exe)
    bundle_script = (
        f"for f in $(ldd '{posix_exe}' | awk '{{print $3}}' | grep -vi '^/c/windows' | grep -v '^$'); do "
        f"cp -uv \"$f\" '{posix_src}/' 2>/dev/null || true; done"
    )
    _run_msys_bash(msys_bash, subsystem, bundle_script, log_path, timeout=60)

    # A binary that builds fine but silently lacks --enable-vulkan is worse
    # than no binary at all: it *looks* installed while quietly running
    # CPU-only, which is exactly the "poor performance despite compiling for
    # their GPU" trap you flagged. Verify before accepting it.
    if vulkan.get("present"):
        try:
            r = subprocess.run([str(built_exe), "-buildconf"],
                               capture_output=True, text=True, timeout=15)
            buildconf = (r.stdout or "") + (r.stderr or "")
        except Exception as e:
            print(f"  Could not verify build config: {e}")
            return ""
        if "--enable-vulkan" not in buildconf:
            print("  Build succeeded but Vulkan support is NOT compiled in.")
            print("  Refusing to install this as a 'Vulkan' build.")
            print(f"  See log: {log_path}")
            return ""
        print("  Verified: Vulkan support confirmed in build config.")
        if "--enable-libx264" not in buildconf:
            print("  WARNING: libx264 is NOT in this build – software encode")
            print("  will use mpeg4 instead of H.264 when Vulkan Video is unavailable.")
            print("  Ensure the MSYS2 x264 package installed cleanly, then rebuild.")
        else:
            print("  Verified: libx264 software encoder confirmed in build config.")

    ffdir = DATA / "ffmpeg"
    (ffdir / "bin").mkdir(parents=True, exist_ok=True)
    dest = ffdir / "bin" / "ffmpeg.exe"
    shutil.copy2(built_exe, dest)
    bundled = [dll.name for dll in src_dir.glob("*.dll")]
    for dll in src_dir.glob("*.dll"):
        shutil.copy2(dll, ffdir / "bin" / dll.name)
    if bundled:
        print(f"  Bundled {len(bundled)} runtime DLL(s) alongside ffmpeg.exe: {', '.join(bundled)}")
    print(f"  FFmpeg (compiled) ready: {dest}")
    return str(dest)


# ---------------------------------------------------------------------------
# dlib model
# ---------------------------------------------------------------------------

def install_dlib_model(force: bool = False):
    print("\n=== dlib landmark model ===")
    model = DATA / "shape_predictor_68_face_landmarks.dat"
    if model.is_file() and not force:
        print(f"  Already present: {model}")
        return
    if force and model.exists():
        model.unlink()
    bz2_path = DATA / "shape_predictor_68_face_landmarks.dat.bz2"
    if not download_with_retries(DLIB_MODEL_URL, bz2_path, "dlib 68-point model"):
        print("  Manual: http://dlib.net/files/  → extract .dat into data\\")
        return
    print("  Decompressing...")
    try:
        import bz2
        with bz2.open(bz2_path, "rb") as f_in, open(model, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
        bz2_path.unlink(missing_ok=True)
        print(f"  Model ready: {model}")
    except Exception as e:
        print(f"  Decompression failed: {e}")


# ---------------------------------------------------------------------------
# constants.ini
# ---------------------------------------------------------------------------

def write_constants(cpu: dict, vulkan: dict, ffmpeg_path: str, install_type: str):
    print("\n=== Writing constants.ini ===")
    ini = DATA / "constants.ini"
    config = configparser.ConfigParser()
    if ini.exists():
        config.read(ini)

    for sec in ("system", "cpu", "vulkan", "paths", "install", "defaults"):
        if sec not in config:
            config[sec] = {}

    config["system"]["python_version"] = f"{sys.version_info.major}.{sys.version_info.minor}"
    config["system"]["os_name"] = "Windows"
    config["system"]["os_version"] = platform.version()
    config["system"]["platform"] = sys.platform
    config["system"]["arch"] = platform.machine()

    config["cpu"]["brand"] = cpu.get("cpu_brand", "")
    config["cpu"]["logical_cores"] = str(cpu.get("logical_cores", 4))
    config["cpu"]["default_threads"] = str(calc_default_threads(cpu.get("logical_cores", 4)))
    config["cpu"]["avx"] = str(cpu.get("avx", False)).lower()
    config["cpu"]["avx2"] = str(cpu.get("avx2", False)).lower()
    config["cpu"]["f16c"] = str(cpu.get("f16c", False)).lower()
    config["cpu"]["fma"] = str(cpu.get("fma", False)).lower()
    config["cpu"]["sse4_2"] = str(cpu.get("sse4_2", False)).lower()

    config["vulkan"]["present"] = str(vulkan.get("present", False)).lower()
    config["vulkan"]["api_version"] = vulkan.get("api_version", "")
    config["vulkan"]["driver_version"] = vulkan.get("driver_version", "")
    config["vulkan"]["device_name"] = vulkan.get("device_name", "")
    config["vulkan"]["devices"] = str(vulkan.get("devices", 0))
    config["vulkan"]["selected_index"] = str(vulkan.get("selected_index", 0))
    # semicolon-separated list of all detected names for reference
    names = [d.get("name", "") for d in (vulkan.get("device_list") or [])]
    config["vulkan"]["device_list"] = "; ".join(names)

    config["paths"]["ffmpeg_bin"] = ffmpeg_path or ""
    config["paths"]["dlib_model"] = str(DATA / "shape_predictor_68_face_landmarks.dat")
    config["paths"]["output_dir"] = "output"
    config["paths"]["temp_dir"] = "temp"

    # install_type comes from apply_ffmpeg_choice:
    #   "prebuilt" | "compile_vulkan" | "compile_cpu" | "none"
    config["install"]["type"] = install_type
    # Always rewrite path mode so a previous compile_vulkan install cannot
    # leave ffmpeg_path_mode=vulkan behind after the user switches back to
    # prebuilt (that was causing h264_vulkan to be requested on a CPU-only
    # essentials binary, which then failed with "Function not implemented").
    if install_type == "compile_vulkan":
        config["install"]["ffmpeg_path_mode"] = "vulkan"
    else:
        config["install"]["ffmpeg_path_mode"] = "cpu"
    config["install"]["date"] = time.strftime("%Y-%m-%d %H:%M")

    with open(ini, "w", encoding="utf-8") as f:
        config.write(f)
    print("  constants.ini updated with full hardware profile.")


def run_maintenance(ff_type: str):
    """
    Housekeeping pass, run just before the final install summary: remove
    leftover partial downloads/extraction scratch, clear the per-run frame
    temp folder, and -- only once a compiled binary has actually been copied
    out of it -- remove the C:\\TEMP_COMPILE working tree so repeated installs
    don't slowly fill the drive. On a FAILED compile the tree (and its
    build.log) is intentionally left in place for troubleshooting.
    """
    print("\n=== Maintenance ===")
    removed_any = False

    for name in ("ffmpeg-essentials.zip", "ffmpeg-essentials.7z",
                 "ffmpeg-git-essentials.7z", "shape_predictor_68_face_landmarks.dat.bz2"):
        p = DATA / name
        if p.is_file():
            print(f"  Removing leftover download: {p.name}")
            p.unlink(missing_ok=True)
            removed_any = True

    extract_tmp = DATA / "_ffmpeg_extract"
    if extract_tmp.exists():
        print("  Removing extraction scratch folder...")
        shutil.rmtree(extract_tmp, ignore_errors=True)
        removed_any = True

    if TEMP.exists() and any(TEMP.iterdir()):
        print("  Clearing temp\\ frame-scratch folder...")
        for f in TEMP.iterdir():
            try:
                if f.is_file():
                    f.unlink()
                elif f.is_dir():
                    shutil.rmtree(f, ignore_errors=True)
            except OSError:
                pass
        removed_any = True

    if ff_type in ("compile_vulkan", "compile_cpu") and TEMP_COMPILE_ROOT.exists():
        print(f"  Removing compile working directory: {TEMP_COMPILE_ROOT}")
        shutil.rmtree(TEMP_COMPILE_ROOT, ignore_errors=True)
        removed_any = True

    if not removed_any:
        print("  Nothing to clean up.")
    print("  Maintenance complete.")


def print_status(cpu=None, vulkan=None):
    print("\n" + "=" * 70)
    print("  Installation status")
    print("=" * 70)
    print(f"  VENV             : {'OK' if venv_exists() else 'MISSING'}")
    for pkg in REQUIRED_PACKAGES + ["dlib"]:
        base = _pkg_base(pkg)
        print(f"  {base:<18}: {'OK' if package_installed(pkg) else 'MISSING'}")
    print(f"  spaCy model      : {'OK' if spacy_model_present() else 'MISSING'}")
    ff = ffmpeg_present()
    print(f"  FFmpeg           : {'OK  ' + ff if ff else 'MISSING'}")
    print(f"  dlib model       : {'OK' if dlib_model_present() else 'MISSING'}")
    if cpu:
        print(f"  CPU cores        : {cpu.get('logical_cores')}  (default threads: {calc_default_threads(cpu.get('logical_cores',4))})")
        print(f"  AVX2/FMA/F16C    : {cpu.get('avx2')}/{cpu.get('fma')}/{cpu.get('f16c')}")
    if vulkan:
        sel = vulkan.get("selected_index", 0)
        n = vulkan.get("devices", 0)
        extra = f"  [GPU {sel}/{max(0, n-1)}]" if n and n > 1 else ""
        print(f"  Vulkan           : {'YES' if vulkan.get('present') else 'NO'}  "
              f"{vulkan.get('api_version','')}  {vulkan.get('device_name','')}{extra}")
    print("=" * 70)


# ---------------------------------------------------------------------------
# FFmpeg choice – collected first, stored in globals, used later
# ---------------------------------------------------------------------------



def _tool_version(cmd_args, pattern=None) -> str:
    """Run a command, return version string or empty."""
    try:
        r = subprocess.run(cmd_args, capture_output=True, text=True, timeout=12)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        if pattern:
            m = re.search(pattern, out, re.I)
            if m:
                return m.group(1).strip() if m.lastindex else m.group(0).strip()
        for line in out.splitlines():
            line = line.strip()
            if line:
                return line[:80]
    except Exception:
        pass
    return ""


def _find_vs_installations() -> list:
    """Locate Visual Studio / Build Tools roots via vswhere + known paths."""
    roots = []
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    prog = os.environ.get("ProgramFiles", r"C:\Program Files")
    vswhere = Path(prog_x86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.is_file():
        try:
            r = subprocess.run(
                [str(vswhere), "-all", "-prerelease", "-property", "installationPath"],
                capture_output=True, text=True, timeout=12,
            )
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    line = line.strip()
                    if line and line not in roots:
                        roots.append(line)
        except Exception:
            pass
    for base in (prog_x86, prog):
        for year in ("2022", "2019", "2017"):
            for edition in ("BuildTools", "Enterprise", "Professional", "Community", "Preview"):
                cand = str(Path(base) / "Microsoft Visual Studio" / year / edition)
                if Path(cand).is_dir() and cand not in roots:
                    roots.append(cand)
    return roots


def _find_cmake_bin() -> str:
    """PATH first, then VS-bundled CMake (same strategy as Qwen cheat sheet)."""
    which = shutil.which("cmake")
    if which:
        return which
    for root in _find_vs_installations():
        cmake_bin = Path(root) / "Common7" / "IDE" / "CommonExtensions" / "Microsoft" / "CMake" / "CMake" / "bin"
        exe = cmake_bin / "cmake.exe"
        if exe.is_file():
            # Make usable for later subprocesses in this process
            os.environ["PATH"] = str(cmake_bin) + os.pathsep + os.environ.get("PATH", "")
            return str(exe)
    return ""


def _find_msbuild() -> str:
    which = shutil.which("MSBuild") or shutil.which("msbuild")
    if which:
        return which
    for root in _find_vs_installations():
        for rel in (
            Path("MSBuild") / "Current" / "Bin" / "MSBuild.exe",
            Path("MSBuild") / "15.0" / "Bin" / "MSBuild.exe",
        ):
            exe = Path(root) / rel
            if exe.is_file():
                return str(exe)
    return ""


def _find_cl() -> str:
    which = shutil.which("cl")
    if which:
        return which
    # Search VC Tools under VS installs
    for root in _find_vs_installations():
        vc = Path(root) / "VC" / "Tools" / "MSVC"
        if not vc.is_dir():
            continue
        for ver_dir in sorted(vc.iterdir(), reverse=True):
            for arch in ("Hostx64/x64", "Hostx86/x64", "Hostx64/x86"):
                cl = ver_dir / "bin" / arch.replace("/", os.sep) / "cl.exe"
                if cl.is_file():
                    return str(cl)
    return ""


def _try_silent_install_nasm_yasm():
    """
    Best-effort silent install of NASM (and YASM if easy).
    Uses winget or chocolatey when available; never hard-fails the installer.
    """
    results = {}

    def have(name):
        return bool(shutil.which(name))

    winget = shutil.which("winget")
    choco = shutil.which("choco")

    if not have("nasm"):
        ok = False
        if winget:
            try:
                r = subprocess.run(
                    [winget, "install", "-e", "--id", "NASM.NASM",
                     "--accept-package-agreements", "--accept-source-agreements",
                     "--silent"],
                    capture_output=True, text=True, timeout=300,
                )
                ok = r.returncode == 0 or have("nasm")
            except Exception:
                ok = False
        if not ok and choco:
            try:
                r = subprocess.run(
                    [choco, "install", "nasm", "-y"],
                    capture_output=True, text=True, timeout=300,
                )
                ok = r.returncode == 0 or have("nasm")
            except Exception:
                ok = False
        # Common install path not always on PATH immediately
        if not have("nasm"):
            for cand in [
                Path(r"C:\Program Files\NASM\nasm.exe"),
                Path(r"C:\Program Files (x86)\NASM\nasm.exe"),
            ]:
                if cand.is_file():
                    os.environ["PATH"] = str(cand.parent) + os.pathsep + os.environ.get("PATH", "")
                    ok = True
                    break
        results["nasm"] = "installed" if have("nasm") else "still missing"
    else:
        results["nasm"] = "already present"

    if not have("yasm"):
        ok = False
        if choco:
            try:
                r = subprocess.run(
                    [choco, "install", "yasm", "-y"],
                    capture_output=True, text=True, timeout=300,
                )
                ok = r.returncode == 0 or have("yasm")
            except Exception:
                ok = False
        # winget has no reliable yasm package id, and choco isn't present on
        # every machine (this is likely why it's shown as permanently
        # missing). Fall back to the official portable .exe directly.
        if not ok and not have("yasm"):
            tools_dir = DATA / "tools"
            tools_dir.mkdir(parents=True, exist_ok=True)
            yasm_exe = tools_dir / "yasm.exe"
            if not yasm_exe.is_file():
                download_with_retries(YASM_URL, yasm_exe, "YASM (portable)", max_attempts=3)
            if yasm_exe.is_file():
                os.environ["PATH"] = str(tools_dir) + os.pathsep + os.environ.get("PATH", "")
        results["yasm"] = "installed" if have("yasm") else "still missing"
    else:
        results["yasm"] = "already present"

    return results



def find_msys2_root():
    """Locate MSYS2 root: PATH, env, then common install dirs. Returns Path or None."""
    candidates = []

    for name in ("bash", "bash.exe"):
        which = shutil.which(name)
        if not which:
            continue
        wp = Path(which).resolve()
        if wp.name.lower() in ("bash.exe", "bash") and wp.parent.name.lower() == "bin":
            if wp.parent.parent.name.lower() == "usr":
                candidates.append(wp.parent.parent.parent)
            else:
                candidates.append(wp.parent.parent)

    for name in ("msys2_shell", "msys2_shell.cmd", "msys2", "msys2.exe"):
        which = shutil.which(name)
        if which:
            candidates.append(Path(which).resolve().parent)

    for key in ("MSYS2_ROOT", "MSYS2_PATH", "MSYSTEM_PREFIX"):
        val = os.environ.get(key, "").strip()
        if not val:
            continue
        pp = Path(val)
        if pp.name.lower() in ("ucrt64", "mingw64", "clang64", "msys", "mingw32"):
            candidates.append(pp.parent)
        else:
            candidates.append(pp)

    for cand in [
        Path(r"C:\msys64"),
        Path(r"C:\tools\msys64"),
        Path(r"C:\msys2"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "msys64",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MSYS2",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "msys64",
        Path.home() / "msys64",
        Path.home() / "scoop" / "apps" / "msys2" / "current",
    ]:
        if cand and str(cand) not in (".", ""):
            candidates.append(cand)

    seen = set()
    for root in candidates:
        try:
            root = Path(root).resolve()
        except Exception:
            continue
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        if (root / "usr" / "bin" / "bash.exe").is_file():
            return root
    return None


def find_msys2_bash():
    root = find_msys2_root()
    if root is None:
        return None
    bash = root / "usr" / "bin" / "bash.exe"
    return bash if bash.is_file() else None


def find_msys_shaderc():
    root = find_msys2_root()
    if root is not None:
        for sub in ("ucrt64", "mingw64", "clang64"):
            glslc = root / sub / "bin" / "glslc.exe"
            if glslc.is_file():
                return glslc
    which = shutil.which("glslc")
    return Path(which) if which else None


def collect_system_diagnosis() -> dict:
    """Gather presence/version of tools needed for CPU and Vulkan install paths."""
    # Attempt silent NASM/YASM before scoring
    try:
        _try_silent_install_nasm_yasm()
    except Exception:
        pass

    info = {}

    info["python"] = {
        "ok": True,
        "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}  ({sys.executable})",
    }
    info["cpu_cores"] = {"ok": True, "detail": str(os.cpu_count() or "?")}

    git = shutil.which("git")
    ver = _tool_version([git, "--version"], r"git version\s+([\d.]+)") if git else ""
    info["git"] = {"ok": bool(git), "detail": ver or (git or "not found")}

    cmake = _find_cmake_bin()
    ver = _tool_version([cmake, "--version"], r"cmake version\s+([\d.]+)") if cmake else ""
    info["cmake"] = {"ok": bool(cmake), "detail": ver or (cmake or "not found")}

    nasm = shutil.which("nasm")
    if not nasm:
        for cand in [Path(r"C:\Program Files\NASM\nasm.exe"), Path(r"C:\Program Files (x86)\NASM\nasm.exe")]:
            if cand.is_file():
                nasm = str(cand)
                break
    ver = _tool_version([nasm, "-v"], r"NASM version\s+([\d.]+)") if nasm else ""
    info["nasm"] = {"ok": bool(nasm), "detail": ver or (nasm or "not found")}

    yasm = shutil.which("yasm")
    ver = _tool_version([yasm, "--version"], r"yasm\s+([\d.]+)") if yasm else ""
    info["yasm"] = {"ok": bool(yasm), "detail": ver or (yasm or "not found")}

    seven = shutil.which("7z") or shutil.which("7za")
    if not seven:
        for cand in [r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"]:
            if Path(cand).is_file():
                seven = cand
                break
    info["seven_zip"] = {"ok": bool(seven), "detail": seven or "not found"}

    msys_root = find_msys2_root()
    msys_bash = find_msys2_bash()
    msys_ok = msys_bash is not None
    if msys_ok:
        detail = str(msys_root)
        if (msys_root / "ucrt64" / "bin").is_dir():
            detail += "  (ucrt64)"
        elif (msys_root / "mingw64" / "bin").is_dir():
            detail += "  (mingw64)"
    else:
        detail = "not found (PATH or common dirs)"
    info["msys2"] = {"ok": msys_ok, "detail": detail}

    shaderc = find_msys_shaderc()
    info["shaderc"] = {
        "ok": shaderc is not None,
        "detail": str(shaderc) if shaderc else "not found (MSYS package)",
    }

    vk = shutil.which("vulkaninfo")
    if not vk:
        for cand in [Path(os.environ.get("VULKAN_SDK", "")) / "Bin" / "vulkaninfo.exe"]:
            if cand.is_file():
                vk = str(cand)
                break
        sdk = Path(r"C:\VulkanSDK")
        if not vk and sdk.is_dir():
            for sub in sorted(sdk.glob("*/Bin/vulkaninfo.exe"), reverse=True):
                vk = str(sub)
                break
    info["vulkaninfo"] = {"ok": bool(vk), "detail": vk or "not found"}

    vkdll = Path(r"C:\Windows\System32\vulkan-1.dll")
    info["vulkan_runtime"] = {"ok": vkdll.is_file(), "detail": str(vkdll) if vkdll.is_file() else "not found"}

    vs_roots = _find_vs_installations()
    if vs_roots:
        # Prefer shortest display path
        shown = vs_roots[0]
        info["visual_studio"] = {"ok": True, "detail": shown}
    else:
        info["visual_studio"] = {"ok": False, "detail": "not found"}

    cl = _find_cl()
    info["msvc_cl"] = {"ok": bool(cl), "detail": cl or "not found"}

    msb = _find_msbuild()
    info["msbuild"] = {"ok": bool(msb), "detail": msb or "not found"}

    return info


def show_system_diagnosis(diag: dict, vulkan: dict):
    """Compact diagnosis for ~25-line / 80-col console; wait for Enter."""
    clear_screen()
    print("=" * 80)
    print("    Image-Morph: System Diagnosis")
    print("=" * 80)

    def short(detail: str, max_len: int = 42) -> str:
        detail = (detail or "").strip()
        if not detail:
            return ""
        # Prefer basename for absolute Windows paths
        if "\\" in detail or "/" in detail:
            # Keep trailing note in parentheses if present
            note = ""
            if "  (" in detail:
                detail, note = detail.split("  (", 1)
                note = "  (" + note
            base = Path(detail.strip()).name or detail.strip()
            # Special: keep C:\\msys64 hint when missing
            if "not found" in detail.lower():
                return detail.strip()[:max_len]
            return (base + note)[:max_len]
        return detail[:max_len]

    def row(label, key, note=""):
        item = diag.get(key, {})
        status = "OK     " if item.get("ok") else "MISSING"
        detail = short(item.get("detail", ""))
        extra = f"  ({note})" if note and not item.get("ok") else ""
        line = f"  [{status}] {label:<18} {detail}{extra}"
        print(line[:79])

    print("General")
    row("Python", "python")
    row("CPU cores", "cpu_cores")
    row("Git", "git", "needed for source builds")
    row("CMake", "cmake", "optional / VS-bundled OK")
    row("NASM", "nasm", "recommended for FFmpeg asm")
    row("YASM", "yasm", "optional")
    row("7-Zip", "seven_zip", "needed for .7z archives")
    print("Vulkan / compile path")
    row("MSYS2", "msys2", "REQUIRED for compile")
    row("shaderc/glslc", "shaderc", "Vulkan shaders")
    row("vulkaninfo", "vulkaninfo", "GPU listing")
    row("Vulkan runtime", "vulkan_runtime")
    row("Visual Studio", "visual_studio", "optional for MSYS path")
    row("MSVC cl.exe", "msvc_cl", "optional")
    row("MSBuild", "msbuild", "optional")
    print("Detected Vulkan GPUs")
    devices = vulkan.get("device_list") or []
    if not vulkan.get("present"):
        print("  (none detected)")
    elif not devices:
        print(f"  Vulkan present but no device names parsed")
    else:
        for d in devices:
            api = d.get("api", "")
            # drop long driver blob for width
            name = d.get("name", "")
            line = f"  [{d['index']}] {name}  api={api}"
            print(line[:79])
    print()
    print("=" * 80)
    input("Press Enter to continue to install menus...")


# Globals – set by the opening menus before any work begins
INSTALL_MODE = None    # "clean" | "check" | "ffmpeg_only" | "constants_only"
FFMPEG_MODE = None     # "prebuilt" | "compile"
SELECTED_GPU_INDEX = 0 # index into vulkan device_list


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def show_install_method_menu() -> str:
    """Returns install mode key. Exits process on X."""
    while True:
        clear_screen()
        print("=" * 80)
        print("      Image-Morph: Install Method")
        print("=" * 80)
        print()
        print()
        print("      1. Clean/Purge Install All")
        print()
        print("      2. Check/Reinstall All")
        print()
        print("      3. Re-Install Only FFmpeg")
        print()
        print("      4. Re-Create Only Json/Ini")
        print()
        print()
        print()
        print("=" * 80)
        choice = input("Selection; Menu Options = 1-4, Exit Batch = X: ").strip().upper()
        if choice == "1":
            return "clean"
        if choice == "2":
            return "check"
        if choice == "3":
            return "ffmpeg_only"
        if choice == "4":
            return "constants_only"
        if choice == "X":
            print("Exiting...")
            sys.exit(0)
        print("Invalid selection.")
        time.sleep(1)


def show_ffmpeg_options_menu() -> str:
    """Returns 'prebuilt' or 'compile'. Exits process on X."""
    while True:
        clear_screen()
        print("=" * 80)
        print("      Image-Morph: FFMpeg Options")
        print("=" * 80)
        print()
        print()
        print()
        print()
        print()
        print()
        print()
        print("      1. Download for CPU")
        print()
        print("      2. Compile for Vulkan")
        print()
        print()
        print()
        print()
        print()
        print()
        print("=" * 80)
        choice = input("Selection; Menu Options = 1-2, Exit Batch = X: ").strip().upper()
        if choice == "1":
            return "prebuilt"
        if choice == "2":
            return "compile"
        if choice == "X":
            print("Exiting...")
            sys.exit(0)
        print("Invalid selection.")
        time.sleep(1)




def show_gpu_selection_menu(device_list: list) -> int:
    """
    List Vulkan GPUs. Only call when len(device_list) > 1.
    Returns selected 0-based index. Abandon = A exits.
    """
    n = len(device_list)
    while True:
        clear_screen()
        print("=" * 80)
        print("      Image-Morph: GPU Selection")
        print("=" * 80)
        print()
        print()
        print()
        print()
        print()
        print()
        print()
        for i, d in enumerate(device_list, start=1):
            name = d.get("name") or f"GPU {i - 1}"
            print(f"      {i}. {name}")
            print()
        # pad blank lines for visual balance (up to ~2 options shown style)
        for _ in range(max(0, 4 - n)):
            print()
            print()
        print("=" * 80)
        choice = input(f"Selection; Menu Options = 1-{n}, Abandon Install = A: ").strip().upper()
        if choice == "A":
            print("Exiting...")
            sys.exit(0)
        if choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= n:
                return idx - 1
        print("Invalid selection.")
        time.sleep(1)


def fail_compile_and_exit():
    """
    Hard-stop the installer on a failed Vulkan compile. We deliberately do NOT
    fall back to a different FFmpeg build than what was selected: silently
    substituting the prebuilt CPU binary would let the installer report "OK"
    while the program actually runs without the Vulkan acceleration the user
    asked for and selected a specific GPU for -- a confusing, worse outcome
    than a clear failure here.
    """
    print()
    print("!" * 80)
    print("  VULKAN COMPILE FAILED")
    print("!" * 80)
    print("  The automated Vulkan build could not be completed on this system.")
    print(f"  Full build log: {TEMP_COMPILE_ROOT / 'build.log'}")
    print()
    print("  This installer will not silently substitute a different FFmpeg build.")
    print("  To proceed:")
    print("    1. Re-run this installer.")
    print("    2. At the FFmpeg Options menu, choose '1. Download for CPU'")
    print("       instead of '2. Compile for Vulkan'.")
    print("!" * 80)
    input("\nPress Enter to close...")
    sys.exit(1)


def apply_ffmpeg_choice(cpu, vulkan, force=False) -> tuple:
    """Honour the global FFMPEG_MODE set by the opening menu.
    No cross-mode fallback: see fail_compile_and_exit()."""
    global FFMPEG_MODE
    mode = (FFMPEG_MODE or "prebuilt").lower()

    if mode == "prebuilt":
        path = install_ffmpeg_prebuilt(force=force)
        return path, "prebuilt"
    if mode == "compile":
        path = install_ffmpeg_compile(cpu, vulkan)
        if not path:
            fail_compile_and_exit()  # never returns
        label = "compile_vulkan" if vulkan.get("present") else "compile_cpu"
        return path, label
    return ffmpeg_present(), "none"



# ---------------------------------------------------------------------------
# Main flows
# ---------------------------------------------------------------------------

def do_clean(pre_vulkan=None):
    print("\n*** CLEAN / PURGE INSTALL ALL ***")
    print(f"  FFmpeg mode : {FFMPEG_MODE}")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = pre_vulkan if pre_vulkan is not None else detect_vulkan()
    vulkan = apply_vulkan_selection(vulkan, SELECTED_GPU_INDEX)
    print(f"  Detected CPU : {cpu.get('cpu_brand')}  ({cpu.get('logical_cores')} threads)")
    print(f"  Vulkan       : {vulkan.get('present')}  {vulkan.get('api_version')}  "
          f"{vulkan.get('device_name')}")

    create_venv(force=True)
    install_packages(force=True)
    ff_path, ff_type = apply_ffmpeg_choice(cpu, vulkan, force=True)
    install_dlib_model(force=True)
    write_constants(cpu, vulkan, ff_path, ff_type)
    run_maintenance(ff_type)
    print_status(cpu, vulkan)
    print("\nClean install finished.")


def do_check(pre_vulkan=None):
    print("\n*** CHECK / REINSTALL ALL ***")
    print(f"  FFmpeg mode : {FFMPEG_MODE}")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = pre_vulkan if pre_vulkan is not None else detect_vulkan()
    vulkan = apply_vulkan_selection(vulkan, SELECTED_GPU_INDEX)
    print_status(cpu, vulkan)

    if not venv_exists():
        create_venv(force=False)
    else:
        print("\n  VENV present.")

    install_packages(force=False)
    ff_path, ff_type = apply_ffmpeg_choice(cpu, vulkan, force=(FFMPEG_MODE == "compile"))
    install_dlib_model(force=False)
    write_constants(cpu, vulkan, ff_path or ffmpeg_present(), ff_type)
    run_maintenance(ff_type)
    print_status(cpu, vulkan)
    print("\nCheck / reinstall finished.")


def do_ffmpeg_only(pre_vulkan=None):
    """Reinstall FFmpeg only (prebuilt or compile); leave VENV/packages alone."""
    print("\n*** RE-INSTALL ONLY FFMPEG ***")
    print(f"  FFmpeg mode : {FFMPEG_MODE}")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = pre_vulkan if pre_vulkan is not None else detect_vulkan()
    vulkan = apply_vulkan_selection(vulkan, SELECTED_GPU_INDEX)
    print(f"  Detected CPU : {cpu.get('cpu_brand')}  ({cpu.get('logical_cores')} threads)")
    print(f"  Vulkan       : {vulkan.get('present')}  {vulkan.get('api_version')}  "
          f"{vulkan.get('device_name')}")

    ff_path, ff_type = apply_ffmpeg_choice(cpu, vulkan, force=True)
    # Preserve existing dlib path etc.; refresh constants with new ffmpeg info.
    write_constants(cpu, vulkan, ff_path or ffmpeg_present(), ff_type)
    run_maintenance(ff_type)
    print_status(cpu, vulkan)
    print("\nFFmpeg-only reinstall finished.")


def do_constants_only(pre_vulkan=None):
    """Re-detect hardware and rewrite constants.ini / defaults only."""
    print("\n*** RE-CREATE ONLY JSON / INI ***")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = pre_vulkan if pre_vulkan is not None else detect_vulkan()
    vulkan = apply_vulkan_selection(vulkan, SELECTED_GPU_INDEX)
    print(f"  Detected CPU : {cpu.get('cpu_brand')}  ({cpu.get('logical_cores')} threads)")
    print(f"  Vulkan       : {vulkan.get('present')}  {vulkan.get('api_version')}  "
          f"{vulkan.get('device_name')}")

    ff_path = ffmpeg_present()
    # Infer type from existing constants or path mode.
    existing_type = ""
    ini = DATA / "constants.ini"
    if ini.exists():
        try:
            cfg = configparser.ConfigParser()
            cfg.read(ini)
            existing_type = cfg.get("install", "type", fallback="")
        except Exception:
            existing_type = ""
    if not existing_type:
        existing_type = "prebuilt" if ff_path else "none"

    write_constants(cpu, vulkan, ff_path, existing_type)
    # Ensure persistent.json exists with defaults for any missing keys.
    from pathlib import Path as _P
    pj = DATA / "persistent.json"
    if not pj.exists():
        import json as _json
        defaults = {
            "image1": "", "image2": "", "size": "720p", "fps": 30,
            "duration": 2, "format": "mp4", "compression": "Regular",
            "output_dir": "output", "last_output": "", "last_image_dir": "",
        }
        with open(pj, "w", encoding="utf-8") as f:
            _json.dump(defaults, f, indent=2)
        print("  Created data/persistent.json with defaults.")
    else:
        print("  data/persistent.json already present (left unchanged).")
    print_status(cpu, vulkan)
    print("\nConstants / JSON refresh finished.")


def main():
    global INSTALL_MODE, FFMPEG_MODE, SELECTED_GPU_INDEX

    # ---- 1. Initialize ----
    clear_screen()
    print("=" * 70)
    print("  Image-Morph Installer")
    print("=" * 70)
    print()
    print("Initializing...")
    print(f"  Project root : {ROOT}")
    print(f"  Python       : {sys.version}")
    ensure_dirs()
    # Detect Vulkan early so GPU menu can run before heavy work
    early_vulkan = detect_vulkan()
    n_gpu = len(early_vulkan.get("device_list") or [])
    print(f"  Vulkan GPUs found: {n_gpu}")
    for d in (early_vulkan.get("device_list") or []):
        print(f"    [{d['index']}] {d['name']}")
    time.sleep(0.3)

    # ---- 1b. System Diagnosis (before any choice menus) ----
    diagnosis = collect_system_diagnosis()
    show_system_diagnosis(diagnosis, early_vulkan)

    # ---- 2. Install Method menu ----
    INSTALL_MODE = show_install_method_menu()

    # ---- 3. FFmpeg Options menu (not needed for constants-only) ----
    FFMPEG_MODE = None
    if INSTALL_MODE != "constants_only":
        FFMPEG_MODE = show_ffmpeg_options_menu()
    else:
        FFMPEG_MODE = "none"

    # ---- 4. GPU Selection menu ----
    # Only when compiling for Vulkan AND more than one Vulkan GPU is present.
    device_list = early_vulkan.get("device_list") or []
    SELECTED_GPU_INDEX = 0
    if (FFMPEG_MODE == "compile"
            and early_vulkan.get("present")
            and len(device_list) > 1):
        SELECTED_GPU_INDEX = show_gpu_selection_menu(device_list)
        early_vulkan = apply_vulkan_selection(early_vulkan, SELECTED_GPU_INDEX)
    elif device_list:
        early_vulkan = apply_vulkan_selection(early_vulkan, 0)

    # ---- 5. Proceed based on choices ----
    clear_screen()
    print("=" * 70)
    print("  Image-Morph Installer – running")
    print("=" * 70)
    print(f"  Install mode : {INSTALL_MODE}")
    print(f"  FFmpeg mode  : {FFMPEG_MODE}")
    if early_vulkan.get("present"):
        print(f"  GPU          : {early_vulkan.get('device_name', '(none)')}  "
              f"(index {SELECTED_GPU_INDEX})")
    else:
        print("  GPU          : (no Vulkan detected)")
    print()

    if INSTALL_MODE == "clean":
        do_clean(early_vulkan)
    elif INSTALL_MODE == "check":
        do_check(early_vulkan)
    elif INSTALL_MODE == "ffmpeg_only":
        do_ffmpeg_only(early_vulkan)
    elif INSTALL_MODE == "constants_only":
        do_constants_only(early_vulkan)
    else:
        print(f"  Unknown install mode: {INSTALL_MODE}")

    print("\nYou can now run the main program from the batch menu.")
    input("\nPress Enter to close...")


if __name__ == "__main__":
    main()