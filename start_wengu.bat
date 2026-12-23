@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Please install Python 3.10 or newer first.
  pause
  exit /b 1
)
echo Starting WenGu local review desk at http://127.0.0.1:8765 ...
echo Press Ctrl+C to stop. Student data stays on this computer.
python -m wengu web --port 8765
pause
