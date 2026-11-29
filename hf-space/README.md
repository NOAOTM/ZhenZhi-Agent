---
title: Keyan Ollama
emoji: 🔬
colorFrom: green
colorTo: blue
sdk: docker
app_port: 7860
---

# 科研助手 · 云端 Ollama（HF Space 部署包）

在 Hugging Face Spaces 上后台运行 Ollama（deepseek-r1:7b + qwen3:4b），
前置 Bearer token 鉴权代理，供本地科研助手后端远程调用。

> ⚠️ 免费 CPU Space：7B 模型约 1–3 tok/s，明显慢于本地 GPU；闲置 48h 休眠，
> 冷启动需重新拉取约 7GB 模型（数分钟）。追求速度请升级 GPU 硬件或改用本地 Ollama。

## 部署步骤

1. 在 https://huggingface.co/new-space 创建 Space：
   - SDK 选 **Docker** → Blank，硬件选 **CPU basic（免费）**，可见性 Public。
2. 在 Space 的 **Settings → Variables and secrets** 添加 Secret：
   - `OLLAMA_PROXY_TOKEN` = 一个长随机字符串（例如 `openssl rand -hex 32` 生成）。
3. 把本目录的 `Dockerfile`、`proxy.py`、`entrypoint.sh`、`README.md` 推送到 Space 仓库：
   ```bash
   git clone https://huggingface.co/spaces/<你的用户名>/<space名>
   cp hf-space/* <space目录>/
   cd <space目录> && git add . && git commit -m "deploy ollama proxy" && git push
   ```
   （push 需要 HF write token 作为密码）
4. 等待 Space 构建并变为 Running（首次拉模型较久，看 Logs）。
5. 修改本地项目 `.env`：
   ```ini
   OLLAMA_BASE_URL=https://<你的用户名>-<space名>.hf.space
   OLLAMA_API_KEY=<第2步设置的token>
   ```
6. 重启后端：`scripts\reset.bat` 或 `docker compose up -d --build backend`。
7. 验证：`curl -H "Authorization: Bearer <token>" https://<...>.hf.space/api/tags`

## 安全说明

- 代理之外的 Ollama 只绑定容器内 127.0.0.1，公网无法直连。
- 除 `GET /`（HF 健康检查）外，所有请求必须携带 `Authorization: Bearer <token>`。
- token 只存在 HF Secret 与本地 `.env`（.env 不入 Git）。

## 切回本地

把 `.env` 改回：
```ini
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_API_KEY=
```
重启后端即可。