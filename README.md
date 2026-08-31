# Image-Morph
Status: Beta (It morphed using facial recognition or something, this will be improved later. Vulkan install does not work currently)

### Description:
A, Python ~3.12 and Windows ~10, program, to simply programatically morph between 2 images selected by user, into 480p/720p 30/60 FPS, while doing so on either, CPU or Vulkan. It does not have GUI, we have text display, as you can see below. For filenames, it erge labels of 2 images using spacy, to create "OutputFileLabel_000.Ext" For whatever extension are currently configured. After generation of specified morph video then summary display, press enter to return to menu. Installer works like my other installer, to a .venv for isolation of python library versioning. The program generates ini/json, while program loads both and saves settings to json.

### Preview:
- Main program is like...
```
================================================================================
      Image-Morph: Main Menu
================================================================================


    Image 1 : (not set)
    Image 2 : (not set)

    Size: 720p, FPS: 30, Duration: 10s
    Format: mp4, Compression: Regular


--------------------------------------------------------------------------------


    1. Configure Image 1 path
    2. Configure Image 2 path
    3. Configure Output Options


================================================================================
Selection; Options = 1-3, Browse = B, Generate = G, Exit = X:

```
- The Configuration page...
```
================================================================================
      Configure Output Options
================================================================================




  1. Size         [720p]   options: ['480p', '720p']

  2. FPS          [30]   options: [15, 30]

  3. Duration (s) [10]   options: [1, 2, 3, 4, 5]

  4. Format       [mp4]   options: ['gif', 'mp4', 'avi', 'mpeg']
  
  5. Compression  [Regular]   options: ['Quality', 'Regular', 'Compact']




================================================================================
Selection; Menu Options = 1-5, Back to Main = B: 

```
- Here is the diagnostics screen in the installer...
```
================================================================================
    Image-Morph: System Diagnosis
================================================================================
General
  [OK     ] Python             3.12.4  (C:\Program Files\Python312\python
  [OK     ] CPU cores          24
  [OK     ] Git                2.52.0.
  [OK     ] CMake              3.31.6
  [OK     ] NASM               3.02
  [OK     ] YASM               1.3.0
  [OK     ] 7-Zip              7z.exe
Vulkan / compile path
  [OK     ] MSYS2              msys64  (ucrt64)
  [OK     ] shaderc/glslc      glslc.EXE
  [OK     ] vulkaninfo         vulkaninfo.EXE
  [OK     ] Vulkan runtime     vulkan-1.dll
  [OK     ] Visual Studio      BuildTools
  [OK     ] MSVC cl.exe        cl.exe
  [OK     ] MSBuild            MSBuild.exe
Detected Vulkan GPUs
  [0] NVIDIA GeForce GTX 1060 3GB  api=1.4.312 (4211000)
  [1] Radeon (TM) RX 470 Graphics  api=1.3.260 (4206852)

================================================================================
Press Enter to continue to install menus...
```

### Requirements
There are some unusual things, but we want best compile/performance yes? Installer will tell you in first screen diagnostics if anything is out of place, some of them are optional. Some of these should be on path if it cant detect them if default location or program files. Its not awkward, this how to do it...
- Windows 10 (version range t.b.a.)
- Python 3.12 (version range t.b.a.)
- [MSYS2](https://www.msys2.org/) - Similar to Cygwyn, but better for compiling or something. Its new to me.
- Git (version range t.b.a.)
- 7-Zip - For unpacking downloaded packages.
- Vulkan Driver/Card - You should have Vulkan installed, I am using 1.4 driver with a 1.3 card.
- MSVC - Build Tools, Cmake, MsBuild. 
- [FFMPEG](https://www.gyan.dev/ffmpeg/builds/) - The essentials build, ensure bin folder is on path.

### Notation
- During installation and if compiling, use Task Manager to check for activity of threads, and if there is still high activity, then it will still be compiling, most likely.

### Install / Run
- You will need to ensure the things that require internet access such as git or cmake or msys2, this may require you to allow through firewall for each one, re-running installer repeating to re-trigger the access for each new one that had to be installed.

### Scripts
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

### Credits
- Grok/GLM/Claude - Complete program from 1 prompt in Grok (with research added from GLM 5.3), that got the framework there, then took an additional fair amount of re-prompts in various systems to fix/complete/tune, but I was impressed with Groks recent advancements around 2026/08.
- FFMpeg - Thanks for the Library, which awesomely has, downloadable CPU binary and Vulkan compile option, thats my usual preferred installation options.
- Spacy - For the Output file labeling simplification, something I will be carrying over to other projects possibly is intelligent file labeling, ie its not just for history slots on the chatbot.

### Development:
The current plans are...
1. It is correctly morphing not fading, but the quality is a bit iffy...
- It is morphing based on facial recognition between 2 images, however, this is not great, and its somewhat random, but looks like a bad morphs done programmatically. Can this be improved? It uses facial recognition or something, but I would prefer large areas of similar color instead, that logically would be better than facial recognition, but maybe this can be optional in a new Preferences menu in main program, which will be a menu for operation preference (ok yes it has 1 option currently, but lets do it), rather than configuration which is more for outputFormat/hardware related. the configuration for image paths would also go in the new preferences page.

```
main menu in program should now be like...

================================================================================
      Image-Morph: Main Menu
================================================================================

    Image 1 : (not set)
    Image 2 : (not set)

    Size: 720p, FPS: 30, Duration: 10s
    Format: mp4, Compression: Regular


--------------------------------------------------------------------------------


    1. Operational Preferences
    2. Output Configuration


================================================================================
Selection; Options = 1-3, Browse = B, Generate = G, Exit = X:
```

...
- For a comprehensive solution to improving morphing, we could integrate, "Huihui-Qwen3-VL-4B-Thinking-abliterated" and "Huihui-Qwen3-VL-4B-Instruct-abliterated-GGUF", in order to assess the image, then determine commonalities between images, and plot those out roughly, and then know better what is morphing where, or however it would be done best. Possibly this will result in a better morph.
2. Currently it installs correct, but it seems to select the first Vulkan card during install...
- So we either need to detect/select what card to use during start of install during menus, in order to maintain consistency between instllation/compiling and the main program. Changing the GPU in the program could result in different vulkan versions? Something to think about for other projects too, in order to fool proof things. 
- While this is the case people must ensure that their primary GPU has enough ram, or that they select assign a different primary GPU with enough ram.

### Disclaimer
- You the user are responsible the contents for whatever morphing movies result from the images you input into the program.
