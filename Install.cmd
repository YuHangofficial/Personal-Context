@echo off
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo Python 3.11+ is required. Install from https://www.python.org/downloads/windows/ and enable PATH.
  pause
  exit /b 1
)
python bootstrap.py
if errorlevel 1 (
  echo Installation failed. Read the error above and retry. Existing data is preserved.
  pause
  exit /b 1
)
echo Installation complete. Open Start.cmd to begin.
pause
