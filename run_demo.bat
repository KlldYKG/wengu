@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Please install Python 3.10 or newer first.
  pause
  exit /b 1
)
python -m wengu demo --out output\demo
echo.
echo Demo artifacts are in the output\demo folder. See output\demo\DEMO_SUMMARY.md
pause
