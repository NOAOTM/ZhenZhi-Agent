# OpenUI 界面生成部署

后端代理 `/api/openui/proxy` 已挂载（2026-12-20 修复漏挂路由），
但 OpenUI 本体是独立 sidecar，需要单独启动，默认不在主 compose 里常开
（省实例磁盘与内存；镜像 ghcr.io/wandb/openui，来源 wandb/openui 官方 README）。

启用（在项目根目录，.env 里 OPENUI_URL=http://openui:7878）：

    docker compose --profile openui up -d openui

OpenUI 需要模型：给它配 Ollama（OLLAMA_HOST）或云端 API Key，
在 .env 里填 OPENAI_API_KEY / ANTHROPIC_API_KEY 之一，或指向已有 Ollama。
只绑 compose 内网，不对外暴露 7878；对外一律经后端登录代理访问。

停用：docker compose --profile openui stop openui
