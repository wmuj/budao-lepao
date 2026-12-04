@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo ============================================================
echo         步道乐跑 · 校园定向打卡全自动跑
echo ============================================================
echo.
echo [说明] 脚本将全自动处理：
echo   1. 读取 config.json 中的学校、轨迹、里程和打卡点设置
echo   2. 未配置时使用默认配速 6.0、里程 2.05 公里、2 个打卡点
echo   3. 连续两次有效读数达标后，自动长按结束并保存
echo   首次使用可运行 python campus_run.py --init-config 创建配置
echo.
set "PY_EXE=python"
python --version >nul 2>&1
if errorlevel 1 (
    if exist "C:\Python312\python.exe" (
        set "PY_EXE=C:\Python312\python.exe"
    )
)
"%PY_EXE%" -u campus_run.py --auto-start --auto-finish %*
pause
