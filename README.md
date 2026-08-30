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
Currently it installs correct, but is fading instead of morphing...
1. Correct morphing code, determine if its possible to intelligently morph, or if its all gimmicks or misleading faith by Grok.
