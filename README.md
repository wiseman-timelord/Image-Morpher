# Image-Morpher
Status: Alpha

### Description:
A smaller python 3.12 Windows 10 program, it does not have GUI, we have text display, the purpose is simple, we would need a menu displaying 2 image locations, the user can configure the full path by pasting in "DRIVE:\full\path\to\image.jpg" including other common formats and variants for example png/jpeg. the user will set the locations of 2 images, then select go. The program will also have option to configure output options, ie size 480p/720p, fps 15/30, timeTakenInSeconds 5/10/15/20/30/45/60, output format gif/mp4/avi/mpeg, compression Quality/Regular/Compact. 2 images in, 1 movie out. Some kind of display in a loop, for when recording, we would record to memory, them save as file. We would also be displaying stat "RamUsageGB / freeRamGB", and "SizeSoFarGB", "Detect files present in output folder, and merge labels of images using spacy, to create "OutputFileLabel_000.Ext" For whatever extension are currently configured, but not actually creating the file until creation finished. After genertaion of specified morph video then summary display, press enter to return to menu.

### Scripts:
```
.\launcher.py (initialization/shutdown, main loop)
.\installer.py (install requirements, download tools, create jsons)
.\Image-Morph.bat
.\scripts\
.\configure.py (load/save json, load ini, global variables/constants)
.\scripts\displays.py (displays/menus)
.\scripts\morphing.py (morphing code)
.\scripts\utilities.py (functions that dont fit elsewhere)
.\VENV\ (virtual environment for python libraries installation) 
.\data\persistent.json (program settings)
.\data\constants.ini (detections during install, ie windows version, python version)
.\data\* (other files downloaded such as command-line tools or whatever) 

```

### Preview:
- Batch menu would be like...
```
================================================================================
      Image-Morph: Batch Menu
================================================================================










      1. Run Main Program

      2. Run Installation










================================================================================
Selection; Menu Options = 1-2, Exit Batch = X:


```

### Development:
research with GLM 5.3 was like...
`````
Excellent, this clarifies your project requirements perfectly. You're building an **automated command-line tool** for image morphing that requires minimal user configuration. This is a common and powerful approach for tools that need to be integrated into workflows or scripts.

Based on your goals, here are the **optimal tools and libraries** for your Python 3.12 project on Windows 10 22H2, followed by a detailed architectural plan.

### 🧠 Recommended Technology Stack

```
| Component                            | Recommended Tool/Library             | Role in Your Program                                                                                                                                                                     | Why It's the Best Choice                                                                                                                    |
| :----------------------------------- | :----------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------ |
| **Core Image Processing**            | **OpenCV (`opencv-python`)**         | The workhorse for all image manipulation, warping, and blending. Its `estimateAffine2D` and `warpAffine` functions are perfect for creating smooth morphs 【turn0search1】【turn0search12】. | Fast, reliable, industry-standard, excellent documentation, and handles the heavy lifting for geometric transformations.                    |
| **Facial Landmark Detection**        | **Dlib (`dlib`)**                    | **Crucial** if your images might contain faces. It provides highly accurate 68-point facial landmarks, enabling precise and natural face morphing 【turn0search25】【turn0search29】.        | The de facto standard for facial landmark detection. Its 68-point model is perfect for defining feature correspondence for morphing.        |
| **Delaunay Triangulation**           | **SciPy (`scipy`)**                  | Used to generate the triangulation mesh over the landmark points, which is essential for warping the images correctly 【turn0search26】.                                                   | Provides a robust and efficient implementation of Delaunay triangulation, a critical step in the morphing algorithm.                        |
| **Video Encoding & Compression**     | **FFmpeg** (called via `subprocess`) | The ultimate tool for encoding your generated frame sequence into a video file with your specified compression settings and format 【turn0search34】【turn0search38】.                       | Industry-standard, incredibly powerful, supports virtually all formats and codecs, and allows precise control over quality and compression. |
| **Frame Generation & Interpolation** | **FFmpeg's `minterpolate` filter**   | Can be used to generate intermediate frames between your keyframes, creating ultra-smooth motion 【turn0search30】【turn0search36】.                                                         | Reduces the computational load on Python, produces high-quality results, and is a single command away.                                      |
| **Configuration Handling**           | **Python's `argparse`**              | Parses command-line arguments for your basic configuration options (input images, output format, compression level).                                                                     | Simple, built-in, and perfect for handling command-line arguments without extra dependencies.                                               |
| **Temporary File Handling**          | **Python's `tempfile`**              | Manages the temporary image frames generated during the morphing process.                                                                                                                | Built-in, safe, and handles cleanup automatically.                                                                                          |
```

### 🔄 High-Level Program Workflow

The following diagram outlines the complete workflow of your program, from input to output:

```mermaid
flowchart LR
A[User Input<br>Images & Settings] --> B[Load & Preprocess Images]

subgraph B [Image Preprocessing]
direction LR
B1[Read Image Pair]
B2[Check for Faces<br>using Dlib]
B2 --> B3{Faces Found?}
B3 -- Yes --> B4[Extract Facial Landmarks<br>using Dlib]
B3 -- No --> B5[Detect Feature Points<br>using ORB/SIFT]
B4 --> B6[Ensure Point Correspondence]
B5 --> B6
end

B6 --> C[Generate Morphing Frames]
subgraph C [Core Morphing Loop<br>for each frame α ∈ (0,1)]
direction LR
C1[Interpolate Landmarks]
C2[Warp Images using OpenCV]
C3[Cross-Dissolve Images]
C4[Save Frame to Temp Dir]
end

C --> D[Encode Video using FFmpeg]
subgraph D [Video Encoding]
direction LR
D1[Assemble Frame Sequence]
D2[Apply Compression<br>Settings e.g., CRF, codec]
D3[Set Output Format<br>e.g., MP4, AVI]
D4[Write Video File]
end

D --> E[Output Video]
```

### ⚙️ Detailed Implementation Plan & Tool Integration

Here’s how to integrate these tools into your Python program:

#### 1. Configuration & Input Handling
Your program will use `argparse` to accept command-line arguments:
* **Required Arguments:**
* `image1`: Path to the first source image.
* `image2`: Path to the second source image.
* `output`: Path for the output video file (e.g., `output.mp4`).
* **Optional Arguments with Smart Defaults:**
* `--duration`: Duration of the video in seconds (Default: 10, Range: 5-60).
* `--fps`: Frames per second for the output video (Default: 30).
* `--format`: Output video format (Default: `mp4`, Supported: `mp4`, `avi`, `mov`, `mkv`).
* `--compression`: Compression quality (Default: `23` for H.264, Lower = Better Quality & Larger File, Range: 0-51).
* `--interpolate`: Enable frame interpolation using FFmpeg for smoother motion (Default: `True`).

#### 2. Image Loading & Preprocessing
* Use **OpenCV** (`cv2.imread()`) to load the images.
* Use **Dlib** to detect if faces are present in the images. If faces are found, extract the 68 facial landmarks. If no faces are detected, fall back to a general feature matching algorithm (e.g., using ORB or SIFT features from OpenCV) to establish correspondence points between the images.

#### 3. The Morphing Process
This is the core of your program, executed in a loop for each frame of the video:
1. **Interpolate Landmarks:** For each frame `α` (from 0.0 to 1.0), calculate the intermediate positions of all control points by linearly interpolating between the corresponding points in Image 1 and Image 2.
2. **Triangulate:** Perform **Delaunay triangulation** on the interpolated points using `scipy.spatial.Delaunay` 【turn0search26】.
3. **Warp Images:** For each triangle in the triangulation, calculate an affine transformation matrix using `cv2.estimateAffine2D()` that maps the corresponding triangle in Image 1 to the interpolated triangle in the current frame. Use `cv2.warpAffine()` to apply this transformation to the corresponding region of Image 1. Repeat this for Image 2 【turn0search1】【turn0search16】.
4. **Blend Images:** Use `cv2.addWeighted()` to cross-dissolve the two warped images using `α` and `(1 - α)` as the blending weights 【turn0search6】.
5. **Save Frame:** Save the resulting frame as a temporary image file (e.g., using `cv2.imwrite()` to `frame_%04d.png` in a temporary directory created with `tempfile`).

#### 4. Video Encoding with FFmpeg
Once all frames are generated, call FFmpeg via Python's `subprocess` module to encode them into the final video.
* **Command Structure:** The exact command will be dynamically constructed based on user settings. Here’s a robust example:
```bash
ffmpeg -framerate {fps} -i {temp_dir}/frame_%04d.png -c:v libx264 -crf {compression} -pix_fmt yuv420p -r {fps} {output_file}
```
* **With Interpolation (if enabled):** To leverage FFmpeg's superior motion interpolation, you can generate frames at a lower rate (e.g., 15fps) and then ask FFmpeg to interpolate them to the desired output rate (e.g., 30fps) during encoding:
```bash
# Generate frames at 15fps first, then encode with interpolation
ffmpeg -framerate 15 -i {temp_dir}/frame_%04d.png -vf "minterpolate=fps={fps}:mi_mode=mci" -c:v libx264 -crf {compression} -pix_fmt yuv420p -r {fps} {output_file}
```
This can significantly speed up the Python processing phase while maintaining smooth output.

### 🚀 Installation & Setup Guide

Follow these steps to set up the required tools on your Windows 10 22H2 system:

1. **Install Python 3.12** from [python.org](https://www.python.org/downloads/). **Ensure you check "Add Python to PATH" during installation**.

2. **Install Required Python Libraries:**
Open Command Prompt and run:
```bash
pip install opencv-python numpy scipy dlib
```
> ⚠️ **Important Note on Dlib Installation:** Installing `dlib` on Windows requires a C++ compiler. You **must** first install **CMake** and **Visual Studio Build Tools** (specifically, the "Desktop development with C++" workload). Only after that should you run `pip install dlib`. If you encounter issues, search for pre-compiled `dlib` wheels for Python 3.12 on Windows.

3. **Download & Install FFmpeg**:
* Go to [gyan.dev/ffmpeg/builds](https://www.gyan.dev/ffmpeg/builds/) (recommended for stable builds).
* Download the **"full" build** (e.g., `ffmpeg-7.0.2-full_build.zip`).
* Extract the ZIP file to a permanent location (e.g., `C:\ffmpeg`).
* **Add FFmpeg to your System PATH:** This is critical.
1. Press `Win + S`, search for "Environment Variables", and select "Edit the system environment variables".
2. Click "Environment Variables...".
3. Under "System variables", find and select the `Path` variable, then click "Edit...".
4. Click "New" and add the path to your FFmpeg `bin` directory (e.g., `C:\ffmpeg\bin`).
5. Click OK on all windows to save changes.
* Verify installation by opening a **new** Command Prompt and typing `ffmpeg -version`. You should see version information.

4. **Download Dlib's Facial Landmark Model**:
* Download the pre-trained model file `shape_predictor_68_face_landmarks.dat` from [dlib's official model repository](http://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2).
* Extract it and place the `.dat` file in your project directory or a known system path.

### 📊 Output Configuration & Compression Explained

Your program will expose compression settings that map directly to FFmpeg's powerful options:

```
| Compression Setting     | FFmpeg Parameter (libx264) | What It Controls                                                                                    | Recommended Range                                                    |
| :---------------------- | :------------------------- | :-------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------- |
| **Quality Level (CRF)** | `-crf {value}`             | The primary quality knob. **Lower = Better Quality & Larger File.** `0` is lossless, `51` is worst. | `18-28` (Default: `23`)                                              |
| **Video Codec**         | `-c:v libx264`             | The encoding algorithm. H.264 is universally compatible.                                            | `libx264` (Default), `libx265` (Better compression), `mpeg4` (Older) |
| **Pixel Format**        | `-pix_fmt yuv420p`         | Ensures compatibility with all players and devices.                                                 | `yuv420p` (Always use this)                                          |
| **Output Format**       | `-f mp4`                   | The container format.                                                                               | `mp4` (Default), `avi`, `mov`, `mkv`                                 |
```

Your program will translate user-friendly settings (like "High Quality" or "Web Compatible") into these precise FFmpeg parameters.

### 🧪 Example Usage & Expected Output

Assuming you have two images `cat.jpg` and `dog.jpg`, here’s how a user might run your program:

**Command:**
```bash
python morpher.py cat.jpg dog.jpg output.mp4 --duration 15 --compression 20 --interpolate
```

**What the program does:**
1. Loads both images.
2. Detects faces (if any) and extracts landmarks. If no faces, detects general feature points.
3. Generates 450 frames (15 seconds * 30 fps) by warping and blending the images based on interpolated landmarks.
4. Saves these frames to a temporary directory.
5. Calls FFmpeg to encode these frames into `output.mp4` with high quality (CRF 20) and enables smooth motion interpolation.

**Expected Output:** A high-quality MP4 video file named `output.mp4` that smoothly morphs the cat into the dog over 15 seconds, with a file size proportional to the quality setting and duration.

### 💡 Critical Implementation Considerations

* **Performance:** Morphing is CPU-intensive. For a 5-60 second video at 30fps, you're generating 150-1800 images. This process will take time. Your program should print progress updates to the console (e.g., "Generating frame 100/450...").
* **Memory Management:** Large images can consume significant RAM. Consider adding a `--resize` option to scale down input images to a consistent, manageable resolution (e.g., 1280x720) before processing.
* **Error Handling:** Implement robust error checking, especially around external commands. Verify that input files exist, that FFmpeg is installed and accessible, and that the morphing process doesn't fail unexpectedly. Use `try-catch` blocks around subprocess calls.
* **Temporary File Cleanup:** Always use a `try-finally` block or Python's `tempfile.TemporaryDirectory()` context manager to ensure temporary image frames are deleted after the video is encoded, even if an error occurs.

### 🚫 What to Avoid (Based on Search Results)

The search results also mention tools like **Python Image Morpher (PIM)** 【turn0search2】【turn0search4】, which is a GUI tool, and **Fun Morph** 【turn0search3】, which is a Windows application. While these are interesting, they **do not fit your requirements**:
1. **PIM is GUI-based:** You explicitly stated no GUI.
2. **Fun Morph is a separate application:** You want to build this into a Python program, not call external GUI apps.
3. **They lack the integration and automation:** Your goal is a seamless, automated pipeline from images to video, which is best achieved by combining the power of OpenCV/Dlib for processing and FFmpeg for encoding.

By leveraging the recommended stack, you are building a professional-grade, extensible, and automated morphing tool. This approach gives you the most control and produces the highest quality results. Good luck with your project
```

Lets make this program. Go. When done present all scripts in a zip. Remember file structure mentioned.
