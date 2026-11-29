@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

if not exist .env (
  echo [提示] 未找到 .env，请先运行 scripts\start.bat
  exit /b 1
)
for /f "tokens=1,2 delims==" %%a in ('findstr /b /c:"FRONTEND_PORT=" .env') do set "%%a=%%b"
if "%FRONTEND_PORT%"=="" set FRONTEND_PORT=3100

curl -s -o nul http://127.0.0.1:%FRONTEND_PORT%/
if errorlevel 1 (
  echo [失败] 前端未运行，请先执行 scripts\start.bat
  exit /b 1
)

if not exist tools\cloudflared.exe (
  echo [1/2] 首次使用：下载 cloudflared（约55MB，经 gh-proxy 镜像，可能需要几分钟）...
  if not exist tools mkdir tools
  curl -L -C - --retry 3 -o tools\cloudflared.exe "https://gh-proxy.com/https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
  if errorlevel 1 (
    echo [失败] 下载失败。请手动下载 cloudflared-windows-amd64.exe 并放到 tools\cloudflared.exe
    exit /b 1
  )
)

echo [2/2] 建立公网隧道（无需账号）。日志中出现 https://xxxx.trycloudflare.com 即为分享网址。
echo       把该网址发给别人即可在任何电脑浏览器使用；关闭本窗口即停止分享，网址每次启动会变化。
echo.
tools\cloudflared.exe tunnel --no-autoupdate --url http://127.0.0.1:%FRONTEND_PORT%
echo.
echo 隧道已退出。
pause
endlocal
