"""
Configuration management: load/save JSON, INI, global variables/constants.
"""

import os
import json
import configparser
from pathlib import Path

# Base paths relative to project root (parent of scripts/)
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
SCRIPTS_DIR = ROOT_DIR / "scripts"
OUTPUT_DIR = ROOT_DIR / "output"
TEMP_DIR = ROOT_DIR / "temp"
VENV_DIR = ROOT_DIR / "VENV"

PERSISTENT_JSON = DATA_DIR / "persistent.json"
CONSTANTS_INI = DATA_DIR / "constants.ini"
DLIB_MODEL = DATA_DIR / "shape_predictor_68_face_landmarks.dat"

# Defaults
DEFAULTS = {
    "image1": "",
    "image2": "",
    "size": "720p",
    "fps": 30,
    "duration": 10,
    "format": "mp4",
    "compression": "Regular",
    "output_dir": str(OUTPUT_DIR),
    "last_output": ""
}

SIZE_MAP = {
    "480p": (854, 480),
    "720p": (1280, 720)
}

FPS_OPTIONS = [15, 30]
DURATION_OPTIONS = [5, 10, 15, 20, 30, 45, 60]
FORMAT_OPTIONS = ["gif", "mp4", "avi", "mpeg"]
COMPRESSION_OPTIONS = ["Quality", "Regular", "Compact"]

# Compression to FFmpeg CRF mapping (lower = better quality)
CRF_MAP = {
    "Quality": 18,
    "Regular": 23,
    "Compact": 28
}

# Codec per format
CODEC_MAP = {
    "mp4": "libx264",
    "avi": "libx264",
    "mpeg": "mpeg4",
    "gif": None  # special handling
}

# Global settings loaded at runtime
settings = {}
constants = {}


def ensure_dirs():
    """Create required directories if missing."""
    for d in [DATA_DIR, OUTPUT_DIR, TEMP_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def load_constants():
    """Load constants.ini into global constants dict."""
    global constants
    config = configparser.ConfigParser()
    if CONSTANTS_INI.exists():
        config.read(CONSTANTS_INI)
        for section in config.sections():
            constants[section] = dict(config[section])
    else:
        constants = {
            "system": {"python_version": "3.12", "os_name": "Windows", "os_version": "10"},
            "paths": {"ffmpeg_bin": "", "dlib_model": str(DLIB_MODEL), "output_dir": "output", "temp_dir": "temp"},
            "defaults": DEFAULTS.copy()
        }
    return constants


def save_constants():
    """Write constants back to ini."""
    config = configparser.ConfigParser()
    for section, values in constants.items():
        config[section] = {k: str(v) for k, v in values.items()}
    with open(CONSTANTS_INI, "w", encoding="utf-8") as f:
        config.write(f)


def load_settings():
    """Load persistent.json into global settings."""
    global settings
    ensure_dirs()
    if PERSISTENT_JSON.exists():
        try:
            with open(PERSISTENT_JSON, "r", encoding="utf-8") as f:
                settings = json.load(f)
        except (json.JSONDecodeError, OSError):
            settings = DEFAULTS.copy()
    else:
        settings = DEFAULTS.copy()
    # Ensure all keys present
    for k, v in DEFAULTS.items():
        if k not in settings:
            settings[k] = v
    return settings


def save_settings():
    """Persist current settings to JSON."""
    ensure_dirs()
    with open(PERSISTENT_JSON, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)


def get_output_resolution():
    """Return (width, height) for current size setting."""
    return SIZE_MAP.get(settings.get("size", "720p"), (1280, 720))


def get_crf():
    """Return CRF value for current compression."""
    return CRF_MAP.get(settings.get("compression", "Regular"), 23)


def get_codec():
    """Return codec name for current format."""
    return CODEC_MAP.get(settings.get("format", "mp4"), "libx264")


def validate_image_path(path: str) -> bool:
    """Check if path exists and is a supported image."""
    if not path or not os.path.isfile(path):
        return False
    ext = Path(path).suffix.lower()
    return ext in {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tiff", ".tif"}


# Initialize on import
load_constants()
load_settings()
ensure_dirs()
