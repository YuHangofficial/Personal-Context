@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please run Install.cmd first.
  pause
  exit /b 1
)
echo.
echo  Personal Context - Functional Alpha
echo  Data directory: %LOCALAPPDATA%\PersonalAIContextPreview-V6
echo  The published preview's data directory is refused by this build.
echo.
".venv\Scripts\python.exe" main.py manage
pause
