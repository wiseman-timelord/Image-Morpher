"""
All text menus, status displays, and user input helpers.
"""

import os
import sys
import time
from pathlib import Path

from scripts.configure import (
    settings, save_settings, validate_image_path,
    SIZE_MAP, FPS_OPTIONS, DURATION_OPTIONS, FORMAT_OPTIONS, COMPRESSION_OPTIONS,
    get_output_resolution, OUTPUT_DIR
)
from scripts.utilities import get_ram_stats, get_folder_size_gb, detect_existing_outputs


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def pause(msg: str = "Press Enter to continue..."):
    input(f"\n{msg}")


def print_header(title: str):
    print("=" * 80)
    print(f"      {title}")
    print("=" * 80)


def print_footer():
    print("=" * 80)


def show_main_menu():
    """Display main interactive menu and return choice."""
    clear_screen()
    print_header("Image-Morph: Main Menu")
    print()
    print()
    img1 = settings.get("image1") or "(not set)"
    img2 = settings.get("image2") or "(not set)"
    print(f"    Image 1 : {img1}")
    print(f"    Image 2 : {img2}")
    print()
    size = settings.get("size", "720p")
    fps = settings.get("fps", 30)
    dur = settings.get("duration", 10)
    fmt = settings.get("format", "mp4")
    comp = settings.get("compression", "Regular")
    print(f"    Size: {size}, FPS: {fps}, Duration: {dur}s")
    print(f"    Format: {fmt}, Compression: {comp}")
    print()
    print()
    print("-" * 80)
    print()
    print()
    print("    1. Configure Image 1 path")
    print("    2. Configure Image 2 path")
    print("    3. Configure Output Options")
    print()
    print()
    print_footer()
    choice = input("Selection; Options = 1-3, Browse = B, Generate = G, Exit = X: ").strip().upper()
    return choice


def _brief_ack(msg: str, seconds: float = 2.0):
    """Show a short status line, wait, then return to the caller (no Enter)."""
    print(msg)
    time.sleep(seconds)


def configure_image(which: int):
    """Prompt user for an image path (1 or 2).

    Prefills the editable input with the last-used folder (no filename) so the
    user can type/paste only the new filename when staying in the same folder,
    or edit the whole path when switching folders. After a successful set the
    folder of that path is stored in settings['last_image_dir']. On return we
    wait 2 seconds instead of requiring Enter.
    """
    clear_screen()
    print_header(f"Configure Image {which}")
    print()
    print("Paste the full path to the image file.")
    print("Supported: .jpg .jpeg .png .bmp .webp .tiff")
    print("Example: C:\\Users\\You\\Pictures\\photo.jpg")
    print()
    current = settings.get(f"image{which}", "") or ""
    last_dir = (settings.get("last_image_dir") or "").strip()
    if current:
        print(f"Current: {current}")
    elif last_dir:
        print(f"Last folder: {last_dir}")
    print()
    # Prefill suggestion shown in the prompt; user can edit it fully.
    prefill = ""
    if last_dir:
        # Ensure trailing separator so appending a filename is natural.
        prefill = last_dir if last_dir.endswith(("\\", "/")) else last_dir + os.sep
    prompt = "Full path (or Enter to keep current, 'c' to clear)"
    if prefill:
        prompt += f"\n  [{prefill}]"
    prompt += ": "
    raw = input(prompt).strip().strip('"')

    if raw.lower() == "c":
        settings[f"image{which}"] = ""
        save_settings()
        _brief_ack("Cleared.")
        return

    if not raw:
        # Keep current image path; do not change last_image_dir.
        _brief_ack("Kept current value.")
        return

    path = raw
    # If the user typed only a filename (no path separators) and we have a
    # last folder, join them. Full paths with separators are used as-is.
    if last_dir and (os.sep not in path) and ("/" not in path) and (":" not in path):
        path = str(Path(last_dir) / path)

    if validate_image_path(path):
        settings[f"image{which}"] = path
        # Remember folder for the next prompt (either image 1 or 2).
        try:
            settings["last_image_dir"] = str(Path(path).resolve().parent)
        except Exception:
            settings["last_image_dir"] = str(Path(path).parent)
        save_settings()
        _brief_ack(f"Image {which} set to: {path}")
    else:
        _brief_ack("ERROR: File not found or unsupported format.")


def configure_output_options():
    """Sub-menu for size / fps / duration / format / compression."""
    while True:
        clear_screen()
        print_header("Configure Output Options")
        print()
        print()
        print()
        print(f"  1. Size         [{settings.get('size')}]   options: {list(SIZE_MAP.keys())}")
        print()
        print(f"  2. FPS          [{settings.get('fps')}]   options: {FPS_OPTIONS}")
        print()
        print(f"  3. Duration (s) [{settings.get('duration')}]   options: {DURATION_OPTIONS}")
        print()
        print(f"  4. Format       [{settings.get('format')}]   options: {FORMAT_OPTIONS}")
        print()
        print(f"  5. Compression  [{settings.get('compression')}]   options: {COMPRESSION_OPTIONS}")
        print()
        print()
        print()
        print()
        print_footer()
        choice = input("Selection; Menu Options = 1-5, Back to Main = B: ").strip().upper()

        if choice == "B":
            break
        elif choice == "1":
            val = input(f"Enter size {list(SIZE_MAP.keys())}: ").strip()
            if val in SIZE_MAP:
                settings["size"] = val
                save_settings()
                print("Size updated.")
            else:
                print("Invalid size.")
            pause()
        elif choice == "2":
            try:
                val = int(input(f"Enter FPS {FPS_OPTIONS}: ").strip())
                if val in FPS_OPTIONS:
                    settings["fps"] = val
                    save_settings()
                    print("FPS updated.")
                else:
                    print("Invalid FPS.")
            except ValueError:
                print("Invalid number.")
            pause()
        elif choice == "3":
            try:
                val = int(input(f"Enter duration in seconds {DURATION_OPTIONS}: ").strip())
                if val in DURATION_OPTIONS:
                    settings["duration"] = val
                    save_settings()
                    print("Duration updated.")
                else:
                    print("Invalid duration. Choose one of", DURATION_OPTIONS)
            except ValueError:
                print("Invalid number.")
            pause()
        elif choice == "4":
            val = input(f"Enter format {FORMAT_OPTIONS}: ").strip().lower()
            if val in FORMAT_OPTIONS:
                settings["format"] = val
                save_settings()
                print("Format updated.")
            else:
                print("Invalid format.")
            pause()
        elif choice == "5":
            val = input(f"Enter compression {COMPRESSION_OPTIONS}: ").strip().capitalize()
            if val in COMPRESSION_OPTIONS:
                settings["compression"] = val
                save_settings()
                print("Compression updated.")
            else:
                print("Invalid compression.")
            pause()
        else:
            print("Invalid selection.")
            pause()


def show_status_line(frame: int, total: int, size_so_far_gb: float):
    """Update progress on the same line (fixed width to avoid scroll)."""
    bar_len = 30
    filled = int(bar_len * frame / total) if total else 0
    bar = "#" * filled + "-" * (bar_len - filled)
    line = f"  Progress: [{bar}] ({size_so_far_gb:.3f} GB)"
    line = (line + " " * 60)[:60]
    sys.stdout.write(chr(13) + line)
    sys.stdout.flush()


def show_generation_header():
    clear_screen()
    print_header("Image-Morph: Generating...")
    print()
    print("  Recording frames to memory / temp, then encoding...")
    print()
    from pathlib import Path
    from scripts.configure import get_const
    src1 = Path(settings.get("image1", "")).name or "(not set)"
    src2 = Path(settings.get("image2", "")).name or "(not set)"
    print(f"  Source 1: {src1}")
    print(f"  Source 2: {src2}")
    print()
    w, h = get_output_resolution()
    print(f"  Output: {w}x{h} @ {settings.get('fps')}fps  "
          f"{settings.get('duration')}s  {settings.get('format')}  "
          f"({settings.get('compression')})")
    install_type = get_const("install", "type", "none") or "none"
    path_mode = get_const("install", "ffmpeg_path_mode", "cpu") or "cpu"
    threads = get_const("cpu", "default_threads", "4") or "4"
    print(f"  FFmpeg install: {install_type}  (path mode: {path_mode})")
    print(f"  Threads       : {threads}")
    print()
    sys.stdout.flush()



def show_summary(output_path: str, elapsed: float, frame_count: int, final_size_mb: float):
    clear_screen()
    print_header("Image-Morph: Generation Complete")
    print()
    print(f"  Output file : {output_path}")
    print(f"  Frames      : {frame_count}")
    print(f"  Time taken  : {elapsed:.1f} seconds")
    print(f"  File size   : {final_size_mb:.2f} MB")
    print()
    used, free = get_ram_stats()
    print(f"  Current RAM : {used} GB used / {free} GB free")
    print()
    print_footer()
    pause("Press Enter to return to menu...")


def show_output_folder():
    clear_screen()
    print_header("Output Folder Contents")
    print()
    print(f"  Location: {OUTPUT_DIR}")
    print()
    files = detect_existing_outputs()
    if not files:
        print("  (empty)")
    else:
        for f in files:
            p = OUTPUT_DIR / f
            try:
                sz = p.stat().st_size / (1024 * 1024)
                print(f"  {f:40s}  {sz:8.2f} MB")
            except OSError:
                print(f"  {f}")
    print()
    print_footer()
    pause()


def show_error(msg: str):
    print()
    print("!" * 80)
    print(f"  ERROR: {msg}")
    print("!" * 80)
    pause()
