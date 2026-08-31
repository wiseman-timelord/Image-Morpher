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
    "duration": 2,
    "format": "mp4",
    "compression": "Regular",
    "output_dir": str(OUTPUT_DIR),
    "last_output": "",
    # Last folder used when picking an image path (no trailing filename).
    # Blank on first run; updated whenever a valid full path is accepted.
    "last_image_dir": "",
}

SIZE_MAP = {
    "480p": (854, 480),
    "720p": (1280, 720)
}

FPS_OPTIONS = [15, 30]
DURATION_OPTIONS = [1, 2, 3, 4, 5]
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


def _default_constants():
    """Full schema so missing keys never break the main program."""
    return {
        "system": {
            "python_version": "3.12",
            "os_name": "Windows",
            "os_version": "",
            "platform": "win32",
            "arch": "AMD64",
        },
        "cpu": {
            "brand": "",
            "logical_cores": str(os.cpu_count() or 4),
            "default_threads": "4",
            "avx": "false",
            "avx2": "false",
            "f16c": "false",
            "fma": "false",
            "sse4_2": "false",
        },
        "vulkan": {
            "present": "false",
            "api_version": "",
            "driver_version": "",
            "device_name": "",
            "devices": "0",
            "selected_index": "0",
            "device_list": "",
        },
        "paths": {
            "ffmpeg_bin": "",
            "dlib_model": str(DLIB_MODEL),
            "output_dir": "output",
            "temp_dir": "temp",
        },
        "install": {
            "type": "none",  # prebuilt | compile_vulkan | prebuilt_fallback | none
            "ffmpeg_path_mode": "cpu",  # cpu | vulkan
            "date": "",
        },
        "defaults": {k: str(v) for k, v in DEFAULTS.items()},
    }


def load_constants():
    """Load constants.ini into global constants dict; fill missing keys with defaults."""
    global constants
    defaults = _default_constants()
    config = configparser.ConfigParser()
    constants = {sec: dict(vals) for sec, vals in defaults.items()}
    if CONSTANTS_INI.exists():
        config.read(CONSTANTS_INI)
        for section in config.sections():
            if section not in constants:
                constants[section] = {}
            for k, v in config[section].items():
                constants[section][k] = v
    return constants


def get_const(section: str, key: str, default: str = "") -> str:
    """Safe lookup into constants."""
    return str(constants.get(section, {}).get(key, default) or default)


def is_vulkan_install() -> bool:
    """True only when install explicitly targeted Vulkan compile path.

    Prebuilt essentials builds from gyan.dev ship libx264 and do not
    include a working h264_vulkan encoder. Only the compile_vulkan
    install type (and an explicit ffmpeg_path_mode=vulkan) may request
    the hardware path. Matching on a bare substring "vulkan" inside type
    was too broad and let stale constants force the HW encoder onto a
    CPU-only binary.
    """
    t = get_const("install", "type", "none").lower()
    mode = get_const("install", "ffmpeg_path_mode", "cpu").lower()
    return mode == "vulkan" or t == "compile_vulkan"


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
    """
    Return preferred codec name for current format.

    Vulkan-compiled builds enable both h264_vulkan (GPU) and libx264 (CPU).
    Prefer h264_vulkan when the install targeted Vulkan; encode_with_ffmpeg
    retries with libx264 if the GPU/driver lacks Vulkan Video encode
    (e.g. RX 470, GTX 1060 often expose Vulkan but not VK_KHR_video_encode_h264).
    """
    fmt = settings.get("format", "mp4")
    if fmt in ("mp4", "avi") and is_vulkan_install():
        return "h264_vulkan"
    return CODEC_MAP.get(fmt, "libx264")


def is_hw_vulkan_codec(codec: str) -> bool:
    """True for ffmpeg's Vulkan hardware encoders, which take -qp/-rc_mode
    instead of the libx264/libx265-only -crf option and need a Vulkan
    device + hwupload, not a plain -pix_fmt convert."""
    return codec in ("h264_vulkan", "hevc_vulkan")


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