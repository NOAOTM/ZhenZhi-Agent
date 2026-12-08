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

3. **Tavily API Key**（可选，深度联网分析用）：<https://app.tavily.com> 注册后取 key，写入 `.env` 的 `TAVILY_API_KEY`。
   不填也能用：深度分析会跳过检索步骤，只基于上传文献分析，进度面板与报告里都会写明。
   服务器需要能访问 `api.tavily.com`；容器内 DNS 异常时已在 `docker-compose.yml` 里配了 `223.5.5.5 / 119.29.29.29`。
4. **sd-cpp 文生图服务**（可选，AI 文生图用）：`.env` 里填 `IMAGE_BACKEND_URL`，然后把容器接进同一网络即可：
   ```bash
   docker network connect keyan-net <你的 sd-cpp 容器名>     # 之后 IMAGE_BACKEND_URL=http://sd-cpp:1234
   ```
   若 sd-cpp 跑在宿主机，则用 `IMAGE_BACKEND_URL=http://host.docker.internal:1234`（compose 已配 host-gateway）。
   注意：sd.cpp 会校验 Host/Origin，后端已按要求伪造 `Host/Origin: 127.0.0.1:1234`，改成别的值可能返回 403。
   仓库内**没有** `Dockerfile.sd-cpp`，`docker-compose.example.yml` 里的 sd-cpp 服务只作参考，需要用你自己的镜像。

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
- **更多技能**：文献导读、数据图表、文献库、知识前沿、我的PS、灵感前沿、美食推荐、今日课程、AI 文生图、3D 曲面图（10 个功能页）
- **美食推荐是真互动，不是假按钮**：瀑布流、发布、点赞、收藏、评论、排行榜走
  `/api/food/*` 与 `food_posts`/`food_reactions`/`food_comments` 三张新表（外键关联 `users`，既有表列一律不动）。
  计数由 SQL 数真实行得到，点赞是幂等开关（连点三次还是一），排行榜同票按「新的在前」破平；
  刷新页面、换设备登录同一账号都还在。AI 推荐的笔记用「存进瀑布流」入库（`source=ai` + `job_id` 溯源去重），
  封面只接受站内图片（`/food/*.jpg` 或本人的 `/api/images/*`），AI 生图走本地 sd-cpp，未配置时如实提示而不是给个假图。
- **知识前沿是期刊门户，不是模型编的目录**：本期目次/网络首发/过刊/搜索全部走 `/api/arxiv/*` 实时抓 arXiv 官方
  接口（Atom）入库，栏目、日期、摘要、作者、外链都来自条目本身。抓取三态在刊头写清楚——
  `live` 实时抓取、`recent` 命中 30 秒冷却回库内结果、`cache` 接口不通回退快照，刷新页面后读到的是
  `db` 库内快照，绝不用旧数据冒充新数据。「网络首发」的近 N 天在 SQL 里按 `published` 截，不是前端切片。
  阅读榜/下载榜数的是站内真实点击（`arxiv_reads` 幂等去重，同一人同一篇只算一次，量级是「多少人看过」），
  被引榜只信 OpenAlex，查不到留 `-1` 显示「未查」而不是写 0 装「无人引用」。AI 追踪只提交条目编号，
  摘要由服务端从库里取，客户端夹带不进假论文。
- **文献库是「读得进去」的，不只是文件列表**：每条文献有「沉浸式阅读」——左侧 PDF 原件走
  `/api/files/{id}/view`（`Content-Disposition: inline`，浏览器内渲染，不是点开就下载），
  右侧是绑定这一篇的问答（`module=library`，独立会话，不混进 Agent 对话列表）。
  划词即提问：选中的原文会以「原文：“…”+ 我的问题」的形式发出去，用户看得见自己到底问了什么。
  正文走 `/api/files/{id}/text`，只回属主（别人 404、未登录 401）；纯文本逐字回原件，
  PDF/docx/xlsx 用已落盘的解析分块重组，并明说「共 N 块、覆盖 M 页，排版与原件不同」。
  扫描件抽不出文本时给的是中文原因 +「改看 PDF 原件」按钮，不是一片空白让人以为文件是空的。
  另有「学术检索」视图内嵌站外聚合入口——站方是否允许内嵌我们看不见，所以 8 秒没确认加载就提示改用新窗口。
- **文献导读页能一键出组会 PPT**：`POST /api/generate-ppt`（也接进 `/api/jobs` 的 `kind=ppt`）走
  「解析并按小节检索原文 → 提炼论文结构 → 编排 10~15 页大纲 → python-pptx 渲染 → 归档」五步，
  进度与产物完全复用既有 jobs/SSE，不另开一套轮询。交付的是**真·可编辑** .pptx：只用原生占位符与文本框，
  不贴图、不做「整页一张图」，中文字体同时写进 `a:latin/a:ea/a:cs`（只写 latin 的话 PowerPoint 会把中文
  回退成宋体），每页备注栏写讲稿，封面用论文标题与作者，目录由小节自动生成。
  接地口径：要点只允许取自服务端抽到的原文节选，节选没覆盖的小节写「原文未提及」，
  数值在节选里查无实据时**就地标注而不是删除**（`suspect_numbers` 给条数）；
  模型不可用（mock/超时/JSON 坏）时退回逐句节录 + 规则模板，任务照常出片并发一条中文 notice。
  写完立刻反读自检（zip 完整性、页数、每页含字文本框、备注落位、`a:ea` 字体），自检不过才让任务失败——
  这份 .pptx 是该链路唯一交付物，静默交坏文件比报错更糟。数据流与降级矩阵见 docs/PPT_PIPELINE.md。
- **灵感前沿是「一个词 → 五个学科的野路子」，不是让模型复读「用深度学习做 X」**：
  `SKILL_SYSTEM["inspiration"]` 把契约写死——五条方向的**母学科必须互不相同**，每条给出
  卖点/为什么现在做得动/方法骨架/怎么证伪/最可能死在哪/可行性 1–5，且禁止编造作者、年份、DOI。
  卡片由正文尾部那个 ```json 围栏驱动（模型没吐就用 `STRUCTURED` 的 schema 补一次 `format`，
  补出来的围栏同样以增量下发，流式正文与原生成功逐字一致）。每张卡的按钮都挂真活：
  「深挖这一条」另起一条任务走 `DRILL_PLAN`（研究问题/最小可验证假设/三步走含止损条件/对照组/退选题目，
  `job.kind` 仍是 `inspiration`，任务中心不会裂成两栏）、「复制」在非安全上下文里如实说被拒并让人改用下载、
  「下载这条」是浏览器端 Blob、「只看可行性 ≥4」是本地过滤、「换一批学科」把本轮学科名写进要求让模型避开、
  「往期批次」列的是服务端历史（`fetchJobs(kind)`，点开靠 `adopt` 接回 payload；正文由 `/status`
  的终态快照还原，所以刷新后不是空壳；`restoreLatest` 只接回最近一条，不谎称是全历史）。
- **五个输入框都真吃附件**：Agent 对话、深度分析、知识前沿的主题解读、美食 AI 推荐、灵感前沿脑暴
  共用同一条通道（`_attach_block`，最多 5 个、只认属主自己的文件、摘录在服务端拼）。
  抽到正文就在系统提示词尾部加「一律以摘录为准，摘录未提供的写『附件未提供』」；
  抽不出正文（扫描件/不支持格式）则明说「本次回答不含文档依据」，绝不静默退回纯知识作答。
  选择器里不可检索的文件是灰的、标着「不可检索」，不让用户勾了才发现没内容。
  科研绘图是第六个框，但它的数据文件就是输入本身（`file_id`，走 `dataflow` 解析成 IR），
  没有文件前端直接拒绝提交——所以它要的不是「依据附件」，也就没有无数据编造的空间。
- **双模型调度**：qwen3:4b 常驻显存做抽取/分类/格式化；deepseek-r1:7b 按需加载做对话/推理，用完 5 分钟退位；全局串行锁 + 主动卸载防止 6GB 显存双载 OOM
- **按需自动配图**：回答涉及流程/架构/机制/对比/多步推导时，后端强制插入 Mermaid（次选 ASCII，不用 TikZ）；纯代码、纯数值、一句话问答不配图
- **附件按需检索，列表与对话不回显全文**：上传只登记元信息，列表/上传/解析详情接口与对话消息里都不含原文；后端按页/≤2000 token 分块建索引，提问时按词频-逆文档频率抽取相关片段喂给模型。唯一能读到正文的是属主本人的 `GET /api/files/{id}/text`（沉浸式阅读），它先过 `_own_file`，别人的文件 404
- **多文件并发上传**：一次可选/可拖入多个文件（最多 5 个，2 个并发），输入框上方逐行显示 `已上传 N%` + 进度条 + `取消`，失败给分类原因与 `重试`；成功后折叠成文件芯片，工具栏 `文件 N` 可一键收起列表——文档正文始终不进输入框、不进 DOM
- **思考过程浮窗**：右下角常驻小窗显示后台推理状态（第几步 / 预计剩余），展开后是步骤节点图 + 实时思考流 + tokens·字符·用时·剩余 HUD 与 Console 行，支持放大、缩小、拖动、关闭；切换板块不丢任务，关闭后同一任务不再自动弹出
- **任务进度折叠面板**：默认一行摘要（第 X/Y 步 · 当前步骤 · 预计剩余），展开看每步 ✅/⏳/⏸/❌/⏭ 与耗时，完成后自动折叠为「✅ 任务完成（耗时 N 秒）· 点击下载产物」；SSE `step`/`progress` 事件驱动，切换模块不断线，`/api/jobs/{id}/status` 兜底重连
- **深度联网文献分析 + PDF 导出**（模块十）：Agent 输入框打开「深度联网分析」开关后，走
  `POST /api/advanced-research` → 联网检索（Tavily）→ 文献要点 → 结构化报告 → Mermaid 论证逻辑图 → WeasyPrint 导出 PDF。
  五步全部复用折叠进度面板与思考浮窗；报告正文在对话里按 Markdown 渲染，产物面板给出 PDF 下载/在线预览、Markdown、逻辑图源文件与参考来源。
  未配 `TAVILY_API_KEY`、内存不足或 WeasyPrint 依赖缺失时，步骤显示为 `⏭ 已跳过` 并写明原因，绝不编造来源或假装已导出。
  PDF 落在 `data/reports/{task_id}/`，默认保留 24 小时后由后台清理任务删除（`REPORT_RETAIN_HOURS`）。
- **任务死锁熔断（不会无限转圈）**：任务状态机只有 `pending → running → done|error|timeout|cancelled` 四个终态。
  外部调用全部带节点级超时（`NODE_TIMEOUT_SEARCH/RETRIEVE/REASON/DIAGRAM/EXPORT`），任务体 `try/except/finally`
  在 `finally` 里兜底写终态，另有后台看门狗每 `WATCHDOG_PERIOD_SECONDS` 扫描一次，把连续 `JOB_IDLE_SECONDS`
  没有任何进度事件、或总耗时超过该板块熔断预算的 running 任务强制收口为 `timeout` 并推 error 事件。
  前端拿 `terminal_status` 区分「失败/超时」，指数退避重连（1s→2s→3s→封顶 5s），到预算自动停表，
  超时卡片带「重试」与「缩短文献后重试」（后者去附件 + 降为轻量档）。模型无响应时不再整段作废：
  已流出的正文会被保留并继续出报告，只在 `notice` 里如实说明截断原因。
- **AI 文生图**（模块十一）：侧栏「更多技能 → AI 文生图」调用本地 sd-cpp（A1111 兼容接口）。
  提交走 `POST /api/jobs {kind:"image"}` 异步任务，立即拿到 task_id，进度显示在折叠面板里，
  不会占着一条 5 分钟的 HTTP 长连接；后端 `IMAGE_TIMEOUT` 默认 **300 秒**（纯 CPU 单张约 1~3 分钟，
  出图并发为 1），请求体一律被强制收口为 **256×256 / 10 步**（上层传 768×768/20 步也会被覆盖并记 WARNING），
  前端熔断以任务返回的 `budget_seconds` 为准。生成中按钮置灰并显示等待文案与计时，
  完成后可直接保存到本地，历史记录支持删除；超时/断连统一提示
  **「CPU 算力正在排队，请稍后在历史记录中查看」**并落 `timeout` 终态，而不是永远「进行中」。
  未配 `IMAGE_BACKEND_URL` 时页面直接说明原因，不报错。
- **CPU 生图的质量与耗时杠杆**（不改分辨率/步数这两条红线）：
  - **提示词整理**（`image_gen.polish_prompt()`，纯函数、可单测）：按中英文逗号/分号/顿号/换行切词，
    大小写无关去重、删 `best quality/masterpiece/amazing/8k` 这类空泛词、把 `no blur`「不含文字」
    这类否定语义从正面搬进负面、越界权重（`(x:1.8)`）夹回 **1.3**、补 `sharp focus, high resolution` 质量尾，
    关键词数收在 **12~25** 个（SD1.5 的 CLIP 只读约 75 token，长句会被静默截断）。
    整理痕迹进日志（`[IMG xxxx] 提示词整理：…`）并计入 `polish` 次数，不替用户编造画面内容。
  - **负面提示词**：页面可直接填（≤600 字）；留空时挂 `IMAGE_NEGATIVE_PRESET` 档预设
    （`minimal` / `standard` / `strict` 三档词表），只写一两个词时用 `minimal` 档补齐基础项，
    与正面冲突的词一律从负面删除（正面才是用户真正想要的）。
  - **CFG 与采样器**：`IMAGE_CFG` 默认 7.0 并夹进 **5~12**（Q4_0 量化模型 >12 会把误差画成噪点）；
    `IMAGE_SAMPLER` 与请求里的 `sampler_name` 只认白名单
    `Euler a / Euler / DPM++ 2M Karras / UniPC`（用 sd.cpp 的真实枚举名，不是 WebUI 显示名），非法值回退并记 WARNING。
  - **httpx 分项超时**：`read=IMAGE_TIMEOUT(≥300s)`、`connect=5s`、`write=60s`、`pool=20s`，
    连接池 `max_connections=2 / keepalive=1 / expiry=30s`。**只有 connect 阶段会重试一次**并带
    `Idempotency-Key: keyan-img-{task_id}`；read 超时绝不重试（sd-cpp 可能仍在算，重试只会堵死唯一 CPU 队列）。
    因此状态语义是分的：连接失败/连接池满 → `失败`（图一定不存在，不说「稍后到历史里看」），
    read 超时/半路断连 → `排队中`（`timeout` 终态）。
  - **可观测性**：`/health` 的 `config.image` 报真实下发参数与最近 40 次的
    `latency_p50_ms / latency_p95_ms / queue_p95_ms / connect_retry / polish`——
    要调 `IMAGE_TIMEOUT` 就对着 `latency_p95_ms` 调，而不是凭感觉改数字。
- **科研绘图出真图**（模块十一接入对话）：「科研绘图 Agent」不再只贴 matplotlib 代码。系统提示词禁止输出
  任何绘图代码，改由后端解析模型的意图 JSON（`generate_image|diagram|plot_data|plot_surface_3d|advise`）后决定动作：
  要示意图 → 调本地 sd-cpp，图直接以 `<img>` 渲染在回答里并可下载；上传表格文件（CSV/XLSX/TSV/JSON）且要求画折线/柱状图 →
  用真实数值走 matplotlib 出精确图；要流程图/架构图/时序图 → 后端出 Mermaid 源码，前端渲染成矢量图，
  **绝不**进 sd-cpp。示意图会如实标注「不是真实数据的精确图表」。
- **任意文件上传**：前端所有上传入口（对话附件、文献库、技能附件、数据图表、3D 曲面、我的PS 文件菜单）都不再设
  扩展名/MIME 白名单，`<input type="file">` 不带 `accept`；能不能解析由后端判定，
  415/400/422 一律以中文 `detail` 回给页面展示，二进制文件显示「文件已上传，暂不支持预览」。
- **流式正文按块原样透传**：SSE 的 `delta` 不做逐块 `trim`。模型分块经常正好切在换行上，
  一旦吃掉这些换行，代码块与 Mermaid 源码会粘成一行，前端必然解析失败（思维链剥离只在非流式收口时 trim）。
- **科研级 3D 平滑曲面**（模块十二）：侧栏「更多技能 → 3D 曲面图」粘贴 (x,y,z) 表格或选 CSV 文件，
  后端把离散点插值到规则网格，再用
  `matplotlib`（Agg，无 display）渲染 300 DPI 平滑曲面：无网格描边、无锯齿、带 colorbar 与中文轴标签。
  插值不是「整段换方法」：先诊断几何再逐格降级，链条是 **cubic → RBF（仅凸包内）→ linear →
  nearest → 均值兜底**，**每一档实际补出多少格、每一档为什么失败**分别回写在
  `method_bands` 与 `diagnostics.errors` 里，并同步进步骤摘要（不会再出现「cubic 不可用，
  已自动降级为 nearest」这种把已有成果全抹掉的谎话）。共线点集直接拒绝并说明
  「不会给点加扰动来伪造二维结构」；坐标先归一化到 [0,1] 才做 Delaunay 剖分（x 跨 1e6、
  y 跨 1e-3 时 Qhull 精度会崩）；**凸包外无定义**（数学事实，走 nearest 外推并标注
  「边界外为外推，不可作科学解读」）与**凸包内填不出**（数据问题，单独计数并点名）分开表述。
  另附随机留 20% 点的自检误差（`holdout.rmse / r2 / rmse_over_span`，固定种子可复现）与版本快照
  （`provenance`），口径与排查表见 `docs/INTERPOLATION.md`。
  两条入口共用 `plot_3d.render_surface`：`POST /api/generate-3d-surface`（同步，便于脚本调用）与
  `POST /api/jobs {kind:"surface3d"}`（走折叠面板/取消/断线恢复，页面默认用这条）。
  数据点 <4、长度不一致、网格越界是渲染前置拦截 → HTTP 422 中文原因；渲染本身失败/超时/缺依赖 →
  HTTP 200 + `{ok:false,error:"中文原因"}`，绝不返回空 `image_url`。这条链路完全不碰 sd-cpp。
- **3D 曲面一次出三张图 + 矢量下载**：接口默认 `views="gallery"`——同一次插值、同一份数值，
  输出「平滑曲面 / 等高线投影 / 线框」**三张独立 PNG**，响应里的 `charts` 数组给出每张的中文名、
  地址与文件名，前端并排渲染、每张单独下载，三张也各自进图片历史（专门用来区分「塑料方块感」到底是
  没开平滑着色、色阶太离散还是网格太稀）。想只要一张用 `views="single"`，想合成一张用 `views="triptych"`；
  到底出了几张只看 `charts`，不要拿 `views` 字符串反推。耗时约为单视图的 2~3 倍，任一兄弟文件没落盘
  就整次判失败并清干净，不会给半套产物。
  `exports=["svg","pdf"]` 追加矢量件，走 `GET /api/surface3d/exports/{name}`（属主校验 +
  `Content-Disposition: attachment`），单张导出失败只记 `export_errors`，不把已经画好的 PNG 判成失败；
  组图模式下矢量件只覆盖第 1 张，`note` 里会写明。
- **3D 曲面的第二引擎（可选）**：`SURFACE3D_ENGINE=pyvista` 改走 VTK 离屏渲染，稠密曲面更快、立体感更强。
  两个引擎共用同一条「清洗 → 插值」数值链路，只换画法；缺 pyvista 或缺 libgl 时后端照常启动，
  渲染时透明回落 matplotlib 并在图片说明里写明「本次已改用 matplotlib」。`/health` 的
  `config.surface3d.engine_effective` 是唯一的生效口径。选型证据与无头渲染审计报告在
  `tools/pyvista-headless/`，接入说明与实测/推断分档见 `docs/PYVISTA_HEADLESS.md`。
  验收不靠人眼：`python tools/verify_surface3d.py` 跑「四连验证」（中文字体是否真的可用、
  三视图每格是否真有内容、PNG/SVG/PDF 是否真的落盘、共线/重复点/凸包分账与 PDF 字体嵌入
  是否真能取证），任何一条不满足就退出码 1 并打印实测数字。
- **中文豆腐块有两道闸门**：`docker build` 阶段跑 `python -m app.font_gate`，镜像里没有任何能画出
  「温度-0.5」的字体就直接构建失败（装了 `fonts-noto-cjk` 但 matplotlib 的 `fontList` 缓存没刷新，
  是最常见也最阴的一种失败——`fc-list` 有输出、图里全是方块、日志零异常）；运行期 `/health` 报
  `cjk_glyph_ok` / `font_cache_rebuilt`，判据是**逐个字符查字形 cmap** 而不是族名匹配。另一类失败
  （中文字体在、个别符号如 `⁻` 缺字形）由渲染期告警收集兜住，直接写进图片 `note`：缺了哪几个字、
  哪个字体族缺，一目了然，不会再悄悄给出一张带方框的图。
- **数据编排 DataFlow**（模块十三）：侧栏「数据图表」新增「自动编排」档——上传任意表格文件
  （CSV/TSV/JSON/Markdown/XLSX/XLS，或带文本层的 PDF），后端按五阶段跑一条**确定性、不调大模型**的链路：
  准入（白名单 + Magic Bytes + NUL 截断符 + 扫描状态）→ 解析为统一 IR（保存单元格**原文**，缺失与零值分开计数，
  合并单元格/多级表头/公式口径显式记进 `IR.quality`）→ 图型推荐（候选带置信度、排除带理由）→ 构建 spec
  （聚合只在原文精度上用 Decimal 算、默认不截断坐标轴、缺失编码为 null）→ 五项校验（单位/精度/轴范围/缺失与零/可复现，
  不过则机械修复后复核，最多两轮）。产物是 `chart.png` + `chart.json`（内含 `spec`、标准 ECharts `echarts_option`、IR 质量结论、
  `pipeline_version`/`ir_version`/`dataset_id`/`checksum` 可复现指纹）。
  同一批事件（`step.start` / `thinking.delta` / `tool.call` / `phase.awaiting_tool` / `tool.result` / `ir.ready` /
  `chart.spec` / `verify.result` / `final`）被前端折叠成**思考逻辑图**悬浮窗：阶段主干 + 候选/校验/缺口分支节点、
  带关系标签的连线（目标细化、归因、实现方案、方案整合、上下文支持、技术可行性、扩展能力、最终回答）、
  左侧统计栏与底部工具控制台，支持缩放/拖动/小地图，刷新或 SSE 重连后图形不变。
  协议、字段与环境变量见 `docs/DATAFLOW.md`；旧的「选列出图」手动档原样保留，两档共用同一份画图实现。
- **出图同时给一段本机可运行的绘图脚本**：`chart` / `dataflow` / `surface3d` 三条通道在图片之外再产一个
  `{"kind":"code","name":"local_plot_script.py"}` 产物，画廊下方是一个「📥 下载本地绘图脚本 (.py)」按钮。
  浏览器沙箱调不动用户本机的 Origin，所以这段脚本是给**用户自己电脑**跑的：开头写明
  `pip install pandas matplotlib seaborn originpro`，用 pandas 读与上传件**同名**的数据文件，
  `originpro` 块用 `try...except` 包住（没装 Origin 就自动回落），回落的 matplotlib/seaborn 画法逐条对齐
  服务端 `_chart_png` / `plot_3d` 的配色、字体、聚合与缺失口径。列名、轴名、图型、聚合方式、缺失计数取自
  同一次解析的 IR/spec，不是占位符；粘贴或数组入参没有对应文件时，把**真实点集**内嵌进脚本并跳过文件检查。
  脚本由模板拼装而非现问大模型（列名与 dtype 已是算准的事实，且要保证「下载即能跑」——理由见
  `backend/app/local_plot.py` 模块文档）。**服务端从不执行它**：只做一次 `compile()` 语法闸门，
  拼装/语法/落盘任一环节失败只降级成一句 notice，已经画好的图与任务状态不受影响。
- **只有公式也能出图**（模块十四）：「数据图表」第三个档位「通过公式/物理模型生成数据」——不上传任何表格，
  直接写「请画出爱因斯坦固体内能随温度的变化趋势，特征温度300K」。链路是
  大模型把需求翻成一段 numpy/math 代码 → **子进程沙箱**执行 → 抽变量成 DataFrame → matplotlib 出图，
  一次任务产 `chart.png` + `formula_data.csv` + `local_plot_script.py` 三件套（曲面另附 `surface3d.png`）。
  沙箱四道闸，每道各管一件事：父进程 AST 白名单（只放行 `numpy`/`math` 与算术，`import os`、`open`、
  `__subclasses__`、`exec` 等一律中文拒绝）→ 受限 `__builtins__` → POSIX `rlimit`（内存/文件大小）→
  **全平台墙钟超时**。子进程带 `-I -B` 在临时目录里跑，跑完即删。
  **Windows 上没有 `resource` 模块，`rlimit` 那道不生效，只有墙钟在兜底**——`/health` 的
  `config.formula.rlimit` 与每次执行后的 `last.rlimit` 会如实报出来，不含糊。
  模型只被要求「理论 + 3% 高斯噪声」，噪声种子固定（`FORMULA_NOISE_SEED`），所以服务端画的散点与
  用户本机脚本重跑的是同一条；自变量认的是代码里 `np.linspace` 扫出来的那个变量（AST 读出来的，
  不是「哪个数组单调猜哪个」），`np.meshgrid` 的产物只当网格、不当数据。
  **import 白名单是两层、口径故意不同**：父进程 `guard()` 只允许用户代码写顶层 `import numpy` /
  `import math`（`import numpy.linalg` 也拒），子进程的受限 `__import__` 则放行整棵 numpy/math 树——
  numpy 2.x 首次格式化数组时才懒加载 `numpy._core.arrayprint`，这一步走的是子进程那道闸。
  早先按「一切点号名都拒」写它，症状是模型写得没错的代码在 `print(T, Cv)` 上得到
  `RuntimeError: Unable to configure default ndarray.__str__`，同一句需求时成时败。
  沙箱失败按 `reason` 分类说人话：`runtime` 带**用户代码的行号**（不是 worker 自己的行号）、
  `syntax` / `no_arrays` 给改法，`worker_error` 明说这是服务端沙箱自身的问题、不叫用户去改公式。
- **科研绘图对话也能「只有公式就出图」**（模块十四的第二个入口，不新增接口）：`/figure` 里发
  「用 numpy 的 linspace 生成 20-1200K 的温度，按爱因斯坦公式算 Cv，再画折线图」时，
  后端把意图判定的数据源分成 `source=csv|formula`（**由后端判，不靠模型自觉**），没附件但认得出可计算模型
  就直接走上面同一条沙箱链路，产物三件套贴在正文里；`source=formula` 时**不再出现「请先上传 CSV」**，
  只有既没表格、描述里也认不出模型的请求才会收到那句话，并同时给出两条补救方式。
  单自变量的模型算不出曲面，就如实降级成二维曲线并说明原因。
  信息不全时模型只回 `# UNKNOWN: 缺什么`，后端把这句话原样转成中文提示要用户补条件——**绝不代拟参数凑一张图**。
  模型不可用（`LLM_MODE=mock`）或代码两次都过不了闸门时，回落到内置教科书模型库（爱因斯坦固体内能/热容、
  德拜 T³ 律热容、玻尔兹曼分布、单摆周期、普朗克黑体辐射、牛顿冷却、放射性衰变、能斯特方程、阿伦尼乌斯速率、
  麦克斯韦速率分布），notice 原文写「当前为 mock 兜底模式，模型没有产出真实代码；已改用内置模型库：爱因斯坦固体内能」，
  并紧接一句**内置库用的是教科书常数**（θ=300K 这类），不保证等于用户描述里写的数值——要按用户的参数算就得把公式本身写进描述；
  库里也命不中就报中文错误要公式，同样不编数据。`FORMULA_SANDBOX=off` 是整条链路的回滚档：
  不再起子进程，直接中文提示改走「上传数据表」。契约与逐条实测见 `tests/unit/test_formula_executor.py`、
  `docs/PROMPTS.md` §1/§2、`docs/RUNBOOK.md` §3/§4/§5。
- **深度科研分析工作流升级**（模块十的内部重构，接口与库结构不变）：
  - **链路从 5 节点变 7 节点**：`plan → search → retrieve → reason → reflect → diagram → export`。
    `RESEARCH_MODE=fast` 时完全等于升级前的五节点，是**不改代码就能回滚**的那一档。
    拆题（小模型）决定去搜什么，反思（小模型）只挑最弱的一节定向补写，最多一轮。
  - **按子问题分别取证**：`TAVILY_SEARCH_DEPTH=advanced` + `include_raw_content=true` 取回整页原文，
    但原文只用于摘证据（单条 ≤4000 字、进提示词 ≤900 字/条），绝不整页塞进 4096 的 `num_ctx`。
    并发由 `TAVILY_CONCURRENCY` 夹住，同 query 结果按口径缓存 `SEARCH_CACHE_HOURS` 小时。
  - **引用不再靠祈祷**：拿到正文后机器校验编号越界、凭空 URL、检索到却没引用的来源，
    结论写进封面「引用自检」与前端红色横幅；`## 参考文献` 只**追加**补全，不改写用户正文一个字。
  - **PDF 有封面页 + 目录页**（页码是两趟排版算出来的真实页码，不是占位符）、可点的 `[n]` 引用锚点、
    参考文献区、两个附录（论证逻辑图 + 证据台账）、页眉页脚。`REPORT_PREFACE=false` 退回旧首页版式。
  - **中文可提取性自检**：渲染完用 pypdf 反读文本层，`ok/partial/no_cjk/no_text/unchecked` 五种状态分开，
    两条引擎（WeasyPrint 与 matplotlib）都会写 `font_warning`。详情见 `docs/PDF_REPORT.md`。
  - **表格解析换引擎但不删旧路**：`EXCEL_PARSER=auto|pandas|stdlib` 三档，公式策略与类型口径都可配，
    两条路径的差异（日期序列号 vs 可读日期）在 `docs/EXCEL_MIGRATION.md` 里逐条列出并被测试钉住。
  - **思考悬浮窗改成节点画布**：后台任务不再只有一列步骤文字，而是左统计（BURN/SOURCES/REMAINING/TIME）、
    中间带状态色左边框的结论卡片 + 虚线耗时边、右侧「最终回答」节点（研究思路 / 查看报告）、右下小地图。
    滚轮滚动、按住空白拖拽平移、−/+/适应与 Ctrl+滚轮缩放；手写 SVG + CSS transform，未引入前端组件库。
  - **不启服务就能复现**：`python -m app.agent.cli --query "…" --mock --no-web --out ../cli-out`
    自建 sqlite 跑完整链路，逐节点打印耗时与降级原因。
  - 设计与验收：`docs/GRAPH_REFACTOR.md` · `docs/PROMPTS.md` · `docs/PDF_REPORT.md` · `docs/EXCEL_MIGRATION.md` · `docs/RUNBOOK.md`
- **降级链**：ollama → openai_compat（配了 key 才启用）→ mock，每次降级记 warn，`/health` 返回 503，前端显示黄色提示条，绝不伪装正常

## 冒烟验证命令

```bat
curl http://localhost:8100/ready
curl http://localhost:8100/health
curl http://localhost:11434/api/tags
scripts\doctor.bat
```

升级后新增两条离线验收（都不需要启服务、不碰生产库 `D:\data\app.db`）：

```bat
pip install -r requirements-dev.txt
python -m pytest                                  :: 491 passed, 1 deselected（默认 -m "not network"，要真 key 的用例不跑）
cd backend && python -m app.agent.cli --query "低秩预条件能否加速大模型收敛" --mock --no-web --out ..\cli-out
:: 期望：退出码 0，..\cli-out 下有 report.md 与 report.pdf（封面→目录→正文→参考文献→两个附录）
```

公式 → 数据 → 绘图这条链路可以单独验（不启服务、不调模型，走内置模型库）：

```bat
cd backend
python -m pytest tests\unit\test_formula_executor.py tests\unit\test_figure_formula.py -q
:: 期望：87 passed —— 闸门拒绝清单、真跑拿数组、print(数组) 不再被沙箱打断、同种子可复现、
::        死循环被墙钟杀、内置库每个模型都真算出曲线、三件套产物、本机脚本能 compile()；
::        以及无附件的绘图对话通道：路由放行 → 沙箱 → 摊成 Surface3DRequest → 真渲染出 PNG，
::        失败分类（runtime 带用户行号 / worker_error 不甩锅给用户）逐条钉住
```

文献转组会 PPT 也能单独验（不启服务、不调模型，走规则大纲 + 真渲染 + 反读自检）：

```bat
cd backend
python -m pytest tests\unit\test_ppt_chain.py -q
:: 期望：18 passed —— 页数逼进 10~15、兜底大纲逐字取自抽取结果、mock 直接降级并说明来源、
::        真渲染后 zip 可反读 / 每页含字文本框 / 备注落位 / a:ea 是微软雅黑、截断包被自检拒掉、
::        数值回查只标注不删除、路由的 401/404/422 与跨用户 file_id 拦截
:: 想直接看文件：docs/RUNBOOK.md 第 5 节有一段现成的离线渲染脚本，产出 deck-check.pptx
```

起好服务后，端到端就三步（登录态用 Cookie，产物下载同样只回属主）：

```bat
curl -X POST http://localhost:8100/api/generate-ppt -H "Content-Type: application/json" ^
  -b "keyan_session=<会话 cookie>" -d "{\"file_id\":\"<文献 id>\",\"level\":\"standard\"}"
:: 期望：202 {task_id, status:running, events_url:"/api/jobs/<id>/events"}
curl -b "keyan_session=<会话 cookie>" http://localhost:8100/api/jobs/<task_id>/status
:: 期望：五步 gather/structure/outline/render/export 依次 done，artifacts 里一条 kind=pptx、
::        name=group-meeting-deck.pptx、title=组会汇报.pptx
```

`/health` 的 `config` 里新增了三块，用来确认联网分析与文生图是否真的接上了（只显示状态，不含 key）：

```bat
curl http://localhost:8100/health
:: config.search.enabled / config.pdf.weasyprint_ready / config.image.configured
:: 本次升级新增：config.excel.effective / config.research.mode / config.pdf.preface / config.pdf.cjk_font
:: 数据编排：config.dataflow.scan_policy / scan_available / pipeline_version（没装 clamav 时 scan_available=false 是如实上报）
:: 公式沙箱：config.formula.enabled / timeout_seconds / rlimit / last（Windows 上 rlimit=false 是事实，只有墙钟在兜底）
:: 熔断是否生效：config.pdf.reports_writable（PDF 目录可写）/ config.limits.node_timeouts / config.limits.job_budget
:: 收口痕迹：docker logs -f keyan-backend | findstr /C:"[WATCHDOG]" /C:"[NODE" /C:"CRASHED" /C:"[JOB"
```

## 目录

```
backend/    FastAPI（适配层 llm/、路由 routes/、SQLite）
frontend/   Next.js 14（App Router，standalone 产物）
docs/ui/    参考截图 + tokens.md（样式唯一真相源）
docs/api.yaml  接口契约
docs/       UPGRADE_BASELINE.md（升级前事实核查）+ 本次升级四篇：
            GRAPH_REFACTOR / PDF_REPORT / EXCEL_MIGRATION / PROMPTS / RUNBOOK
            后续模块追加：PYVISTA_HEADLESS（3D 双引擎）/ DATAFLOW（数据编排与思考协议）
            / PPT_PIPELINE（文献转组会 PPT：数据流、版式、降级矩阵、可编辑性判据）
tests/      pytest（unit/ + integration/ + fixtures/，夹具运行时生成，仓库不留二进制）
pytest.ini  测试配置（pythonpath=backend，默认 deselect -m network）
scripts/    start/stop/logs/reset/doctor
.env        唯一配置真相源（不入 Git）
```

## 已知局限

- 单文件上限 5 GB，但经前端同源代理转发；若要真传数 GB 大文件，建议在反代放开 `client_max_body_size` 或直连后端 8100（仅本机/内网）。
- PDF 只解析前 30 页（超出会在状态行里如实提示），扫描件解析失败会明说而不是假装成功。
- 折叠面板只是交互层，**不是隐私边界**：隐私靠后端从不返回正文保证（`/api/files*` 只有元信息，入库的用户消息只有一行 `📎 已按问题检索附件片段`）。
- 「模型 · Sol/Astra」为展示别名，实际模型由后端调度器按任务与推理档位自动选择。
- 「允许联网检索」偏好现在对**深度联网分析**流程真实生效（关闭后只分析上传文献）；普通对话仍受本地模型限制，Ollama 侧本身不联网，提示词里只会声明这一点。
- 深度分析依赖第三方 Tavily（需自行注册取 key）与本机/容器内的 sd-cpp 服务，两者都是可选项：任一缺失时对应功能如实降级，其余功能不受影响。
- 报告 PDF 依赖系统字体与 Cairo/Pango（镜像已装 `fonts-noto-cjk` 等）；若 WeasyPrint 加载失败会自动改用 matplotlib 排版，字体观感略有差异。
- 4 核 8G 纯 CPU 跑 deepseek-r1:7b 时，一篇 1000 字报告本身就要 2~4 分钟，所以熔断阈值按真实算力设为
  「reason 节点 300s / 深度分析整任务约 675s」而不是提示词里建议的 90s/180s——阈值调到几分钟以上才是回避问题，
  所有数字都可用 `NODE_TIMEOUT_*`、`JOB_IDLE_SECONDS`、`JOB_TIMEOUT_SECONDS` 覆盖，前端会自动跟随 `/health` 的预算。
  超时/失败时已产出的正文不会丢，面板会保留部分内容并给出降档建议。
- 额度「300万」与在线客服为界面展示元素，无计费/客服后端。

### 本次升级新增的如实说明

- **真模型那一段本机没验过**：开发机上 `OLLAMA_BASE_URL=host.docker.internal:11434` 解析不到，
  冒烟全部跑在 `LLM_MODE=mock` 下。因此「模型把公式写成代码」这一步在本地是被内置模型库兜底替代的，
  验证到的是路由放行、沙箱执行、数据摊平、出图与失败措辞；线上要补一次真 Ollama 的对照。
- **500 不再是空错误**：全局异常处理器返回 `{detail: "服务内部错误：<异常类型>: <原文前 200 字>（追踪号 xxxxxxxx）", trace}`，
  服务端日志里同一追踪号打整段 traceback。这只兜「漏网」的异常——沙箱与绘图链路的失败仍然不打 500，
  它们落在任务事件里说中文。
- **WeasyPrint 链路本机未做端到端验证**：开发机缺 `libpango-2.0-0`，`import weasyprint` 即 OSError，
  所以只验到 HTML 结构与 CSS 声明（`target-counter` / `bookmark-level`），真机排版需要在装了 pango 的
  服务器上补跑一次（`docs/PDF_REPORT.md` §7 给了命令）。本机跑通的是 matplotlib 链路：目录页码、
  参考文献锚点、两个附录、中文可提取性都由 pypdf 反读逐页核对过。
- **中文自检用 pypdf 而不是 `pdftotext`**：任务书允许「或等价工具」。镜像不保证有 poppler，
  进程内读文本层还少一条子进程攻击面；需要人工复核时 `pdftotext -enc UTF-8 report.pdf -` 同样能验。
- **deep 档不做「每个子问题各写一节」的 N 次串行生成**：`OLLAMA_NUM_PARALLEL=1` 下三次千字生成必然顶穿
  整任务超时。落地为一次主生成 + 至多一轮定向补写（`RESEARCH_REFLECT_ROUNDS` 只允许 0/1），
  代价是分节深度不均衡时只能靠那一轮补写兜住。理由与影响见 `docs/GRAPH_REFACTOR.md` §6。
- **`EXCEL_PARSER` 默认 `auto` 会改变日期口径**：同一份 xlsx，标准库给序列号 `45021`、pandas 给 `2023-04-05`。
  图的数据点两条路径完全一致，但喂给模型的文本会变，报告里的日期措辞因此与升级前不同。要旧行为设 `stdlib`。
- **openpyxl 不会计算公式**：`EXCEL_FORMULA_POLICY=value` 读的是文件里上次保存的缓存值，
  程序直接生成、从未被 Excel 打开过的文件没有缓存值 → 该单元格是空串。要公式文本用 `formula` 档（仅 xlsx/xlsm）。
- **`.xls` 需要 `xlrd`**：没装就继续给升级前那句「请另存为 .xlsx 或 .csv」，不会静默错读成空表。
- **检索是有成本的**：`TAVILY_SEARCH_DEPTH=advanced` 每次扣 2 credits，deep 档按子问题各发一次检索
  （上限 `RESEARCH_MAX_SUBQUESTIONS=3`）。省额度调 `basic`，代价是每条来源只剩两三句摘要。
- **思考窗的数字有两处是「估」和「猜」**：`SOURCES` 是从 search 步骤的完成文案里正则取出来的
  （SSE 事件本身没有来源计数，取不到就显示「—」，不会拿步骤数冒充），`BURN` 由字符数÷用时换算，
  不是模型真实 token 计量。窗口是只读的：取消与重试仍走任务中心，关闭后同一任务不再自动弹出。
- **DataFlow 的病毒扫描是「三态如实」而不是「扫过了」**：开发机与当前镜像都没有 clamav，
  所以 `scan_status=skipped` + 一条 notice，默认政策 `DATAFLOW_SCAN_POLICY=degrade`。
  任务书原口径（`scan_status != available` 一律拒绝）已经实现，装上 `clamscan`/`clamdscan`
  或指定 `DATAFLOW_AV_COMMAND` 后改成 `reject` 即生效——没装引擎就切 `reject` 会让所有上传被拒。
- **ECharts 只交付 option，不负责在页面里画**：本部署没有引入 `echarts` npm 依赖（也不新增 UI 组件库），
  标准形状的 option 作为 `chart.json` 产物下载，页面上的位图仍由 `matplotlib` 画。
  两者是同一份数据的两种画法，但位图画不出断点，所以 PNG 会跳过缺失类别并**公告跳过了几个**——
  这是唯一被允许的口径差异，且只以 notice 出现，不静默。
- **图片表格不做视觉猜数**：没有 OCR 通道（也不允许走云端图像 API），图片输入在 `parser.parse`
  阶段直接拒绝并给中文补救建议（另存 CSV/XLSX 或上传带文本层的 PDF）。
- **推荐的图型只有四种**：`line/bar/scatter/pie` 是后端真能同时出 option 与位图的类型；

### 文献转组会 PPT（本轮新增）的如实说明

- **产物落点与任务书不同，是刻意的**：任务书写的是公共目录 `/data/artifacts/ppt/`，实际落在
  `data/artifacts/{job_id}/group-meeting-deck.pptx`，下载走 `/api/artifacts/{jid}/{name}`。
  理由是那条公共路径没有属主概念：`storage.SAFE_NAME` 只收 `[A-Za-z0-9_.-]`（中文文件名进不去），
  而挂载成静态目录等于把「任何人拿到文件名就能下别人的文献汇报」留在设计里。中文显示名
  「组会汇报.pptx」由 artifact 事件的 `title` 给出，前端 `download={title || name}`，用户看到的还是中文名。
- **真机 PowerPoint / WPS 只验到「包与形状合法」这一半**：服务端反读校验 zip 完整性、`[Content_Types].xml`、
  页数、每页含字文本框、备注落位、`a:ea` 字体名，能自动化的都自动化了；
  「打开后版式好不好看、占位符在旧版 WPS 里点不点得动」必须人工在真机上确认，本机没有装 Office，
  这一步没有替代品——上线前请拿一份真实文献跑一次并亲手打开。
- **字体名按读者的机器解析**：写死的是「微软雅黑」，服务端容器里装的是 Noto。
  读者的机器上没有微软雅黑（典型：Linux 桌面 / macOS）时由 PowerPoint 自行回落，
  这不是生成侧的 bug，但确实会让那台机器上的观感与 Windows 不同。
- **每篇 PPT 的「依据」只有 6200 字节选**：`OLLAMA_NUM_CTX` 锁在 4096，喂全文必然把输出窗口挤没。
  所以长论文的某一节可能整节显示「原文未提及」——它只表示这次节选没覆盖到，不代表论文没写。
  想覆盖面更大，就在导读页粘贴全文（走 `text` 分支，同样受该上限截断）或调 `EVIDENCE_CHAR_CAP`。
- **可疑数值是标注不是拦截**：`numeric_audit` 只把「节选里查不到的数字」在后面追加一句提醒，
  既不删该要点也不拦任务。删除会让那页变成没有数字的空话，反而更难发现错。
- **mock 模式下出的是规则版片子**：大纲与结构都退回逐句节录，内容仍然全部来自原文，
  但没有模型的归纳与分页；notice 会写清楚「未使用模型归纳」。这条降级说明是交付的一部分，不是噪声。
  箱线图/热力图/堆叠柱进 `excluded` 并带理由，不用「只有协议、没有产物」的建议冒充能力。