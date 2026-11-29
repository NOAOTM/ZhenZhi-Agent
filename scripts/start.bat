@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

if not exist .env (
  echo [提示] 未找到 .env，正在从 .env.example 创建...
  copy /y .env.example .env >nul
  if errorlevel 1 (
    echo [失败] 无法创建 .env，请检查目录权限。
    exit /b 1
  )
)

for /f "tokens=1,2 delims==" %%a in ('findstr /b /c:"FRONTEND_PORT=" /c:"BACKEND_PORT=" .env') do set "%%a=%%b"

echo [1/2] 启动容器（镜像已存在时秒启；首次会自动构建，需数分钟）...
docker compose up -d
if errorlevel 1 (
  echo [失败] docker compose 启动失败。请确认 Docker Desktop 已运行，然后执行 scripts\doctor.bat 排查。
  exit /b 1
)

echo [2/2] 等待后端就绪...
set /a TRIES=0
:waitloop
curl -s -o nul http://127.0.0.1:%BACKEND_PORT%/ready
if not errorlevel 1 goto ready
set /a TRIES+=1
if %TRIES% GEQ 60 (
  echo [失败] 后端 120 秒内未就绪，执行 scripts\logs.bat 查看日志。
  exit /b 1
)
timeout /t 2 /nobreak >nul
goto waitloop

:ready
echo.
echo ============================================
echo   科研助手已启动，正在打开浏览器
echo   前端:  http://localhost:%FRONTEND_PORT%
echo   后端:  http://localhost:%BACKEND_PORT%/health
echo   局域网: http://本机IPv4:%FRONTEND_PORT% （ipconfig 查看；同一网络内他人可直接访问）
echo   公网分享: scripts\share.bat （任意互联网访问，无需账号）
echo   日志:  scripts\logs.bat    停止: scripts\stop.bat
echo ============================================
start "" "http://localhost:%FRONTEND_PORT%"
endlocal