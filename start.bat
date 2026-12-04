@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 本地检索工作台

if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到运行环境 .venv，请先执行：python -m venv .venv
  pause
  exit /b 1
)

echo ==========================================
echo   本地检索工作台
echo   地址：http://127.0.0.1:8765
echo   关闭本窗口即停止服务
echo ==========================================
echo.

start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8765"

".venv\Scripts\python.exe" -m app.main

echo.
echo 服务已停止。
pause
