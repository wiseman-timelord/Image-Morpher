"""
Utility functions that don't fit elsewhere: RAM stats, file detection,
spaCy label merging, progress helpers, etc.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None

try:
    import spacy
    NLP = None
except ImportError:
    spacy = None
    NLP = None

from scripts.configure import (
    OUTPUT_DIR, TEMP_DIR, settings, ROOT_DIR, DATA_DIR, DLIB_MODEL
)


def get_ram_stats() -> Tuple[float, float]:
    """Return (used_GB, free_GB)."""
    if psutil is None:
        return 0.0, 0.0
    mem = psutil.virtual_memory()
    used = (mem.total - mem.available) / (1024 ** 3)
    free = mem.available / (1024 ** 3)
    return round(used, 2), round(free, 2)


def get_folder_size_gb(path: Path) -> float:
    """Approximate size of folder contents in GB."""
    total = 0
    try:
        for f in path.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
    except OSError:
        pass
    return round(total / (1024 ** 3), 3)


def detect_existing_outputs() -> List[str]:
    """List existing files in output directory."""
    if not OUTPUT_DIR.exists():
        return []
    return sorted([f.name for f in OUTPUT_DIR.iterdir() if f.is_file()])


def extract_label_from_filename(filename: str) -> str:
    """Extract a clean label from a filename (stem without extension/numbers)."""
    stem = Path(filename).stem
    # Remove common trailing numbers / counters
    stem = re.sub(r"[_\-\s]*\d+$", "", stem)
    stem = re.sub(r"[^a-zA-Z0-9_\-]", "", stem)
    return stem or "image"


def merge_labels_with_spacy(label1: str, label2: str) -> str:
    """
    Use spaCy (if available) to create a merged label from two image names.
    Fallback to simple concatenation.
    """
    global NLP
    clean1 = extract_label_from_filename(label1)
    clean2 = extract_label_from_filename(label2)

    if spacy is None:
        return f"{clean1}_to_{clean2}"

    try:
        if NLP is None:
            # Prefer small English model; fall back gracefully
            try:
                NLP = spacy.load("en_core_web_sm")
            except OSError:
                return f"{clean1}_to_{clean2}"

        doc1 = NLP(clean1.replace("_", " ").replace("-", " "))
        doc2 = NLP(clean2.replace("_", " ").replace("-", " "))

        # Prefer proper nouns / nouns
        tokens1 = [t.text for t in doc1 if t.pos_ in ("PROPN", "NOUN") and len(t.text) > 2]
        tokens2 = [t.text for t in doc2 if t.pos_ in ("PROPN", "NOUN") and len(t.text) > 2]

        part1 = tokens1[0] if tokens1 else clean1.split("_")[0]
        part2 = tokens2[0] if tokens2 else clean2.split("_")[0]

        return f"{part1}_to_{part2}"
    except Exception:
        return f"{clean1}_to_{clean2}"


def generate_output_filename(ext: str) -> str:
    """
    Create next available OutputFileLabel_000.ext style name
    based on current images and existing files.
    """
    img1 = settings.get("image1", "image1")
    img2 = settings.get("image2", "image2")
    base_label = merge_labels_with_spacy(Path(img1).name, Path(img2).name)
    base_label = re.sub(r"[^a-zA-Z0-9_\-]", "", base_label)[:40] or "morph"

    existing = detect_existing_outputs()
    counter = 0
    while True:
        candidate = f"{base_label}_{counter:03d}.{ext}"
        if candidate not in existing:
            return candidate
        counter += 1
        if counter > 999:
            return f"{base_label}_{counter}.{ext}"


def clear_temp():
    """Remove all files in temp directory."""
    if TEMP_DIR.exists():
        for f in TEMP_DIR.iterdir():
            try:
                if f.is_file():
                    f.unlink()
                elif f.is_dir():
                    shutil.rmtree(f)
            except OSError:
                pass


def find_ffmpeg() -> Optional[str]:
    """Locate ffmpeg executable."""
    # 1. Check constants
    from scripts.configure import constants
    ff = constants.get("paths", {}).get("ffmpeg_bin", "")
    if ff and Path(ff).is_file():
        return ff

    # 2. Local data folder
    local = DATA_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
    if local.is_file():
        return str(local)

    # 3. System PATH
    which = shutil.which("ffmpeg")
    if which:
        return which

    # 4. Common install locations on Windows
    candidates = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        Path.home() / "ffmpeg" / "bin" / "ffmpeg.exe",
    ]
    for c in candidates:
        if Path(c).is_file():
            return str(c)
    return None


def check_dlib_model() -> bool:
    """Return True if the 68-point landmark model is present."""
    return DLIB_MODEL.is_file()


def run_cmd(cmd: list, timeout: int = 600) -> Tuple[int, str, str]:
    """Run a subprocess command, return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"
    except FileNotFoundError:
        return -1, "", "Executable not found"
    except Exception as e:
        return -1, "", str(e)


def format_bytes(num: float) -> str:
    """Human readable size."""
    for unit in ["B", "KB", "MB", "GB"]:
        if abs(num) < 1024.0:
            return f"{num:3.1f}{unit}"
        num /= 1024.0
    return f"{num:.1f}TB"
