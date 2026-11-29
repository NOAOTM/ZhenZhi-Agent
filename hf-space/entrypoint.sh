#!/bin/bash
set -e

export OLLAMA_HOST=127.0.0.1:11434
ollama serve &
OLLAMA_PID=$!

python3 /app/proxy.py &
PROXY_PID=$!

echo "[entrypoint] waiting for ollama..."
for i in $(seq 1 60); do
  if python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:11434/api/tags',timeout=2)" > /dev/null 2>&1; then
    break
  fi
  sleep 2
done

echo "[entrypoint] pulling models (CPU space, first start takes several minutes)..."
ollama pull "${OLLAMA_MODEL:-deepseek-r1:7b}"
ollama pull "${OLLAMA_MODEL_FAST:-qwen3:4b}"
echo "[entrypoint] models ready"

wait -n "$OLLAMA_PID" "$PROXY_PID"