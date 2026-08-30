"""
Core image morphing engine.
Uses OpenCV + optional dlib for facial landmarks + SciPy Delaunay.
Falls back to grid-based correspondence when faces/landmarks unavailable.
Frames are generated into memory / temp, then encoded via FFmpeg.
"""

import time
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np
from scipy.spatial import Delaunay

from scripts.configure import (
    settings, get_output_resolution, get_crf, get_codec,
    TEMP_DIR, OUTPUT_DIR, DLIB_MODEL
)
from scripts.utilities import (
    get_ram_stats, get_folder_size_gb, generate_output_filename,
    clear_temp, find_ffmpeg, check_dlib_model, run_cmd, format_bytes
)
from scripts.displays import (
    show_generation_header, show_status_line, show_summary, show_error
)

# Optional dlib
try:
    import dlib
    HAS_DLIB = True
except ImportError:
    HAS_DLIB = False
    dlib = None


def load_and_resize(path: str, size: Tuple[int, int]) -> Optional[np.ndarray]:
    """Load image as BGR and resize to target (width, height)."""
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        return None
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def get_face_landmarks(img: np.ndarray) -> Optional[np.ndarray]:
    """Return 68 facial landmarks as Nx2 array, or None."""
    if not HAS_DLIB or not check_dlib_model():
        return None
    try:
        detector = dlib.get_frontal_face_detector()
        predictor = dlib.shape_predictor(str(DLIB_MODEL))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = detector(gray, 1)
        if len(faces) == 0:
            return None
        # Use largest face
        face = max(faces, key=lambda r: r.width() * r.height())
        shape = predictor(gray, face)
        pts = np.array([[p.x, p.y] for p in shape.parts()], dtype=np.float32)
        return pts
    except Exception:
        return None


def get_grid_points(w: int, h: int, cols: int = 8, rows: int = 6) -> np.ndarray:
    """Uniform grid of control points including the four corners."""
    xs = np.linspace(0, w - 1, cols)
    ys = np.linspace(0, h - 1, rows)
    pts = []
    for y in ys:
        for x in xs:
            pts.append([x, y])
    return np.array(pts, dtype=np.float32)


def get_correspondence_points(img1: np.ndarray, img2: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Obtain matching control points for both images.
    Prefer facial landmarks; otherwise use identical grid points.
    """
    h, w = img1.shape[:2]

    lm1 = get_face_landmarks(img1)
    lm2 = get_face_landmarks(img2)

    if lm1 is not None and lm2 is not None and len(lm1) == len(lm2):
        # Add image corners for stability
        corners = np.array([
            [0, 0], [w - 1, 0], [0, h - 1], [w - 1, h - 1]
        ], dtype=np.float32)
        pts1 = np.vstack([lm1, corners])
        pts2 = np.vstack([lm2, corners])
        return pts1, pts2

    # Fallback: same grid on both images (pure cross-dissolve + mild warp)
    grid = get_grid_points(w, h)
    return grid, grid.copy()


def apply_affine_transform(src: np.ndarray, src_tri: np.ndarray, dst_tri: np.ndarray, size: Tuple[int, int]) -> np.ndarray:
    """Warp the triangular region of src to the destination triangle."""
    # Get bounding rectangles
    r1 = cv2.boundingRect(np.float32([src_tri]))
    r2 = cv2.boundingRect(np.float32([dst_tri]))

    # Offset points by top-left corner of the respective rectangles
    t1_rect = []
    t2_rect = []
    t2_rect_int = []
    for i in range(3):
        t1_rect.append(((src_tri[i][0] - r1[0]), (src_tri[i][1] - r1[1])))
        t2_rect.append(((dst_tri[i][0] - r2[0]), (dst_tri[i][1] - r2[1])))
        t2_rect_int.append((int(dst_tri[i][0] - r2[0]), int(dst_tri[i][1] - r2[1])))

    # Mask
    mask = np.zeros((r2[3], r2[2], 3), dtype=np.float32)
    cv2.fillConvexPoly(mask, np.int32(t2_rect_int), (1.0, 1.0, 1.0), 16, 0)

    # Apply affine transform
    img1_rect = src[r1[1]:r1[1] + r1[3], r1[0]:r1[0] + r1[2]]
    size_rect = (r2[2], r2[3])
    warp_mat = cv2.getAffineTransform(np.float32(t1_rect), np.float32(t2_rect))
    warped = cv2.warpAffine(
        img1_rect, warp_mat, size_rect,
        flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
    )

    # Apply mask
    warped = warped * mask
    return warped, r2


def morph_triangle(img1: np.ndarray, img2: np.ndarray, img: np.ndarray,
                   t1: np.ndarray, t2: np.ndarray, t: np.ndarray, alpha: float):
    """Morph one triangle and blend into the output image."""
    # Warp both source triangles toward the intermediate triangle
    warped1, r = apply_affine_transform(img1, t1, t, (img.shape[1], img.shape[0]))
    warped2, _ = apply_affine_transform(img2, t2, t, (img.shape[1], img.shape[0]))

    # Alpha blend
    blend = (1.0 - alpha) * warped1 + alpha * warped2

    # Create mask for the destination triangle
    mask = np.zeros_like(img, dtype=np.float32)
    cv2.fillConvexPoly(mask, np.int32(t), (1, 1, 1), 16, 0)

    # Place into output (only inside the triangle)
    img[r[1]:r[1] + r[3], r[0]:r[0] + r[2]] = \
        img[r[1]:r[1] + r[3], r[0]:r[0] + r[2]] * (1 - mask[r[1]:r[1] + r[3], r[0]:r[0] + r[2]]) + \
        blend * mask[r[1]:r[1] + r[3], r[0]:r[0] + r[2]]


def generate_morph_frame(img1: np.ndarray, img2: np.ndarray,
                         pts1: np.ndarray, pts2: np.ndarray,
                         tri: Delaunay, alpha: float) -> np.ndarray:
    """Produce one intermediate frame at given alpha (0=img1, 1=img2)."""
    # Interpolate control points
    pts = (1.0 - alpha) * pts1 + alpha * pts2

    h, w = img1.shape[:2]
    # Work in float for blending accuracy
    morph = np.zeros((h, w, 3), dtype=np.float32)

    for simplex in tri.simplices:
        t1 = pts1[simplex]
        t2 = pts2[simplex]
        t = pts[simplex]
        morph_triangle(img1.astype(np.float32), img2.astype(np.float32),
                       morph, t1, t2, t, alpha)

    # Clamp and convert back
    morph = np.clip(morph, 0, 255).astype(np.uint8)
    return morph


def encode_with_ffmpeg(frame_pattern: str, output_path: str, fps: int, fmt: str) -> bool:
    """Encode a sequence of frames into the final video/gif."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        show_error("FFmpeg not found. Run the installer or add ffmpeg to PATH.")
        return False

    crf = get_crf()
    codec = get_codec()

    if fmt == "gif":
        # Two-pass palette for better quality GIF
        palette = str(TEMP_DIR / "palette.png")
        cmd1 = [
            ffmpeg, "-y", "-framerate", str(fps),
            "-i", frame_pattern,
            "-vf", "palettegen=stats_mode=diff",
            palette
        ]
        rc, _, err = run_cmd(cmd1)
        if rc != 0:
            # Fallback simple GIF
            cmd = [
                ffmpeg, "-y", "-framerate", str(fps),
                "-i", frame_pattern,
                "-loop", "0",
                output_path
            ]
        else:
            cmd = [
                ffmpeg, "-y", "-framerate", str(fps),
                "-i", frame_pattern, "-i", palette,
                "-lavfi", "paletteuse=dither=bayer:bayer_scale=5",
                "-loop", "0",
                output_path
            ]
    else:
        cmd = [
            ffmpeg, "-y",
            "-framerate", str(fps),
            "-i", frame_pattern,
            "-c:v", codec,
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-r", str(fps),
            output_path
        ]
        if fmt == "mpeg":
            # mpeg4 often needs different flags
            cmd = [
                ffmpeg, "-y",
                "-framerate", str(fps),
                "-i", frame_pattern,
                "-c:v", "mpeg4",
                "-q:v", str(max(2, crf // 4)),
                "-r", str(fps),
                output_path
            ]

    rc, out, err = run_cmd(cmd, timeout=900)
    if rc != 0:
        show_error(f"FFmpeg encoding failed:\n{err[-800:] if err else 'unknown'}")
        return False
    return True


def run_morph() -> bool:
    """
    Main entry: load images, generate frames, encode, show summary.
    Returns True on success.
    """
    img1_path = settings.get("image1", "")
    img2_path = settings.get("image2", "")

    if not img1_path or not img2_path:
        show_error("Both image paths must be configured.")
        return False

    size = get_output_resolution()
    fps = int(settings.get("fps", 30))
    duration = int(settings.get("duration", 10))
    fmt = settings.get("format", "mp4")
    total_frames = max(2, int(fps * duration))

    # Load & resize
    img1 = load_and_resize(img1_path, size)
    img2 = load_and_resize(img2_path, size)
    if img1 is None or img2 is None:
        show_error("Could not load one or both images.")
        return False

    # Correspondence points
    pts1, pts2 = get_correspondence_points(img1, img2)

    # Delaunay on the average geometry (or on pts1)
    avg_pts = (pts1 + pts2) / 2.0
    try:
        tri = Delaunay(avg_pts)
    except Exception as e:
        show_error(f"Triangulation failed: {e}")
        return False

    clear_temp()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    show_generation_header()
    start = time.time()

    # Generate frames to temp as PNG sequence (memory-friendly)
    frame_files = []
    for i in range(total_frames):
        alpha = i / (total_frames - 1) if total_frames > 1 else 0.0
        frame = generate_morph_frame(img1, img2, pts1, pts2, tri, alpha)

        fname = TEMP_DIR / f"frame_{i:05d}.png"
        cv2.imwrite(str(fname), frame)
        frame_files.append(fname)

        # Periodic status
        if i % max(1, total_frames // 50) == 0 or i == total_frames - 1:
            size_so_far = get_folder_size_gb(TEMP_DIR)
            show_status_line(i + 1, total_frames, size_so_far)

    print()  # newline after progress bar

    # Encode
    print("  Encoding final file with FFmpeg...")
    out_name = generate_output_filename(fmt)
    out_path = str(OUTPUT_DIR / out_name)
    pattern = str(TEMP_DIR / "frame_%05d.png")

    success = encode_with_ffmpeg(pattern, out_path, fps, fmt)

    # Cleanup temp frames
    clear_temp()

    elapsed = time.time() - start
    if success and Path(out_path).is_file():
        final_size = Path(out_path).stat().st_size / (1024 * 1024)
        settings["last_output"] = out_path
        from scripts.configure import save_settings
        save_settings()
        show_summary(out_path, elapsed, total_frames, final_size)
        return True
    else:
        show_error("Encoding finished but output file was not created.")
        return False
