@echo off
rem Builds a standalone ClipShot (no Python needed on the target PC):
rem   build.bat           dist\ClipShot\ClipShot.exe plus its files (starts faster)
rem   build.bat onefile   dist\ClipShot.exe, one file to copy around (unpacks itself on start)
cd /d "%~dp0"
set MODE=--onedir
set OUT=dist\ClipShot\ClipShot.exe
set DEST=dist\ClipShot
if /i "%~1"=="onefile" (
    set MODE=--onefile
    set OUT=dist\ClipShot.exe
    set DEST=dist
)
call tools\setup_venv.bat || (pause & exit /b 1)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check pyinstaller
.venv\Scripts\python.exe tools\make_icon.py
rem the licences go inside the program too, where the About box shows them
.venv\Scripts\python.exe tools\copy_licenses.py --bundle build\licenses >nul || (echo Gathering the licences failed. & exit /b 1)
.venv\Scripts\pyinstaller.exe --noconfirm --windowed %MODE% --name ClipShot ^
    --icon assets\clipshot.ico --add-data "build\licenses;licenses" ^
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore ^
    --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml ^
    clipshot.pyw || (echo Build failed. & exit /b 1)
rem the licences go next to the .exe: share them with it
.venv\Scripts\python.exe tools\copy_licenses.py %DEST% >nul || (echo Copying the licences failed. & exit /b 1)
echo.
echo Done: %OUT%
