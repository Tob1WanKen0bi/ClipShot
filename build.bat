@echo off
rem Builds a standalone ClipShot (no Python needed on the target PC):
rem   build.bat            dist\ClipShot\ClipShot.exe plus its files (starts faster)
rem   build.bat onefile    dist\ClipShot.exe, one file to copy around (unpacks itself on start)
rem   build.bat installer  the one-file build, then dist\ClipShot-Setup.exe that installs it
rem                        (needs Inno Setup 7: winget install JRSoftware.InnoSetup.7)
cd /d "%~dp0"
set MODE=--onedir
set OUT=dist\ClipShot\ClipShot.exe
set DEST=dist\ClipShot
set INSTALLER=
if /i "%~1"=="installer" set INSTALLER=1
if /i "%~1"=="onefile" set INSTALLER=0
if defined INSTALLER (
    set MODE=--onefile
    set OUT=dist\ClipShot.exe
    set DEST=dist
)
if "%INSTALLER%"=="1" (
    call :find_iscc
    if not defined ISCC (
        echo Inno Setup 7 is needed to build the installer. Install it with
        echo     winget install JRSoftware.InnoSetup.7
        echo or from https://jrsoftware.org/isdl.php ^(an install for yourself only is enough^).
        exit /b 1
    )
)
call tools\setup_venv.bat || (pause & exit /b 1)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check pyinstaller
.venv\Scripts\python.exe tools\make_icon.py
rem the licences go inside the program too, where the About box shows them
.venv\Scripts\python.exe tools\copy_licenses.py --bundle build\licenses >nul || (echo Gathering the licences failed. & exit /b 1)
rem run PyInstaller through python.exe: pyinstaller.exe keeps the folder it was installed in and fails once the project folder is renamed
.venv\Scripts\python.exe -m PyInstaller --noconfirm --windowed %MODE% --name ClipShot ^
    --icon assets\clipshot.ico --add-data "build\licenses;licenses" ^
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore ^
    --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml ^
    clipshot.pyw || (echo Build failed. & exit /b 1)
rem the licences go next to the .exe: share them with it
.venv\Scripts\python.exe tools\copy_licenses.py %DEST% >nul || (echo Copying the licences failed. & exit /b 1)
if "%INSTALLER%"=="1" (
    "%ISCC%" /Q installer\clipshot.iss || (echo Building the installer failed. & exit /b 1)
    set OUT=dist\ClipShot-Setup.exe
)
echo.
echo Done: %OUT%
exit /b 0

:find_iscc
rem a copy installed for this user or for everyone, else one on the PATH
set ISCC=
for %%d in ("%LOCALAPPDATA%\Programs" "%ProgramFiles%" "%ProgramFiles(x86)%") do (
    if not defined ISCC if exist "%%~d\Inno Setup 7\ISCC.exe" set "ISCC=%%~d\Inno Setup 7\ISCC.exe"
)
if not defined ISCC for %%p in (ISCC.exe) do if not "%%~$PATH:p"=="" set "ISCC=%%~$PATH:p"
exit /b 0
