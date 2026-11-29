@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

docker compose logs -f --tail=100
if errorlevel 1 (
  echo [失败] 无法读取日志，请确认容器已启动（scripts\start.bat）。
  exit /b 1
)
endlocal