@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo ============================================================
echo        步道乐跑 · 可视化桌面控制台（摇杆 / 路线 / 工具）
echo ============================================================
echo.
set "PY_EXE=python"
python --version >nul 2>&1
if errorlevel 1 (
    if exist "C:\Python312\python.exe" (
        set "PY_EXE=C:\Python312\python.exe"
    )
)
"%PY_EXE%" -u console.py %*
if errorlevel 1 pause
