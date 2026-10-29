@echo off
rem Builds a standalone ScreenSnap (no Python needed on the target PC):
rem   build.bat           dist\ScreenSnap\ScreenSnap.exe plus its files (starts faster)
rem   build.bat onefile   dist\ScreenSnap.exe, one file to copy around (unpacks itself on start)
cd /d "%~dp0"
set MODE=--onedir
set OUT=dist\ScreenSnap\ScreenSnap.exe
if /i "%~1"=="onefile" (
    set MODE=--onefile
    set OUT=dist\ScreenSnap.exe
)
call tools\setup_venv.bat || (pause & exit /b 1)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check pyinstaller
.venv\Scripts\python.exe tools\make_icon.py
.venv\Scripts\pyinstaller.exe --noconfirm --windowed %MODE% --name ScreenSnap ^
    --icon assets\screensnap.ico ^
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore ^
    --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml ^
    screensnap.pyw || (echo Build failed. & exit /b 1)
echo.
echo Done: %OUT%
