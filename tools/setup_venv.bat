@echo off
rem Makes sure .venv works on this machine and has the requirements installed.
rem Called by run.bat and build.bat from the project folder.
rem pip writes the version record last, so this also catches half-finished installs
.venv\Scripts\python.exe -c "import importlib.metadata as m, PySide6.QtWidgets, PySide6.QtSvg, PySide6.QtMultimedia, numpy; m.version('PySide6-Essentials'); m.version('PySide6-Addons'); m.version('numpy')" >nul 2>nul && exit /b 0

.venv\Scripts\python.exe -c "" >nul 2>nul
if errorlevel 1 (
    if exist .venv (
        echo The .venv folder was made for another Python installation - recreating it.
        rmdir /s /q .venv
    )
    echo Creating .venv ...
    where py >nul 2>nul
    if errorlevel 1 (python -m venv .venv) else (py -3 -m venv .venv)
    if not exist .venv\Scripts\python.exe (
        echo Could not create .venv. Install Python 3.10 or newer from python.org.
        exit /b 1
    )
)
echo Installing ScreenSnap's packages - first run only, about 140 MB. This takes a few minutes...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo Installing the packages failed.
    exit /b 1
)
exit /b 0
