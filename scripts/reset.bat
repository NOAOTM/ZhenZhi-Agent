@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

echo [警告] reset 将删除并重建容器、重新构建镜像。
echo        数据卷（对话记录/偏好）与宿主机 Ollama 模型默认保留（不带 -v）。
set /p CONFIRM=确认继续？输入 YES 继续，其它任意键取消: 
if /i not "%CONFIRM%"=="YES" (
  echo 已取消，未做任何改动。
  exit /b 0
)

docker compose down
if errorlevel 1 (
  echo [失败] docker compose down 失败。
  exit /b 1
)
docker compose up -d --build
if errorlevel 1 (
  echo [失败] 重建失败，执行 scripts\logs.bat 查看日志。
  exit /b 1
)
echo 重建完成，数据已保留。
endlocal