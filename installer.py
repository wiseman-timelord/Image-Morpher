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
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
VENV = ROOT / "VENV"
OUTPUT = ROOT / "output"
TEMP = ROOT / "temp"

# Current known-good URLs (Aug 2026)
FFMPEG_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_7Z  = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.7z"
FFMPEG_GIT_7Z = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-git-essentials.7z"
FFMPEG_SRC = "https://github.com/FFmpeg/FFmpeg/archive/refs/tags/n9.0.1.zip"
DLIB_MODEL_URL = "http://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2"
SPACY_MODEL = "en_core_web_sm"

REQUIRED_PACKAGES = ["opencv-python", "numpy", "scipy", "psutil", "spacy"]


def run(cmd, cwd=None, check=True, capture=False):
    print(f"  > {' '.join(str(c) for c in cmd)}")
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=capture, text=True)


def ensure_dirs():
    for d in [DATA, OUTPUT, TEMP]:
        d.mkdir(parents=True, exist_ok=True)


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
    """Best-effort Vulkan detection."""
    vk = {
        "present": False,
        "api_version": "",
        "driver_version": "",
        "device_name": "",
        "devices": 0,
    }
    # vulkaninfo if on PATH
    which = shutil.which("vulkaninfo")
    if which:
        try:
            r = subprocess.run([which, "--summary"], capture_output=True, text=True, timeout=15)
            out = r.stdout + r.stderr
            m = re.search(r"apiVersion\s*=\s*([0-9.]+)", out)
            if m:
                vk["api_version"] = m.group(1)
            m = re.search(r"driverVersion\s*=\s*([0-9.]+)", out)
            if m:
                vk["driver_version"] = m.group(1)
            m = re.search(r"deviceName\s*=\s*(.+)", out)
            if m:
                vk["device_name"] = m.group(1).strip()
            vk["devices"] = out.lower().count("gpuid") or (1 if "deviceName" in out else 0)
            vk["present"] = True
        except Exception:
            pass

    # Also check common Vulkan SDK / runtime paths
    if not vk["present"]:
        for p in [
            Path(os.environ.get("VULKAN_SDK", "")) / "Bin" / "vulkaninfo.exe",
            Path(r"C:\Windows\System32\vulkan-1.dll"),
        ]:
            if p.exists():
                vk["present"] = True
                break
    return vk


# ---------------------------------------------------------------------------
# Download helper with retries + resume
# ---------------------------------------------------------------------------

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

def package_installed(name: str) -> bool:
    if not venv_exists():
        return False
    import_map = {"opencv-python": "cv2", "numpy": "numpy", "scipy": "scipy",
                  "psutil": "psutil", "spacy": "spacy", "dlib": "dlib"}
    mod = import_map.get(name, name)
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
    print("  Upgrading pip / wheel / setuptools...")
    run([venv_python(), "-m", "pip", "install", "--upgrade", "pip", "wheel", "setuptools"])

    # Optional helper for better CPU detection
    try:
        run([venv_python(), "-m", "pip", "install", "py-cpuinfo"], check=False)
    except Exception:
        pass

    for pkg in REQUIRED_PACKAGES:
        if package_installed(pkg) and not force:
            print(f"  {pkg}: already installed")
            continue
        print(f"  Installing {pkg}...")
        try:
            run([venv_python(), "-m", "pip", "install", pkg])
        except subprocess.CalledProcessError:
            print(f"  WARNING: failed to install {pkg}")

    if package_installed("dlib") and not force:
        print("  dlib: already installed")
    else:
        print("  Attempting dlib (optional)...")
        try:
            run([venv_python(), "-m", "pip", "install", "dlib"], check=False)
        except Exception:
            print("  dlib skipped.")

    if spacy_model_present() and not force:
        print(f"  spaCy model '{SPACY_MODEL}': present")
    else:
        print(f"  Downloading spaCy model {SPACY_MODEL}...")
        try:
            run([venv_python(), "-m", "spacy", "download", SPACY_MODEL], check=False)
        except Exception:
            print("  spaCy model failed – simple label fallback will be used.")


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

def install_ffmpeg_compile(cpu: dict, vulkan: dict) -> str:
    print("\n=== FFmpeg (compile optimized – advanced) ===")
    print("  This path prepares an optimal build for your hardware.")
    print("  Full automated compile requires MSYS2 + many packages.")
    print()

    # Record recommended configure flags
    flags = ["--enable-gpl", "--enable-version3", "--enable-runtime-cpudetect",
             "--enable-x86asm", "--disable-debug", "--enable-static",
             "--disable-shared"]
    if cpu.get("avx2"):
        flags += ["--enable-avx2", "--enable-fma", "--enable-f16c"]
    elif cpu.get("avx"):
        flags += ["--enable-avx"]
    if vulkan.get("present"):
        flags += ["--enable-vulkan", "--enable-libshaderc"]
        # Prefer 1.3 feature set even if driver reports 1.4
        print("  Vulkan detected – enabling Vulkan backend (targeting 1.3 features).")

    print("  Recommended configure line for your machine:")
    print()
    print("  ./configure " + " \\\n            ".join(flags))
    print()
    print("  Suggested make: make -j" + str(calc_default_threads(cpu["logical_cores"])))
    print()

    # Check for MSYS2
    msys = Path(r"C:\msys64\usr\bin\bash.exe")
    if not msys.is_file():
        print("  MSYS2 not found at C:\\msys64.")
        print("  To compile yourself:")
        print("    1. Install MSYS2 from https://www.msys2.org/")
        print("    2. In MSYS2 UCRT64 shell:")
        print("       pacman -S --needed base-devel mingw-w64-ucrt-x86_64-toolchain \\")
        print("                         mingw-w64-ucrt-x86_64-nasm mingw-w64-ucrt-x86_64-vulkan-devel \\")
        print("                         mingw-w64-ucrt-x86_64-shaderc git")
        print("    3. Download source: " + FFMPEG_SRC)
        print("    4. Run the configure line above, then make -jN && make install")
        print("  After building, copy ffmpeg.exe into data\\ffmpeg\\bin\\")
        return ""

    print("  MSYS2 detected. Attempting automated compile is experimental.")
    print("  For reliability the pre-built path is still recommended for most users.")
    # We stop short of a full multi-hour compile automation here; the hardware
    # profile is recorded so the main program can still use optimal threads.
    return ""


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

    config["paths"]["ffmpeg_bin"] = ffmpeg_path or ""
    config["paths"]["dlib_model"] = str(DATA / "shape_predictor_68_face_landmarks.dat")
    config["paths"]["output_dir"] = "output"
    config["paths"]["temp_dir"] = "temp"

    config["install"]["type"] = install_type  # prebuilt | compiled | mixed | none
    config["install"]["date"] = time.strftime("%Y-%m-%d %H:%M")

    with open(ini, "w", encoding="utf-8") as f:
        config.write(f)
    print("  constants.ini updated with full hardware profile.")


def print_status(cpu=None, vulkan=None):
    print("\n" + "=" * 70)
    print("  Installation status")
    print("=" * 70)
    print(f"  VENV             : {'OK' if venv_exists() else 'MISSING'}")
    for pkg in REQUIRED_PACKAGES + ["dlib"]:
        print(f"  {pkg:<18}: {'OK' if package_installed(pkg) else 'MISSING'}")
    print(f"  spaCy model      : {'OK' if spacy_model_present() else 'MISSING'}")
    ff = ffmpeg_present()
    print(f"  FFmpeg           : {'OK  ' + ff if ff else 'MISSING'}")
    print(f"  dlib model       : {'OK' if dlib_model_present() else 'MISSING'}")
    if cpu:
        print(f"  CPU cores        : {cpu.get('logical_cores')}  (default threads: {calc_default_threads(cpu.get('logical_cores',4))})")
        print(f"  AVX2/FMA/F16C    : {cpu.get('avx2')}/{cpu.get('fma')}/{cpu.get('f16c')}")
    if vulkan:
        print(f"  Vulkan           : {'YES' if vulkan.get('present') else 'NO'}  {vulkan.get('api_version','')}  {vulkan.get('device_name','')}")
    print("=" * 70)


# ---------------------------------------------------------------------------
# FFmpeg choice – collected first, stored in globals, used later
# ---------------------------------------------------------------------------

# Globals – set by the opening menus before any work begins
INSTALL_MODE = None    # "clean" | "check"
FFMPEG_MODE = None     # "prebuilt" | "compile"


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def show_install_method_menu() -> str:
    """Returns 'clean' or 'check'. Exits process on X."""
    while True:
        clear_screen()
        print("=" * 80)
        print("      Image-Morph: Install Method")
        print("=" * 80)
        print()
        print()
        print()
        print()
        print()
        print()
        print()
        print("      1. Clean/Purge Install")
        print()
        print("      2. Check/Complete Install")
        print()
        print()
        print()
        print()
        print()
        print()
        print("=" * 80)
        choice = input("Selection; Menu Options = 1-2, Exit Batch = X: ").strip().upper()
        if choice == "1":
            return "clean"
        if choice == "2":
            return "check"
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


def apply_ffmpeg_choice(cpu, vulkan, force=False) -> tuple:
    """Honour the global FFMPEG_MODE set by the opening menu."""
    global FFMPEG_MODE
    mode = (FFMPEG_MODE or "prebuilt").lower()

    if mode == "prebuilt":
        path = install_ffmpeg_prebuilt(force=force)
        return path, "prebuilt"
    if mode == "compile":
        path = install_ffmpeg_compile(cpu, vulkan)
        if not path:
            print("\n  Compile path did not produce a binary.")
            print("  Falling back to pre-built download...")
            path = install_ffmpeg_prebuilt(force=True)
            return path, "prebuilt"
        return path, "compiled"
    return ffmpeg_present(), "none"


# ---------------------------------------------------------------------------
# Main flows
# ---------------------------------------------------------------------------

def do_clean():
    print("\n*** CLEAN / PURGE INSTALL ***")
    print(f"  FFmpeg mode : {FFMPEG_MODE}")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = detect_vulkan()
    print(f"  Detected CPU : {cpu.get('cpu_brand')}  ({cpu.get('logical_cores')} threads)")
    print(f"  Vulkan       : {vulkan.get('present')}  {vulkan.get('api_version')}")

    create_venv(force=True)
    install_packages(force=True)
    ff_path, ff_type = apply_ffmpeg_choice(cpu, vulkan, force=True)
    install_dlib_model(force=True)
    write_constants(cpu, vulkan, ff_path, ff_type)
    print_status(cpu, vulkan)
    print("\nClean install finished.")


def do_check():
    print("\n*** CHECK / COMPLETE INSTALL ***")
    print(f"  FFmpeg mode : {FFMPEG_MODE}")
    ensure_dirs()
    cpu = detect_cpu_features()
    vulkan = detect_vulkan()
    print_status(cpu, vulkan)

    if not venv_exists():
        create_venv(force=False)
    else:
        print("\n  VENV present.")

    install_packages(force=False)
    ff_path, ff_type = apply_ffmpeg_choice(cpu, vulkan, force=(FFMPEG_MODE == "compile"))
    install_dlib_model(force=False)
    write_constants(cpu, vulkan, ff_path or ffmpeg_present(), ff_type)
    print_status(cpu, vulkan)
    print("\nCheck / complete finished.")


def main():
    global INSTALL_MODE, FFMPEG_MODE

    # ---- 1. Initialize ----
    print("=" * 70)
    print("  Image-Morph Installer")
    print("=" * 70)
    print(f"  Project root : {ROOT}")
    print(f"  Python       : {sys.version}")
    print()
    print("  Initializing...")
    ensure_dirs()
    time.sleep(0.5)

    # ---- 2. Install Method menu (first interactive thing) ----
    INSTALL_MODE = show_install_method_menu()

    # ---- 3. FFmpeg Options menu ----
    FFMPEG_MODE = show_ffmpeg_options_menu()

    # ---- 4. Proceed based on choices ----
    clear_screen()
    print("=" * 70)
    print("  Image-Morph Installer – running")
    print("=" * 70)
    print(f"  Install mode : {INSTALL_MODE}")
    print(f"  FFmpeg mode  : {FFMPEG_MODE}")
    print()

    if INSTALL_MODE == "clean":
        do_clean()
    else:
        do_check()

    print("\nYou can now run the main program from the batch menu.")
    input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
