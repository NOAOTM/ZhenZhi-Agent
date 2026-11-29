@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

echo 停止并移除容器（数据卷与模型均保留）...
docker compose down
if errorlevel 1 (
  echo [失败] 停止失败，请确认 Docker Desktop 已运行。
  exit /b 1
)
echo 已停止。数据保留在 keyan-backend-data 卷中，宿主机 Ollama 模型不受影响。
endlocal