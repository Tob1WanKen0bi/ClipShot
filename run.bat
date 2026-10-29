@echo off
rem Starts ScreenSnap from source. The first run sets up .venv.
cd /d "%~dp0"
call tools\setup_venv.bat || goto :failed
start "" .venv\Scripts\pythonw.exe screensnap.pyw %*
exit /b 0

:failed
echo.
echo ScreenSnap could not be set up - see the messages above.
pause
exit /b 1
