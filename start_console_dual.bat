@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo ============================================================
echo     步道乐跑 · 双开控制台（同时连接 MuMu #0 与 #1）
echo ============================================================
echo.
set "PY_EXE=python"
python --version >nul 2>&1
if errorlevel 1 (
    if exist "C:\Python312\python.exe" (
        set "PY_EXE=C:\Python312\python.exe"
    )
)
if not exist "config_vm0.json" (
    if exist "config.json" (
        copy /y "config.json" "config_vm0.json" >nul
    )
)
if not exist "config_vm1.json" (
    if exist "config.json" (
        copy /y "config.json" "config_vm1.json" >nul
    )
)
start "步道乐跑控制台 #0" "%PY_EXE%" -u console.py --config config_vm0.json --vm-index 0
start "步道乐跑控制台 #1" "%PY_EXE%" -u console.py --config config_vm1.json --vm-index 1
