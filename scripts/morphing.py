"""
Core image morphing engine.
Uses OpenCV + optional dlib for facial landmarks + SciPy Delaunay.
Falls back to ORB feature matching for non-face images so real geometric morphing occurs.
"""

import time
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np
from scipy.spatial import Delaunay

from scripts.configure import (
    settings, get_output_resolution, get_crf, get_codec, is_hw_vulkan_codec,
    get_const, TEMP_DIR, OUTPUT_DIR, DLIB_MODEL
)
from scripts.utilities import (
    get_ram_stats, get_folder_size_gb, generate_output_filename,
    clear_temp, find_ffmpeg, check_dlib_model, run_cmd
)
from scripts.displays import (
    show_generation_header, show_status_line, show_summary, show_error
)

try:
    import dlib
    HAS_DLIB = True
except ImportError:
    HAS_DLIB = False
    dlib = None


def load_and_resize(path: str, size: Tuple[int, int]) -> Optional[np.ndarray]:
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        return None
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def get_face_landmarks(img: np.ndarray) -> Optional[np.ndarray]:
    if not HAS_DLIB or not check_dlib_model():
        return None
    try:
        detector = dlib.get_frontal_face_detector()
        predictor = dlib.shape_predictor(str(DLIB_MODEL))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = detector(gray, 1)
        if len(faces) == 0:
            return None
        face = max(faces, key=lambda r: r.width() * r.height())
        shape = predictor(gray, face)
        return np.array([[p.x, p.y] for p in shape.parts()], dtype=np.float32)
    except Exception:
        return None


def get_boundary_points(w: int, h: int, n_edge: int = 5) -> np.ndarray:
    """Evenly spaced points along the four edges (includes corners)."""
    pts = []
    # top & bottom
    for i in range(n_edge):
        x = i * (w - 1) / (n_edge - 1)
        pts.append([x, 0])
        pts.append([x, h - 1])
    # left & right (skip corners already added)
    for i in range(1, n_edge - 1):
        y = i * (h - 1) / (n_edge - 1)
        pts.append([0, y])
        pts.append([w - 1, y])
    return np.array(pts, dtype=np.float32)


def get_orb_correspondences(img1: np.ndarray, img2: np.ndarray,
                            max_features: int = 800, keep: int = 60) -> Tuple[np.ndarray, np.ndarray]:
    """
    Detect ORB features, match them, keep the strongest geometric matches.
    Returns two Nx2 arrays of corresponding points.
    """
    gray1 = cv2.cvtColor(img1, cv2.COLOR_BGR2GRAY)
    gray2 = cv2.cvtColor(img2, cv2.COLOR_BGR2GRAY)

    orb = cv2.ORB_create(nfeatures=max_features, scaleFactor=1.2, nlevels=8)
    kp1, des1 = orb.detectAndCompute(gray1, None)
    kp2, des2 = orb.detectAndCompute(gray2, None)

    if des1 is None or des2 is None or len(kp1) < 8 or len(kp2) < 8:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32)

    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    raw = bf.knnMatch(des1, des2, k=2)

    # Lowe's ratio test
    good = []
    for pair in raw:
        if len(pair) == 2:
            m, n = pair
            if m.distance < 0.75 * n.distance:
                good.append(m)

    if len(good) < 8:
        # fall back to cross-check matches
        bf2 = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        good = bf2.match(des1, des2)
        good = sorted(good, key=lambda m: m.distance)[:keep]

    if len(good) < 4:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32)

    good = sorted(good, key=lambda m: m.distance)[:keep]
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good])
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good])

    # Geometric filter via RANSAC fundamental matrix
    if len(pts1) >= 8:
        F, mask = cv2.findFundamentalMat(pts1, pts2, cv2.FM_RANSAC, 3.0, 0.99)
        if mask is not None:
            mask = mask.ravel().astype(bool)
            pts1, pts2 = pts1[mask], pts2[mask]

    return pts1, pts2


def get_correspondence_points(img1: np.ndarray, img2: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Build matched control points for real morphing.
    Priority: faces → ORB features → denser shared grid (still warps less).
    Always appends boundary points so the whole frame is covered.
    """
    h, w = img1.shape[:2]
    boundary = get_boundary_points(w, h, n_edge=6)

    lm1 = get_face_landmarks(img1)
    lm2 = get_face_landmarks(img2)

    if lm1 is not None and lm2 is not None and len(lm1) == len(lm2):
        pts1 = np.vstack([lm1, boundary])
        pts2 = np.vstack([lm2, boundary])
        print(f"  Correspondence: facial landmarks ({len(lm1)} pts) + boundary")
        return pts1, pts2

    # ORB feature matching for general images
    orb1, orb2 = get_orb_correspondences(img1, img2)
    if len(orb1) >= 8:
        pts1 = np.vstack([orb1, boundary])
        pts2 = np.vstack([orb2, boundary])
        print(f"  Correspondence: ORB features ({len(orb1)} matched) + boundary")
        return pts1, pts2

    # Last resort: denser grid – still better than pure fade if we add slight
    # mid-point jitter is NOT done; identical grid = pure dissolve.
    # Instead create a coarse grid that is the same so at least coverage is full.
    print("  Correspondence: boundary + coarse grid (limited warp – images may lack features)")
    grid = []
    for y in np.linspace(0, h - 1, 7):
        for x in np.linspace(0, w - 1, 9):
            grid.append([x, y])
    grid = np.array(grid, dtype=np.float32)
    pts = np.vstack([grid, boundary])
    return pts, pts.copy()


def warp_triangle(src: np.ndarray, src_tri: np.ndarray, dst_tri: np.ndarray) -> Tuple[np.ndarray, tuple]:
    """Warp one triangle from src into the destination triangle geometry."""
    r1 = cv2.boundingRect(np.float32([src_tri]))
    r2 = cv2.boundingRect(np.float32([dst_tri]))

    t1 = np.array([[src_tri[i][0] - r1[0], src_tri[i][1] - r1[1]] for i in range(3)], np.float32)
    t2 = np.array([[dst_tri[i][0] - r2[0], dst_tri[i][1] - r2[1]] for i in range(3)], np.float32)
    t2i = np.int32(t2)

    mask = np.zeros((r2[3], r2[2], 3), np.float32)
    cv2.fillConvexPoly(mask, t2i, (1.0, 1.0, 1.0), 16, 0)

    img_rect = src[r1[1]:r1[1] + r1[3], r1[0]:r1[0] + r1[2]]
    if img_rect.size == 0 or r2[2] <= 0 or r2[3] <= 0:
        return np.zeros((max(1, r2[3]), max(1, r2[2]), 3), np.float32), r2

    mat = cv2.getAffineTransform(t1, t2)
    warped = cv2.warpAffine(img_rect, mat, (r2[2], r2[3]),
                            flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REFLECT_101)
    warped = warped.astype(np.float32) * mask
    return warped, r2


def morph_triangle(img1, img2, out, t1, t2, t, alpha):
    w1, r = warp_triangle(img1, t1, t)
    w2, _ = warp_triangle(img2, t2, t)
    if w1.shape != w2.shape:
        return
    blend = (1.0 - alpha) * w1 + alpha * w2

    # Write only inside the triangle
    y1, y2 = r[1], r[1] + r[3]
    x1, x2 = r[0], r[0] + r[2]
    if y2 > out.shape[0] or x2 > out.shape[1] or y1 < 0 or x1 < 0:
        return
    roi = out[y1:y2, x1:x2]
    # mask from non-zero blend
    m = (blend.sum(axis=2) > 0)[:, :, None]
    roi[:] = roi * (1 - m) + blend * m


def generate_morph_frame(img1, img2, pts1, pts2, tri, alpha) -> np.ndarray:
    pts = (1.0 - alpha) * pts1 + alpha * pts2
    h, w = img1.shape[:2]
    morph = np.zeros((h, w, 3), np.float32)

    for simplex in tri.simplices:
        t1 = pts1[simplex]
        t2 = pts2[simplex]
        t = pts[simplex]
        # skip degenerate triangles
        if cv2.contourArea(np.float32(t)) < 1.0:
            continue
        morph_triangle(img1.astype(np.float32), img2.astype(np.float32),
                       morph, t1, t2, t, alpha)

    return np.clip(morph, 0, 255).astype(np.uint8)


def _ffmpeg_has_encoder(ffmpeg: str, name: str) -> bool:
    """True if `ffmpeg -encoders` lists the given encoder name as a token."""
    rc, out, err = run_cmd([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
    blob = (out or "") + "\n" + (err or "")
    # Lines look like:  V..... libx264              libx264 H.264 / AVC ...
    for line in blob.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == name:
            return True
    return False


def _thread_count() -> str:
    return get_const("cpu", "default_threads", "4") or "4"


def _software_encode_cmd(ffmpeg: str, frame_pattern: str, output_path: str,
                         fps: int, crf: int, codec: str = "libx264") -> list:
    threads = _thread_count()
    if codec == "libx264":
        return [ffmpeg, "-y", "-threads", threads,
                "-framerate", str(fps), "-i", frame_pattern,
                "-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p",
                "-r", str(fps), output_path]
    # Built-in mpeg4 (always present with --enable-gpl); uses -q:v not -crf.
    return [ffmpeg, "-y", "-threads", threads,
            "-framerate", str(fps), "-i", frame_pattern,
            "-c:v", "mpeg4", "-q:v", str(max(2, crf // 4)),
            "-r", str(fps), output_path]


def _vulkan_encode_cmd(ffmpeg: str, frame_pattern: str, output_path: str,
                       fps: int, crf: int, codec: str) -> list:
    # h264_vulkan / hevc_vulkan take -qp + -rc_mode (not -crf). Frames must
    # be uploaded to the selected Vulkan device. gpu_index matches the GPU
    # chosen at install time (constants.ini [vulkan] selected_index).
    gpu_index = get_const("vulkan", "selected_index", "0")
    threads = _thread_count()
    return [ffmpeg, "-y", "-threads", threads,
            "-init_hw_device", f"vulkan=vkdev:{gpu_index}",
            "-filter_hw_device", "vkdev",
            "-framerate", str(fps), "-i", frame_pattern,
            "-vf", "format=nv12,hwupload",
            "-c:v", codec, "-qp", str(crf), "-rc_mode", "cqp",
            "-r", str(fps), output_path]


def encode_with_ffmpeg(frame_pattern: str, output_path: str, fps: int, fmt: str) -> bool:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        show_error("FFmpeg not found. Run the installer.")
        return False

    crf = get_crf()
    codec = get_codec()
    threads = _thread_count()

    if fmt == "gif":
        palette = str(TEMP_DIR / "palette.png")
        cmd1 = [ffmpeg, "-y", "-threads", threads, "-framerate", str(fps),
                "-i", frame_pattern, "-vf", "palettegen=stats_mode=diff", palette]
        rc, _, _ = run_cmd(cmd1)
        if rc == 0:
            cmd = [ffmpeg, "-y", "-threads", threads, "-framerate", str(fps),
                   "-i", frame_pattern, "-i", palette,
                   "-lavfi", "paletteuse=dither=bayer:bayer_scale=5",
                   "-loop", "0", output_path]
        else:
            cmd = [ffmpeg, "-y", "-threads", threads, "-framerate", str(fps),
                   "-i", frame_pattern, "-loop", "0", output_path]
        rc, _, err = run_cmd(cmd, timeout=900)
        if rc != 0:
            show_error(f"FFmpeg encoding failed:\n{(err or '')[-800:]}")
            return False
        return True

    if fmt == "mpeg":
        cmd = _software_encode_cmd(ffmpeg, frame_pattern, output_path, fps, crf, "mpeg4")
        rc, _, err = run_cmd(cmd, timeout=900)
        if rc != 0:
            show_error(f"FFmpeg encoding failed:\n{(err or '')[-800:]}")
            return False
        return True

    def _try(cmd, label: str) -> bool:
        rc, _, err = run_cmd(cmd, timeout=900)
        if rc == 0:
            return True
        return False

    if is_hw_vulkan_codec(codec):
        cmd = _vulkan_encode_cmd(ffmpeg, frame_pattern, output_path, fps, crf, codec)
        if _try(cmd, "h264_vulkan"):
            return True
        print("  h264_vulkan not usable on this GPU/driver.")

    # Software path: prefer libx264 when the binary was built with it;
    # otherwise use built-in mpeg4 (no -crf). Avoids "Unrecognized option crf"
    # on Vulkan-only compiles that lack --enable-libx264.
    has_x264 = _ffmpeg_has_encoder(ffmpeg, "libx264")
    if has_x264:
        print("  Encoding with libx264...")
        cmd = _software_encode_cmd(ffmpeg, frame_pattern, output_path, fps, crf, "libx264")
        rc, _, err = run_cmd(cmd, timeout=900)
        if rc == 0:
            return True
        show_error(f"FFmpeg encoding failed:\n{(err or '')[-800:]}")
        return False

    print("  libx264 not in this FFmpeg build – encoding with mpeg4...")
    cmd = _software_encode_cmd(ffmpeg, frame_pattern, output_path, fps, crf, "mpeg4")
    rc, _, err = run_cmd(cmd, timeout=900)
    if rc != 0:
        show_error(f"FFmpeg encoding failed:\n{(err or '')[-800:]}")
        return False
    return True


def run_morph() -> bool:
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

    img1 = load_and_resize(img1_path, size)
    img2 = load_and_resize(img2_path, size)
    if img1 is None or img2 is None:
        show_error("Could not load one or both images.")
        return False

    pts1, pts2 = get_correspondence_points(img1, img2)
    if len(pts1) < 3:
        show_error("Could not establish correspondence points.")
        return False

    avg = (pts1 + pts2) / 2.0
    try:
        tri = Delaunay(avg)
    except Exception as e:
        show_error(f"Triangulation failed: {e}")
        return False

    clear_temp()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    show_generation_header()
    start = time.time()

    for i in range(total_frames):
        alpha = i / (total_frames - 1) if total_frames > 1 else 0.0
        frame = generate_morph_frame(img1, img2, pts1, pts2, tri, alpha)
        fname = TEMP_DIR / f"frame_{i:05d}.png"
        cv2.imwrite(str(fname), frame)

        if i % max(1, total_frames // 40) == 0 or i == total_frames - 1:
            size_so_far = get_folder_size_gb(TEMP_DIR)
            show_status_line(i + 1, total_frames, size_so_far)

    print()  # finish the progress line
    print("  Encoding final file with FFmpeg...")

    out_name = generate_output_filename(fmt)
    out_path = str(OUTPUT_DIR / out_name)
    pattern = str(TEMP_DIR / "frame_%05d.png")
    success = encode_with_ffmpeg(pattern, out_path, fps, fmt)
    clear_temp()

    elapsed = time.time() - start
    if success and Path(out_path).is_file():
        final_size = Path(out_path).stat().st_size / (1024 * 1024)
        settings["last_output"] = out_path
        # Clear configured image paths after a successful run so the main
        # menu shows "(not set)" again, but keep last_image_dir so the next
        # path entry still prefills the previous folder.
        settings["image1"] = ""
        settings["image2"] = ""
        from scripts.configure import save_settings
        save_settings()
        show_summary(out_path, elapsed, total_frames, final_size)
        return True

    # encode_with_ffmpeg already showed its own error on failure; only
    # report here when encode claimed success but the file is missing.
    if success:
        show_error("Encoding finished but output file was not created.")
    return False