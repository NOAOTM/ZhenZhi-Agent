@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0.."

if not exist .env (
  echo [失败] 缺少 .env，请先运行 scripts\start.bat 或复制 .env.example 为 .env。
  exit /b 1
)
for /f "tokens=1,2 delims==" %%a in ('findstr /b /c:"FRONTEND_PORT=" /c:"BACKEND_PORT=" /c:"OLLAMA_MODEL=" /c:"OLLAMA_MODEL_FAST=" /c:"OLLAMA_NUM_CTX=" /c:"OLLAMA_NUM_PARALLEL=" /c:"OLLAMA_MAX_LOADED_MODELS=" .env') do set "%%a=%%b"

set /a PASS=0
set /a FAIL=0

echo ==== 科研助手自检 doctor ====

echo [1/4] Docker 引擎...
docker info >nul 2>&1
if errorlevel 1 (
  echo   [X] Docker 未运行，请启动 Docker Desktop。
  set /a FAIL+=1
) else (
  echo   [OK] Docker 正常
  set /a PASS+=1
)

echo [2/4] 宿主机 Ollama 与模型...
curl -s --max-time 5 http://127.0.0.1:11434/api/tags > "%TEMP%\keyan_tags.json" 2>nul
if errorlevel 1 (
  echo   [X] Ollama 不可达（127.0.0.1:11434），请启动 Ollama。
  set /a FAIL+=1
) else (
  findstr /c:"%OLLAMA_MODEL%" "%TEMP%\keyan_tags.json" >nul
  if errorlevel 1 (
    echo   [X] 缺少大模型 %OLLAMA_MODEL%，执行: ollama pull %OLLAMA_MODEL%
    set /a FAIL+=1
  ) else (
    findstr /c:"%OLLAMA_MODEL_FAST%" "%TEMP%\keyan_tags.json" >nul
    if errorlevel 1 (
      echo   [X] 缺少快模型 %OLLAMA_MODEL_FAST%，执行: ollama pull %OLLAMA_MODEL_FAST%
      set /a FAIL+=1
    ) else (
      echo   [OK] Ollama 正常，双模型齐全
      set /a PASS+=1
    )
  )
)

echo [3/4] 后端 /health 与显存红线...
curl -s --max-time 10 http://127.0.0.1:%BACKEND_PORT%/health > "%TEMP%\keyan_health.json" 2>nul
if errorlevel 1 (
  echo   [X] 后端不可达，请先运行 scripts\start.bat。
  set /a FAIL+=1
) else (
  findstr /c:"\"status\":\"ok\"" "%TEMP%\keyan_health.json" >nul
  if errorlevel 1 (
    echo   [X] 后端处于降级状态，详情: type "%TEMP%\keyan_health.json"
    set /a FAIL+=1
  ) else (
    if %OLLAMA_NUM_CTX% GTR 4096 (
      echo   [X] OLLAMA_NUM_CTX=%OLLAMA_NUM_CTX% 超过 6GB 显存红线 4096
      set /a FAIL+=1
    ) else if %OLLAMA_NUM_PARALLEL% GTR 1 (
      echo   [X] OLLAMA_NUM_PARALLEL 必须为 1
      set /a FAIL+=1
    ) else if %OLLAMA_MAX_LOADED_MODELS% GTR 1 (
      echo   [X] OLLAMA_MAX_LOADED_MODELS 必须为 1
      set /a FAIL+=1
    ) else (
      echo   [OK] 后端健康，显存参数符合红线
      set /a PASS+=1
    )
  )
)

echo [4/4] 前端页面...
curl -s -o nul --max-time 10 http://127.0.0.1:%FRONTEND_PORT%
if errorlevel 1 (
  echo   [X] 前端不可达（端口 %FRONTEND_PORT%）。
  set /a FAIL+=1
) else (
  echo   [OK] 前端正常
  set /a PASS+=1
)

echo ==== 结果: !PASS! 项通过, !FAIL! 项失败 ====
if !FAIL! GTR 0 exit /b 1
endlocal