@echo off
rem Builds dist\ScreenSnap\ScreenSnap.exe (standalone, no Python needed)
cd /d "%~dp0"
call tools\setup_venv.bat || (pause & exit /b 1)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check pyinstaller
.venv\Scripts\python.exe tools\make_icon.py
.venv\Scripts\pyinstaller.exe --noconfirm --windowed --name ScreenSnap ^
    --icon assets\screensnap.ico ^
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore ^
    --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml ^
    screensnap.pyw
echo.
echo Done: dist\ScreenSnap\ScreenSnap.exe
