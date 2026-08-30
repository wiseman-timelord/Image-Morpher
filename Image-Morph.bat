:: Initialization
@echo off
setlocal enabledelayedexpansion
title Image-Morph Batch
color 80

:: CRITICAL: always return to the folder that contains this .bat
:: (especially important when launched "Run as Administrator")
cd /d "%~dp0"

echo Initialization Complete.
timeout /t 1 >nul
mode con cols=80 lines=25
powershell -noprofile -command "& { $w = $Host.UI.RawUI; $b = $w.BufferSize; $b.Height = 6000; $w.BufferSize = $b; }"

:: CHECK ADMIN BLOCK
net session >nul 2>&1
if %errorLevel% NEQ 0 (
    echo Error: Admin Required!
    timeout /t 2 >nul
    echo Right Click, Run As Administrator.
    timeout /t 2 >nul
    goto :end_of_file
)
echo Status: Administrator
timeout /t 1 >nul

:menu
cls
echo ================================================================================
echo       Image-Morph: Batch Menu
echo ================================================================================
echo.
echo.
echo.
echo.
echo.
echo.
echo.
echo       1. Run Main Program
echo.
echo       2. Run Installation
echo.
echo.
echo.
echo.
echo.
echo.
echo ================================================================================
set /p choice="Selection; Menu Options = 1-2, Exit Batch = X: "

if /i "%choice%"=="1" goto run_main
if /i "%choice%"=="2" goto run_install
if /i "%choice%"=="X" goto end
if /i "%choice%"=="x" goto end
echo Invalid selection.
timeout /t 2 >nul
goto menu

:run_main
if exist "VENV\Scripts\activate.bat" (
    call VENV\Scripts\activate.bat
    python launcher.py
    call deactivate
) else (
    echo Virtual environment not found. Please run Installation first.
    pause
)
goto menu

:run_install
python installer.py
pause
goto menu

:end
:end_of_file
echo Exiting...
endlocal
exit /b 0
