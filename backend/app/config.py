import logging
import sys

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("keyan.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    backend_runtime: str = "python"
    llm_mode: str = "ollama"
    db_mode: str = "sqlite"

    ollama_base_url: str = ""
    ollama_api_key: str = ""
    ollama_model: str = ""
    ollama_model_fast: str = ""
    ollama_keep_alive: str = "24h"
    ollama_keep_alive_big: str = "5m"
    ollama_num_ctx: int = 4096
    ollama_num_parallel: int = 1
    ollama_max_loaded_models: int = 1
    ollama_flash_attention: int = 1
    ollama_kv_cache_type: str = "q8_0"
    ollama_temperature: float = 0.2
    ollama_top_p: float = 0.9
    ollama_repeat_penalty: float = 1.1
    switch_jitter_seconds: int = 30

    openai_base_url: str = ""
    openai_api_key: str = ""
    openai_model: str = ""

    request_timeout: int = 180
    max_retries: int = 2
    prompt_token_budget: int = 3000
    # 单文件上传上限（GB）。要求文档写的是 5MB，实测文献 PDF 动辄几百 MB，故做成可配置。
    max_upload_gb: float = 5.0
    # 任务硬超时：超过则自动终止并给出可重试的错误，避免前端一直停在「进行中」
    job_timeout_seconds: int = 900

    # ===== 任务死锁（Hang）熔断 =====
    # 看门狗扫描周期：running 且超过预算/静默无事件的任务，强制落 timeout
    watchdog_period_seconds: int = 30
    # 僵尸判定：一个任务连续这么多秒没有产生任何事件（含 content/step）就视为卡死
    job_idle_seconds: int = 150
    # 各节点级超时（秒）。research 的 reason 故意比其它节点宽：
    # 主力模型是 CPU 上的 deepseek-r1:7b，思维链 + 千字报告实测要 2~4 分钟，
    # 90 秒会把正常任务全杀成 timeout；这里取「正常最慢耗时的约 1.5 倍」。
    node_timeout_search: int = 30
    node_timeout_retrieve: int = 45
    node_timeout_reason: int = 300
    node_timeout_diagram: int = 90
    node_timeout_export: int = 150
    # 流式调用的静默判定（秒）：首块到达前允许更久，因为还要叠加换模耗时；
    # 首块红线 = llm_first_token_seconds + llm_load_allowance（见 llm_first_budget）
    llm_first_token_seconds: int = 60
    llm_load_allowance: int = 150
    llm_stall_seconds: int = 90
    # 输出长度硬上限（治本：7B 一轮写太多必然被 num_ctx 截断）
    max_tokens_report: int = 1200
    max_tokens_diagram: int = 600
    max_tokens_summary: int = 1200

    # ===== 模块十：深度联网文献分析 + PDF 导出 =====
    # Tavily Search API key（约 1000 credits/月）。留空 = 跳过联网检索，只用文献原文分析。
    tavily_api_key: str = ""
    tavily_base_url: str = "https://api.tavily.com"
    tavily_timeout: int = 20
    # 同一 query 的检索结果缓存时长（小时），避免重复扣额度
    search_cache_hours: int = 24
    # 深度科研分析升级（任务书 §3.8）：advanced 每次扣 2 credits，但摘要明显更长。
    # 想省额度可以调回 basic，代价是每条来源只有两三句摘要。
    tavily_search_depth: str = "advanced"
    # 取回整页原文（include_raw_content）。取回来只用于摘证据，绝不整页塞进提示词，
    # 上限见 web_search.raw_content_chars —— 关掉它能省带宽，但证据链会变薄。
    tavily_include_raw_content: bool = True
    tavily_raw_content_chars: int = 4000
    tavily_max_results: int = 5
    # 并发闸门：一次深度分析会按子问题发多次检索，4 核 8G 上放开只会自己打自己
    tavily_concurrency: int = 2

    # ===== 深度科研分析升级：表格解析引擎（任务书 §3.1 / §3.6 / §3.7）=====
    # stdlib = 只用内置 zipfile+ElementTree（升级前的行为，回滚档）
    # pandas = 只用 pandas+openpyxl，缺库直接报可执行错误，不偷偷回退
    # auto   = 装了 pandas+openpyxl 就用新引擎，否则用标准库
    excel_parser: str = "auto"
    # 公式读取策略。openpyxl 不会计算公式：value 读上次保存的缓存值，formula 读公式文本。
    excel_formula_policy: str = "value"
    # 关掉时每个单元格都收成字符串，与升级前逐字同形；打开才返回 int/float/bool
    excel_native_types: bool = False
    # 深度分析链路：plan/section/reflect 三个新节点的开关（fast = 完全等于升级前的五节点）
    research_mode: str = "deep"
    # 报告骨架：reviewer = 顶刊审稿人三段式（核心痛点与流派对立 / 方法论批判 / 未来演进）；
    # classic = 升级前的文献总结四段，逐字回滚用的就是它
    research_report_style: str = "reviewer"
    # 子问题数量硬上限：每多一个子问题就多一次检索 + 一次小模型调用，8G 机器上很贵
    research_max_subquestions: int = 3
    # 反思补写的轮数上限（0 = 不反思）。只允许 0 或 1：再多轮就是拿用户的机器赌气
    research_reflect_rounds: int = 1

    # PDF 落盘目录，留空 = 数据目录下的 reports/
    report_dir: str = ""
    report_retain_hours: int = 24
    # PDF 引擎：auto（优先 WeasyPrint，缺库自动降级）| weasyprint | matplotlib
    pdf_engine: str = "auto"
    # Mermaid 矢量图渲染需要 node + mermaid-cli，4 核 8G 上默认关闭（PDF 内退化为代码块 + 文字版流程）
    report_render_svg: bool = False
    # 报告首页版式：True = 封面页 + 目录页（两条渲染链路都加），False = 升级前的首页版式。
    # 目录页码靠「先布局、再插目录」两趟算出来，万一线上排版错位，这是不改代码就能关的闸门。
    report_preface: bool = True
    # 内存护栏：MemAvailable 低于该值时 PDF 渲染排队而不是并发跑
    min_free_mem_mb: int = 1200

    # ===== 模块十一：本地文生图（sd-cpp 容器）=====
    # 例：http://sd-cpp:1234（compose 网络内的 A1111 兼容服务）。留空 = 未启用，接口如实报错。
    # 超时红线 300s：纯 CPU 一次 1~3 分钟，低于它后端会先断开、sd-cpp 会丢弃这次生成。
    image_backend_url: str = ""
    image_timeout: int = 300
    # 下面三项只是上限提示：image_gen 会按 CPU 红线（256×256 / 10 步）再夹一次，
    # 调大不会生效，只会被覆盖并留下一条 WARNING 日志。
    image_steps: int = 10
    image_width: int = 256
    image_height: int = 256
    # 分辨率与步数是 CPU 红线，CFG/采样器/负面档位才是可以放心调的杠杆：
    # image_cfg 会被夹进 5~12（量化模型 >12 直接把误差画成噪点），
    # image_sampler 只认白名单，image_negative_preset ∈ minimal/standard/strict。
    image_cfg: float = 7.0
    image_sampler: str = "Euler a"
    image_negative_preset: str = "standard"

    # ===== 模块十二：3D 平滑曲面（scipy 插值 + matplotlib，纯 CPU 确定性渲染）=====
    # 单次渲染的软超时（秒）：正常 120x120 网格实测不到 1 秒，90s 是极端数据的兜底
    surface3d_timeout: int = 90
    # 出图 DPI：300 是期刊投稿口径，调到 600 会让 4 核机器慢一个数量级
    surface3d_dpi: int = 300
    # 默认网格边长；上限 200 在 plot_3d 里硬拦，这里只调默认值
    surface3d_grid: int = 120
    surface3d_max_points: int = 20000
    # 同时渲染的图数：matplotlib 建 3D figure 很吃内存，8G 机器两个已经到顶
    surface3d_concurrency: int = 2
    # 渲染引擎：matplotlib 是默认且唯一的保底路径；pyvista 走 VTK 离屏，
    # 稠密曲面更快、立体感更强，但镜像里必须有 pyvista + libgl，缺了会自动回落（见 /health.surface3d）。
    # 选型与实测证据见 tools/pyvista-headless/output/report.md，接入说明见 docs/PYVISTA_HEADLESS.md。
    surface3d_engine: str = "matplotlib"
    # 分带插值链里 rbf 这一档：auto = cubic 因几何退化补不出格子时，用 RBFInterpolator
    # 只补凸包**内**的空洞（不依赖 Delaunay，比直接掉到 nearest 的阶梯面更接近真实趋势）；
    # off = 退回 cubic→linear→nearest。不开放成用户可选项：全局 RBF 的 kernel/smoothing
    # 需要人判断，服务端只用一组保守默认值，并把参数写进产物的 provenance 里可复现。
    surface3d_rbf: str = "auto"

    # ===== 模块十三：DataFlow 编排（准入 → 统一 IR → 推荐 → spec → 五项校验）=====
    # 扫描引擎缺失时的口径：degrade = 如实标注「未扫描」后继续解析，reject = 一律拒绝。
    # 裸机没有 clamav，reject 会让每个文件都卡在 intake，所以默认 degrade，装上引擎再切。
    dataflow_scan_policy: str = "degrade"
    # 解析行数上限，与 storage.TABLE_MAX_ROWS 同口径；截断必须落到 IR.quality.truncated
    dataflow_max_rows: int = 20000
    # 整文件体积上限（Magic Bytes 只读文件头，这条是挡巨型文件、保护 4 核 8G 机器）
    dataflow_max_mb: int = 50
    # 自定义扫描命令；留空则自动探测 clamscan / clamdscan。命令按参数列表执行，不经 shell
    dataflow_av_command: str = ""

    # ===== 模块十四：公式/物理模型 → 数据（kind=chart 的 formula 分支）=====
    # 关掉后公式模式直接返回中文提示，让用户改走「上传数据表」通道；沙箱本身不再起子进程。
    formula_sandbox: bool = True
    # 子进程墙钟超时（秒）：公式代码只是几行向量化运算，正常远小于此；到点即 kill，
    # 这一条是 Windows 上没有 rlimit 时唯一的兜底，别调太大——4 核机器扛不住长跑。
    formula_sandbox_timeout: int = 20
    # POSIX 下 RLIMIT_AS 的上限（MB）：768MB 够 20 万点的数组，又不至于把 8G 机器压垮
    formula_sandbox_memory_mb: int = 768
    formula_sandbox_file_mb: int = 8
    # 单个变量最多回传多少个点：超出就等间隔抽样并如实说明（渲染 5000 点足够画出曲线）
    formula_max_points: int = 5000
    # 送进沙箱的代码长度上限：模型越写越长通常是开始编数据了，早停比执行更省资源
    formula_max_chars: int = 6000
    # 固定随机种子：同一句需求重跑得到同一条「模拟实验」曲线，本机脚本复现的也是它
    formula_noise_seed: int = 20260101

    frontend_port: int = 3100
    backend_port: int = 8100
    cors_origins: str = "http://localhost:3100"
    rate_limit_per_min: int = 60
    rate_limit_llm_per_min: int = 12
    # 期刊门户一次浏览就要发 3–5 个只读请求（栏目/刊头/目次/榜单），和写接口共用 60/分
    # 会让正常的翻页点击被 429 挡掉。只读请求单列一个更宽的桶，依旧限流，不是豁免。
    rate_limit_read_per_min: int = 240

    sqlite_path: str = "/data/app.db"
    postgres_dsn: str = ""

    admin_username: str = "admin"
    admin_password: str = ""

    def validate_contract(self) -> None:
        errors: list[str] = []
        if self.backend_runtime not in ("python", "node"):
            errors.append("BACKEND_RUNTIME 必须为 python|node")
        if self.llm_mode not in ("mock", "ollama", "openai_compat"):
            errors.append("LLM_MODE 必须为 mock|ollama|openai_compat")
        if self.db_mode not in ("sqlite", "postgres"):
            errors.append("DB_MODE 必须为 sqlite|postgres")
        if self.llm_mode == "ollama":
            if not self.ollama_base_url:
                errors.append("LLM_MODE=ollama 时 OLLAMA_BASE_URL 必填")
            if not self.ollama_model or not self.ollama_model_fast:
                errors.append("LLM_MODE=ollama 时 OLLAMA_MODEL 与 OLLAMA_MODEL_FAST 必填")
            if self.ollama_num_ctx > 4096:
                errors.append("OLLAMA_NUM_CTX 不得超过 4096（6GB 显存红线）")
            if self.ollama_num_parallel > 1:
                errors.append("OLLAMA_NUM_PARALLEL 不得超过 1（6GB 显存红线）")
            if self.ollama_max_loaded_models > 1:
                errors.append("OLLAMA_MAX_LOADED_MODELS 不得超过 1（6GB 显存红线）")
            if self.ollama_kv_cache_type != "q8_0":
                errors.append("OLLAMA_KV_CACHE_TYPE 必须为 q8_0（6GB 显存红线）")
            if self.ollama_flash_attention != 1:
                errors.append("OLLAMA_FLASH_ATTENTION 必须为 1（6GB 显存红线）")
        if self.llm_mode == "openai_compat" and not self.openai_api_key:
            errors.append("LLM_MODE=openai_compat 时 OPENAI_API_KEY 必填")
        if self.db_mode == "postgres" and not self.postgres_dsn:
            errors.append("DB_MODE=postgres 时 POSTGRES_DSN 必填")
        if not self.admin_password or len(self.admin_password) < 8:
            errors.append("ADMIN_PASSWORD 必填且至少 8 位（预置管理员密码，见 .env.example）")
        if self.request_timeout <= 0 or self.max_retries < 0:
            errors.append("REQUEST_TIMEOUT 必须为正、MAX_RETRIES 不得为负")
        if self.pdf_engine not in ("auto", "weasyprint", "matplotlib"):
            errors.append("PDF_ENGINE 必须为 auto|weasyprint|matplotlib")
        if self.excel_parser not in ("auto", "pandas", "stdlib"):
            errors.append("EXCEL_PARSER 必须为 auto|pandas|stdlib")
        if self.excel_formula_policy not in ("value", "formula"):
            errors.append("EXCEL_FORMULA_POLICY 必须为 value|formula"
                          "（openpyxl 不会算公式，只能读缓存值或公式文本）")
        if self.tavily_search_depth not in ("advanced", "basic"):
            errors.append("TAVILY_SEARCH_DEPTH 必须为 advanced|basic")
        if not 1 <= self.tavily_max_results <= 20:
            errors.append("TAVILY_MAX_RESULTS 必须在 1~20 之间（Tavily 服务端上限就是 20）")
        if not 1 <= self.tavily_concurrency <= 4:
            errors.append("TAVILY_CONCURRENCY 必须在 1~4 之间（4 核机器建议 2）")
        if self.tavily_raw_content_chars < 0:
            errors.append("TAVILY_RAW_CONTENT_CHARS 不得为负（0 = 只留摘要不取原文）")
        if self.research_mode not in ("deep", "fast"):
            errors.append("RESEARCH_MODE 必须为 deep|fast（fast 完全等于升级前的五节点链路）")
        if self.research_report_style not in ("reviewer", "classic"):
            errors.append("RESEARCH_REPORT_STYLE 必须为 reviewer|classic"
                          "（classic = 升级前的文献总结四段骨架）")
        if not 1 <= self.research_max_subquestions <= 5:
            errors.append("RESEARCH_MAX_SUBQUESTIONS 必须在 1~5 之间（每个子问题都要多跑一次检索）")
        if not 0 <= self.research_reflect_rounds <= 1:
            errors.append("RESEARCH_REFLECT_ROUNDS 只能是 0 或 1（再多轮就是拿 4 核机器赌气）")
        if self.report_retain_hours <= 0:
            errors.append("REPORT_RETAIN_HOURS 必须为正（小时）")
        if self.min_free_mem_mb < 0:
            errors.append("MIN_FREE_MEM_MB 不得为负")
        if self.image_backend_url and not self.image_backend_url.startswith("http"):
            errors.append("IMAGE_BACKEND_URL 必须是 http(s)://host:port 或留空")
        if self.image_timeout <= 0:
            errors.append("IMAGE_TIMEOUT 必须为正（秒）")
        if self.surface3d_timeout <= 0:
            errors.append("SURFACE3D_TIMEOUT 必须为正（秒）")
        if not 8 <= self.surface3d_grid <= 200:
            errors.append("SURFACE3D_GRID 必须在 8~200 之间（4 核机器建议 120）")
        if not 80 <= self.surface3d_dpi <= 600:
            errors.append("SURFACE3D_DPI 必须在 80~600 之间")
        if not 64 <= self.surface3d_max_points <= 20000:
            errors.append("SURFACE3D_MAX_POINTS 必须在 64~20000 之间")
        if not 1 <= self.surface3d_concurrency <= 4:
            errors.append("SURFACE3D_CONCURRENCY 必须在 1~4 之间（8G 内存建议 2）")
        if self.surface3d_engine not in ("matplotlib", "pyvista"):
            errors.append("SURFACE3D_ENGINE 只能是 matplotlib 或 pyvista"
                          "（pyvista 需要镜像里有 pyvista+libgl，缺失时会自动回落 matplotlib）")
        if self.surface3d_rbf not in ("auto", "off"):
            errors.append("SURFACE3D_RBF 只能是 auto 或 off"
                          "（auto = cubic 补不出的凸包内格子交给 RBFInterpolator，"
                          "off = 退回 cubic→linear→nearest 老链）")
        if self.dataflow_scan_policy not in ("degrade", "reject"):
            errors.append("DATAFLOW_SCAN_POLICY 必须为 degrade|reject")
        if not 100 <= self.dataflow_max_rows <= 200000:
            errors.append("DATAFLOW_MAX_ROWS 必须在 100~200000 之间")
        if not 1 <= self.dataflow_max_mb <= 500:
            errors.append("DATAFLOW_MAX_MB 必须在 1~500 之间（MB）")
        if not 3 <= self.formula_sandbox_timeout <= 120:
            errors.append("FORMULA_SANDBOX_TIMEOUT 必须在 3~120 之间（秒；公式沙箱不该比出图还慢）")
        if not 128 <= self.formula_sandbox_memory_mb <= 4096:
            errors.append("FORMULA_SANDBOX_MEMORY_MB 必须在 128~4096 之间（8G 机器建议 768）")
        if not 1 <= self.formula_sandbox_file_mb <= 128:
            errors.append("FORMULA_SANDBOX_FILE_MB 必须在 1~128 之间（MB）")
        if not 64 <= self.formula_max_points <= 50000:
            errors.append("FORMULA_MAX_POINTS 必须在 64~50000 之间")
        if not 500 <= self.formula_max_chars <= 20000:
            errors.append("FORMULA_MAX_CHARS 必须在 500~20000 之间")
        if self.watchdog_period_seconds < 5:
            errors.append("WATCHDOG_PERIOD_SECONDS 不得小于 5")
        if self.job_idle_seconds < 10:
            errors.append("JOB_IDLE_SECONDS 不得小于 10")
        for name, val in (("NODE_TIMEOUT_SEARCH", self.node_timeout_search),
                          ("NODE_TIMEOUT_RETRIEVE", self.node_timeout_retrieve),
                          ("NODE_TIMEOUT_REASON", self.node_timeout_reason),
                          ("NODE_TIMEOUT_DIAGRAM", self.node_timeout_diagram),
                          ("NODE_TIMEOUT_EXPORT", self.node_timeout_export),
                          ("LLM_FIRST_TOKEN_SECONDS", self.llm_first_token_seconds),
                          ("LLM_LOAD_ALLOWANCE", self.llm_load_allowance),
                          ("LLM_STALL_SECONDS", self.llm_stall_seconds),
                          ("MAX_TOKENS_REPORT", self.max_tokens_report),
                          ("MAX_TOKENS_DIAGRAM", self.max_tokens_diagram),
                          ("MAX_TOKENS_SUMMARY", self.max_tokens_summary)):
            if val <= 0:
                errors.append(f"{name} 必须为正（秒/字）")
        if self.llm_stall_seconds >= self.node_timeout_reason:
            errors.append("LLM_STALL_SECONDS 必须小于 NODE_TIMEOUT_REASON，否则节点超时永远不生效")
        if errors:
            for e in errors:
                logger.error("配置错误: %s", e)
            raise ValueError("; ".join(errors))

    # ------------------------------------------------------------------ 熔断预算

    def llm_first_budget(self) -> float:
        """模型首块红线：等首 token + 允许换模加载，避免把正常换模误判成挂起。"""
        return float(self.llm_first_token_seconds + self.llm_load_allowance)

    def node_timeouts(self) -> dict[str, float]:
        return {
            "search": float(self.node_timeout_search),
            "retrieve": float(self.node_timeout_retrieve),
            "reason": float(self.node_timeout_reason),
            # plan/reflect 只在 RESEARCH_MODE=deep 出现，都用小模型（instant/fast）：
            # 拆题与自查各多一次调用，换来的是「按子问题分别检索」，值不值这 100 秒由开关决定
            "plan": 45.0,
            "reflect": 60.0,
            "diagram": float(self.node_timeout_diagram),
            "export": float(self.node_timeout_export),
            "audit": 30.0,
            "format": float(self.node_timeout_reason),
            "attach": float(self.node_timeout_retrieve),
            "index": 120.0,
            "load": 60.0,
            "plot": 120.0,
            # 公式 → 数据：一次小模型写码 + 一次子进程求解。它不是 STEP_PLANS 里的步骤名
            # （公式分支仍用 load/plot/export 三步），只进 job_budget 的 chart-formula 档，
            # 所以调大它只影响这一档预算，不会把普通出图任务的额度一起撑大。
            "formula": float(self.formula_sandbox_timeout) + 90.0,
            # 科研绘图的意图判定只是一次小结构化输出，30s 足够；超时就当作 advise 降级继续答
            "intent": 30.0,
            # 纯 CPU 出图本身就要 IMAGE_TIMEOUT，再加一段 sd-cpp 单队列的排队余量
            "image": float(self.image_timeout) + 90.0,
            # 3D 曲面：渲染本身秒级，但同机最多 2 个并发渲染，排队要算进节点预算
            "render3d": float(self.surface3d_timeout) * 2 + 30.0,
            "save": 15.0,
            # 文献转组会 PPT（kind=ppt）：解析+按小节检索合在 gather 一步说清楚，
            # structure/outline 各一次结构化调用，render 是纯 CPU 落盘（秒级，但大文件
            # 首次导入 python-pptx 也算在这里）。
            "gather": 150.0,
            "structure": 200.0,
            "outline": 240.0,
            "render": 60.0,
            # DataFlow 五阶段全本地、无 LLM。这里的数字是极端数据的天花板
            # （扫描子进程、20k 行 XLSX、matplotlib 出图），不是预期耗时——预期耗时由
            # StepTracker 的 db.step_stats() 平滑值给出。
            "intake": 25.0,
            "parse": 90.0,
            "recommend": 10.0,
            "build": 20.0,
            # verify 里还包含 chart.png / chart.json 落盘，按一次 plot 的量级给
            "verify": 90.0,
        }

    def job_budget(self, kind: str) -> float:
        """单个任务的墙上时间预算：所有节点超时之和 + 排队余量。

        看门狗与前端熔断都以它为准，避免出现「后端还在正常跑、前端先判死」。
        同时受 JOB_TIMEOUT_SECONDS 封顶，防止有人把节点超时调得离谱。

        "figure" 不是独立的 kind，而是 kind=chat 且 payload.module=figure 时
        jobs.budget_for() 换用的预算档：多了一次意图判定和一张纯 CPU 本地慢图。
        """
        nt = self.node_timeouts()
        # deep 模式多了 plan/reflect 两个小模型节点，并且检索要按子问题各发一次，
        # 所以预算里补 (子问题数-1) 份 search —— 否则看门狗会在正常跑完之前先判死。
        research_plan = ("plan", "search", "retrieve", "reason", "reflect", "diagram", "export") \
            if self.research_mode == "deep" \
            else ("search", "retrieve", "reason", "diagram", "export")
        plan = {
            "chat": ("attach", "reason", "audit"),
            "figure": ("attach", "intent", "reason", "image"),
            "research": research_plan,
            "lit-guide": ("index", "retrieve", "reason", "audit", "export"),
            # 文献转 PPT：比导读多两次模型调用与一次渲染，但省掉了配图与 PDF 导出
            "ppt": ("gather", "structure", "outline", "render", "export"),
            "knowledge-front": ("attach", "reason", "format", "audit", "export"),
            "food": ("attach", "reason", "format", "export"),
            "inspiration": ("attach", "reason", "format", "audit", "export"),
            # 深挖档没有 format/audit，但多一次附件检索；单列一档，否则看门狗按整档预算放行
            "inspiration-drill": ("attach", "reason", "export"),
            "chart": ("load", "plot", "export"),
            # 公式模式（payload.formula）比读表模式多一次「模型写代码 + 子进程求解」，
            # 步骤名仍复用 load/plot/export，只在预算上换档：不换就会被看门狗按普通出图判死。
            "chart-formula": ("formula", "load", "plot", "export"),
            "image": ("image",),
            # 3D 曲面：读数据 + 排队渲染 + 落盘记历史，预算比文生图小一个量级
            "surface3d": ("load", "render3d", "save"),
            # DataFlow：五个阶段串行，全本地；verify 那一档已经把出图落盘算进去了
            "dataflow": ("intake", "parse", "recommend", "build", "verify"),
        }.get(kind, ("reason",))
        total = sum(nt[s] for s in plan) + 60.0
        if kind == "research" and self.research_mode == "deep":
            total += nt["search"] * max(0, self.research_max_subquestions - 1)
        return max(60.0, min(float(self.job_timeout_seconds), total))


def load_settings() -> Settings:
    try:
        s = Settings()
        s.validate_contract()
        return s
    except (ValidationError, ValueError) as exc:
        print(f"[启动失败] 配置校验未通过:\n{exc}", file=sys.stderr)
        sys.exit(1)