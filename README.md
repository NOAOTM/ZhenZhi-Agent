# 科研助手（科研 Agent）

本地大模型驱动的科研工作台：Next.js 前端 + FastAPI 后端 + 宿主机 Ollama（deepseek-r1:7b / qwen3:4b），全部容器化，一条命令启动。

## 前置条件

1. **Docker Desktop** 已安装并运行（WSL2 引擎）。
2. **Ollama** 已在宿主机运行（默认 `127.0.0.1:11434`），且已拉取两个模型：
   ```bat
   ollama pull deepseek-r1:7b
   ollama pull qwen3:4b
   ```
   模型跑在宿主机 GPU 上（RTX 4050 6GB 已验证），容器通过 `host.docker.internal` 调用，无需在 Docker 内再装模型。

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

## 功能

- **Agent**：研究对话，流式输出，deepseek-r1 思维链可折叠展示
- **科研绘图**：Nature Figure 绘图顾问（图型选择 / 多面板 / 期刊规范）
- **语言润色**：Nature Polishing 学术润色与中译英
- **论文翻译**：逐段对照翻译与术语校对
- **研究偏好**：研究模式 / 输出语言 / 引用格式 / 过程展示，保存后影响后续任务
- **更多技能**：文献导读等 8 个入口为占位页（建设中）
- **双模型调度**：qwen3:4b 常驻显存做抽取/分类/格式化；deepseek-r1:7b 按需加载做对话/推理，用完 5 分钟退位；全局串行锁 + 主动卸载防止 6GB 显存双载 OOM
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

- PDF 上传解析未实现：附件按钮支持 txt/md/csv 等文本文件，PDF 请先粘贴文本。
- 「模型 · Sol/Astra」为展示别名，实际模型由后端调度器按任务与推理档位自动选择。
- 「允许联网检索」开关目前只影响提示词声明（本地模型无联网能力），不会真的联网。
- 额度「300万」与在线客服为界面展示元素，无计费/客服后端。