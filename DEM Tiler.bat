@echo off
rem Double-click to start the app (Windows). A project folder can be dropped on this file to open it.
cd /d "%~dp0"
if not exist ".venv\Lib\site-packages\PySide6" (
    echo The Python environment of this folder is missing or incomplete. See "Setup" in README.md.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m tiler.ui %*
