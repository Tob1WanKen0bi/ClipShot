@echo off
rem Starts ClipShot from source. The first run sets up .venv.
cd /d "%~dp0"
call tools\setup_venv.bat || goto :failed
start "" .venv\Scripts\pythonw.exe clipshot.pyw %*
exit /b 0

:failed
echo.
echo ClipShot could not be set up - see the messages above.
pause
exit /b 1
