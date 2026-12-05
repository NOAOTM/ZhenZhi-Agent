# 科研助手（科研 Agent）

本地大模型驱动的科研工作台：Next.js 前端 + FastAPI 后端 + 宿主机 Ollama（deepseek-r1:7b / qwen3:4b），全部容器化，一条命令启动。

## 前置条件

1. **Docker**：Windows 用 Docker Desktop（WSL2 引擎）；Linux 服务器用 Docker Engine + Compose 插件。
2. **Ollama** 在宿主机运行（默认 `127.0.0.1:11434`），且已拉取两个模型：
   ```bash
   ollama pull deepseek-r1:7b
   ollama pull qwen3:4b
   ```
   模型跑在宿主机 GPU 上（RTX 4050 6GB 已验证），容器通过 `host.docker.internal` 调用，无需在 Docker 内再装模型。
   - Windows：Docker Desktop 自带 `host.docker.internal`。
   - Linux：`docker-compose.yml` 已为 backend 配置 `extra_hosts: host.docker.internal:host-gateway`；同时 Ollama 必须监听所有网卡，否则容器连不上：
     ```bash
     sudo systemctl edit ollama     # 写入 Environment="OLLAMA_HOST=0.0.0.0"
     sudo systemctl restart ollama
     ```

## 平时如何启动 / 停止

| 操作 | 命令（双击或命令行运行） |
|---|---|
| 启动 | `scripts\start.bat` |
| 停止 | `scripts\stop.bat` |
| 看日志 | `scripts\logs.bat` |
| 自检 | `scripts\doctor.bat` |
| 重建容器（保留数据） | `scripts\reset.bat`（需输入 YES 确认） |

启动后访问：

- 前端：**http://localhost:3100**
- 后端健康：**http://localhost:8100/health**

> 端口在 `.env` 中配置（`FRONTEND_PORT` / `BACKEND_PORT`），默认 3100/8100，避开本机其他项目的 3000/8000。
> 日常停止请用 `stop.bat`（即 `docker compose down`，**不带 -v**），对话数据保留在 `keyan-backend-data` 卷中。

## 部署在 Linux 服务器上（别人怎么访问）

```bash
cd /srv/keyan                    # 仓库所在目录
cp .env.example .env && vim .env # 必改 ADMIN_PASSWORD；FRONTEND_BIND 保持 0.0.0.0
docker compose up -d --build     # 首次或代码更新后必须带 --build
docker compose ps                # 两个服务应为 Up (healthy)
curl -i http://127.0.0.1:3100/   # 服务器本机自检，期望 200
```

浏览器打开 **`http://<服务器公网IP>:3100`**（同一入口即可注册/登录，前端已把 `/api/*` 同源代理到后端，`NEXT_PUBLIC_API_BASE` 留空即可）。

- 放行端口：`sudo ufw allow 3100/tcp` 或云安全组入方向 TCP 3100。
- **8100 故意只绑 127.0.0.1**，不要把后端端口暴露到公网（无跨域需求，走同源代理）。
- 更新代码：`git pull && docker compose up -d --build`。改 `.env` 里的端口/密钥只需 `docker compose up -d`；但改 `NEXT_PUBLIC_API_BASE` / `BACKEND_INTERNAL_URL` 必须 `--build`（构建期烧进 Next 的 rewrites）。
- 数据都在 `keyan-backend-data` 卷里，`docker compose down`（不带 `-v`）不会丢。
- 公网裸 HTTP 下会话 Cookie 不是 `Secure`，只适合演示；正式使用建议套一层带 TLS 的反代（nginx/Caddy），并把 `client_max_body_size` 调到与上传上限一致。

## 功能

- **Agent**：研究对话，流式输出，deepseek-r1 思维链可折叠展示
- **科研绘图**：Nature Figure 绘图顾问（图型选择 / 多面板 / 期刊规范）
- **语言润色**：Nature Polishing 学术润色与中译英
- **论文翻译**：逐段对照翻译与术语校对
- **研究偏好**：研究模式 / 输出语言 / 引用格式 / 过程展示，保存后影响后续任务
- **更多技能**：文献导读等 8 个入口为占位页（建设中）
- **双模型调度**：qwen3:4b 常驻显存做抽取/分类/格式化；deepseek-r1:7b 按需加载做对话/推理，用完 5 分钟退位；全局串行锁 + 主动卸载防止 6GB 显存双载 OOM
- **按需自动配图**：回答涉及流程/架构/机制/对比/多步推导时，后端强制插入 Mermaid（次选 ASCII，不用 TikZ）；纯代码、纯数值、一句话问答不配图
- **附件按需检索，不回显全文**：上传只登记元信息，接口与对话消息里都不含原文；后端按页/≤2000 token 分块建索引，提问时按词频-逆文档频率抽取相关片段喂给模型。前端只显示 `✅ 文件 X 已接收，共 N 页，可正常解析` 这类状态行与「解析信息」卡片
- **多文件并发上传**：一次可选/可拖入多个文件（最多 5 个，2 个并发），输入框上方逐行显示 `已上传 N%` + 进度条 + `取消`，失败给分类原因与 `重试`；成功后折叠成文件芯片，工具栏 `文件 N` 可一键收起列表——文档正文始终不进输入框、不进 DOM
- **思考过程浮窗**：右下角常驻小窗显示后台推理状态（第几步 / 预计剩余），展开后是步骤节点图 + 实时思考流 + tokens·字符·用时·剩余 HUD 与 Console 行，支持放大、缩小、拖动、关闭；切换板块不丢任务，关闭后同一任务不再自动弹出
- **任务进度折叠面板**：默认一行摘要（第 X/Y 步 · 当前步骤 · 预计剩余），展开看每步 ✅/⏳/⏸/❌/⏭ 与耗时，完成后自动折叠为「✅ 任务完成（耗时 N 秒）· 点击下载产物」；SSE `step`/`progress` 事件驱动，切换模块不断线，`/api/jobs/{id}/status` 兜底重连
- **降级链**：ollama → openai_compat（配了 key 才启用）→ mock，每次降级记 warn，`/health` 返回 503，前端显示黄色提示条，绝不伪装正常

## 冒烟验证命令

```bat
curl http://localhost:8100/ready
curl http://localhost:8100/health
curl http://localhost:11434/api/tags
scripts\doctor.bat
```

## 目录

```
backend/    FastAPI（适配层 llm/、路由 routes/、SQLite）
frontend/   Next.js 14（App Router，standalone 产物）
docs/ui/    参考截图 + tokens.md（样式唯一真相源）
docs/api.yaml  接口契约
scripts/    start/stop/logs/reset/doctor
.env        唯一配置真相源（不入 Git）
```

## 已知局限

- 单文件上限 5 GB，但经前端同源代理转发；若要真传数 GB 大文件，建议在反代放开 `client_max_body_size` 或直连后端 8100（仅本机/内网）。
- PDF 只解析前 30 页（超出会在状态行里如实提示），扫描件解析失败会明说而不是假装成功。
- 折叠面板只是交互层，**不是隐私边界**：隐私靠后端从不返回正文保证（`/api/files*` 只有元信息，入库的用户消息只有一行 `📎 已按问题检索附件片段`）。
- 「模型 · Sol/Astra」为展示别名，实际模型由后端调度器按任务与推理档位自动选择。
- 「允许联网检索」开关目前只影响提示词声明（本地模型无联网能力），不会真的联网。
- 额度「300万」与在线客服为界面展示元素，无计费/客服后端。