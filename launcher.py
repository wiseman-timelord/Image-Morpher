"""
Image-Morph launcher: initialization, main loop, shutdown.
"""

import sys
import os
from pathlib import Path

# Ensure project root is on path
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.configure import load_settings, load_constants, ensure_dirs, settings
from scripts.displays import (
    show_main_menu, configure_image, configure_output_options,
    show_output_folder, show_error, clear_screen, print_header, pause
)
from scripts.morphing import run_morph
from scripts.utilities import find_ffmpeg, check_dlib_model, get_ram_stats


def check_environment():
    """Basic runtime checks and friendly warnings."""
    issues = []
    if not find_ffmpeg():
        issues.append("FFmpeg not found – encoding will fail. Run Installation.")
    if not check_dlib_model():
        issues.append("dlib landmark model missing – face-aware morphing disabled (grid fallback used).")
    try:
        import cv2, numpy, scipy
    except ImportError as e:
        issues.append(f"Missing core library: {e}. Run Installation.")
    return issues


def main():
    ensure_dirs()
    load_constants()
    load_settings()

    clear_screen()
    print_header("Image-Morph starting...")
    print()
    used, free = get_ram_stats()
    print(f"  RAM: {used} GB used / {free} GB free")
    print()

    issues = check_environment()
    if issues:
        print("  Warnings:")
        for i in issues:
            print(f"    - {i}")
        print()
        pause("Press Enter to continue anyway...")

    while True:
        choice = show_main_menu()

        if choice == "1":
            configure_image(1)
        elif choice == "2":
            configure_image(2)
        elif choice == "3":
            configure_output_options()
        elif choice in ("G", "4"):  # Generate
            if not settings.get("image1") or not settings.get("image2"):
                show_error("Please configure both Image 1 and Image 2 first.")
                continue
            try:
                run_morph()
            except KeyboardInterrupt:
                print("\n  Cancelled by user.")
                pause()
            except Exception as e:
                show_error(f"Unexpected error during morphing:\n{e}")
        elif choice in ("B", "5"):  # Browse output folder
            show_output_folder()
        elif choice in ("X", "Q"):
            clear_screen()
            print("Goodbye.")
            break
        else:
            print("Invalid selection.")
            pause()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nExiting.")
        sys.exit(0)
