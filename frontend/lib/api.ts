export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || '';

export interface AuthUser {
  id: string;
  username: string;
  role: 'admin' | 'user';
  status: 'active' | 'disabled';
  created_at: number;
}

export interface AdminUser extends AuthUser {
  convs: number;
  files: number;
  jobs: number;
}

export const UNAUTHORIZED_EVENT = 'keyan-unauthorized';

export interface Conversation {
  id: string;
  module: string;
  title: string;
  updated_at: number;
}

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  reasoning?: string;
  model?: string;
  status?: string;
}

export interface Prefs {
  research_mode: 'quick' | 'deep' | 'broad';
  language: 'zh' | 'en' | 'bilingual';
  citation: 'gbt7714' | 'apa7' | 'nature' | 'vancouver';
  show_process: boolean;
  allow_web: boolean;
}

export interface Health {
  status: 'ok' | 'degraded';
  llm: { adapter: string; ok: boolean; error?: string | null; degraded_reason?: string | null };
  config?: {
    llm_mode?: string; db_mode?: string; max_upload_mb?: number; job_timeout_seconds?: number;
    search?: { provider: string; enabled: boolean; cache_ttl_seconds: number; max_results: number };
    pdf?: {
      engine: string; retain_hours: number; min_free_mem_mb: number; weasyprint_ready: boolean;
      reports_writable?: boolean; reports_error?: string;
    };
    /** 后端熔断预算：前端超时熔断直接沿用，避免「后端还在跑、前端先判死」 */
    limits?: {
      watchdog_period_seconds?: number; job_idle_seconds?: number;
      job_timeout_seconds?: number; node_timeouts?: Record<string, number>;
      job_budget?: Record<string, number>;
    };
    image?: {
      backend: string; configured: boolean; timeout_seconds: number; size: string; steps: number;
      /** true = 尺寸/步数被 CPU 红线强制收口，上层传什么都没用 */
      cpu_capped?: boolean;
      /** sd-cpp 单队列的实时计数，用于说明「排队」而不是「失败」 */
      queued_now?: number; done?: number; timeout?: number; error?: number;
      /** 真正会发出去的采样参数（研究报告口径：页面要显示实际值，不是配置表原值） */
      cfg_scale?: number; sampler?: string; negative_preset?: string;
      /** 分项超时：read 是 CPU 最坏耗时预算，connect 短到能快速失败 */
      connect_timeout?: number; read_timeout?: number; pool_timeout?: number;
      /** 最近 40 次成功出图的耗时分布，用来判断客户端超时是否配错 */
      latency_p50_ms?: number; latency_p95_ms?: number; latency_samples?: number;
      queue_p95_ms?: number;
      /** 只对 connect 阶段重试，read 超时绝不重试，所以这个数应该很小 */
      connect_retry?: number; polish?: number;
    };
    /** 模块十二：3D 曲面渲染引擎状态（available=false 时接口只回中文错误，不 500） */
    surface3d?: {
      /** SURFACE3D_ENGINE 原值；真正画图用的是 engine_effective，两者不同时看 engine_note */
      engine: string; engine_effective?: string; engine_note?: string;
      backend: string; available: boolean; error: string;
      timeout_seconds: number; dpi: number; default_grid: number; max_grid: number;
      max_points: number; concurrency: number; cjk_font?: string;
      /** VTK 只认 add_text(font_file=…)：这个路径能证明镜像里的中文字体真的被扫到了 */
      cjk_font_file?: string;
      /** 族名对上不等于有汉字字形：这是拿 FT2Font 字形表实测「温度-0.5」的结果 */
      cjk_glyph_ok?: boolean;
      /** 上面那次字形实测用的样本串 */
      cjk_glyph_sample?: string;
      /** true = 是靠丢弃 matplotlib fontList 缓存重扫才找到中文字体（镜像分层顺序问题的信号） */
      font_cache_rebuilt?: boolean;
      /** 服务端按顺序尝试的中文字体族名表 */
      font_candidates?: string[];
      /** 服务端支持的视图形态与矢量导出格式（当前 single/triptych/gallery、svg/pdf） */
      views?: string[]; exports?: string[];
      /** pyvista 侧只报探测过的事实：没启用该引擎时 pyvista_window_ok 为 null（未探测） */
      pyvista_available?: boolean; pyvista_version?: string; pyvista_error?: string;
      pyvista_window_ok?: boolean | null; pyvista_window_type?: string;
    };
  };
}

/** 五类失败：网络 / 超时 / 鉴权 / 服务端 / 客户端。UI 按类别给不同话术，不把原始异常抛给用户。 */
export type ErrorKind = 'network' | 'timeout' | 'auth' | 'server' | 'client' | 'canceled';

export class ApiError extends Error {
  kind: ErrorKind;
  status: number;
  hint: string;

  constructor(message: string, kind: ErrorKind, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = status;
    this.hint = HINTS[kind];
  }
}

const HINTS: Record<ErrorKind, string> = {
  network: '连不上后端服务：确认服务已启动、地址可访问。',
  timeout: '请求超时：模型可能仍在加载或文件较大，稍后重试。',
  auth: '登录状态已失效，请重新登录。',
  server: '后端或模型服务异常：任务会如实报错，不会静默降级。',
  client: '请求被拒绝：请按提示修正后重试。',
  canceled: '已取消。',
};

function classify(status: number): ErrorKind {
  if (status === 0) return 'network';
  if (status === 401 || status === 403) return 'auth';
  if (status === 408 || status === 504) return 'timeout';
  if (status >= 500) return 'server';
  return 'client';
}

async function jsonOrThrow(r: Response) {
  if (!r.ok) {
    if (r.status === 401 && typeof window !== 'undefined'
        && !/\/api\/auth\/(login|register)$/.test(r.url)) {
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
    }
    let detail = `请求失败 (${r.status})`;
    try {
      const body = await r.json();
      if (body.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
    } catch {}
    throw new ApiError(detail, classify(r.status), r.status);
  }
  return r.json();
}

export async function fetchHealth(): Promise<Health | null> {
  try {
    const r = await fetch(`${API_BASE}/health`, { cache: 'no-store' });
    const h = (await r.json()) as Health;
    setJobBudgets(h?.config?.limits?.job_budget);
    return h;
  } catch {
    return null;
  }
}

/**
 * 熔断预算（毫秒）：与后端 Settings.job_budget(kind) 对齐，取不到时回退 150s。
 * 前端必须比后端晚一步判死，否则用户看到「超时」而后端还在白跑、还占着模型。
 */
export const FALLBACK_BREAK_MS = 150_000;
let jobBudgets: Record<string, number> | null = null;

export function setJobBudgets(map: Record<string, number> | undefined | null): void {
  if (map && typeof map === 'object' && Object.keys(map).length) jobBudgets = map;
}

export function jobBreakMs(kind: string, jobId?: string): number {
  // 有任务级预算就用它（module=figure 的出图任务比通用对话长得多），否则退回 kind 级
  const sec = (jobId ? JOB_BUDGET_SEC[jobId] : undefined) ?? jobBudgets?.[kind];
  if (typeof sec !== 'number' || sec <= 0) return FALLBACK_BREAK_MS;
  // +15s 余量：等后端自己收口，前端只在它之后兜底
  return Math.round((sec + 15) * 1000);
}

async function authPost(path: string, body: { username: string; password: string }): Promise<AuthUser> {
  return jsonOrThrow(await fetch(`${API_BASE}${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }));
}

export const login = (username: string, password: string) => authPost('/api/auth/login', { username, password });
export const register = (username: string, password: string) => authPost('/api/auth/register', { username, password });

export async function fetchMe(): Promise<AuthUser> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/auth/me`, { cache: 'no-store' }));
}

export async function logout(): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/auth/logout`, { method: 'POST' }));
}

export async function fetchUsers(): Promise<AdminUser[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/admin/users`, { cache: 'no-store' }));
}

export async function patchUser(
  id: string,
  patch: { status?: 'active' | 'disabled'; role?: 'admin' | 'user'; password?: string },
): Promise<AuthUser> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/admin/users/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
  }));
}

export async function deleteUser(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/admin/users/${id}`, { method: 'DELETE' }));
}

export async function fetchConversations(module: string): Promise<Conversation[]> {
  const r = await fetch(`${API_BASE}/api/conversations?module=${module}`, { cache: 'no-store' });
  return jsonOrThrow(r);
}

export async function fetchConversation(id: string): Promise<{ id: string; module: string; title: string; messages: ChatMessage[] }> {
  const r = await fetch(`${API_BASE}/api/conversations/${id}`, { cache: 'no-store' });
  return jsonOrThrow(r);
}

export async function deleteConversation(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/conversations/${id}`, { method: 'DELETE' }));
}

export async function fetchPrefs(): Promise<Prefs> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/prefs`, { cache: 'no-store' }));
}

export async function savePrefs(p: Prefs): Promise<Prefs> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/prefs`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(p),
  }));
}

export type JobKind = 'chat' | 'lit-guide' | 'chart' | 'knowledge-front' | 'food' | 'inspiration'
  | 'image' | 'surface3d' | 'research' | 'dataflow' | 'ppt';
/** timeout = 后端节点超时/看门狗回收；cancelled = 用户取消。两者都必须让前端停表。 */
export type JobStatus = 'running' | 'done' | 'error' | 'timeout' | 'cancelled';

export const JOB_TERMINAL: JobStatus[] = ['done', 'error', 'timeout', 'cancelled'];

export const isTerminalJob = (s: JobStatus) => JOB_TERMINAL.includes(s);

/** 统一的状态文案：新增终态时只改这里，别在六个组件里各写一遍三元表达式 */
export const jobStatusLabel = (s: JobStatus): string =>
  s === 'running' ? '运行中' : s === 'done' ? '已完成'
    : s === 'timeout' ? '超时' : s === 'cancelled' ? '已取消' : '失败';

export interface JobArtifact { kind: string; name: string; url: string; title?: string }

/** 后端 storage.IMAGE_EXT 的镜像：图片走缩略图/预览，不走文本抽取 */
export const IMAGE_EXT = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'];
/** 后端 storage.TABLE_EXT 的前端镜像：只有这些扩展名能被解析出行列。
 * 上传本身不受此限制（任意文件都能传），这里只决定「数据图表/3D 曲面」的候选列表。
 */
export const TABLE_EXT = ['csv', 'tsv', 'txt', 'md', 'log', 'json', 'xlsx', 'xlsm', 'xls'];
/** 后端 PARSEABLE_EXT 去掉图片：正文能被检索引用，才配当「文献」候选 */
export const DOC_READ_EXT = ['pdf', 'docx', 'txt', 'md', 'csv', 'tsv', 'json', 'tex', 'log',
  'yaml', 'yml', 'html', 'xml', 'xlsx', 'xlsm'];

export const hasExt = (list: string[], ext: string) =>
  list.includes((ext || '').toLowerCase().replace(/^\./, ''));
export const isTableFile = (ext: string) => hasExt(TABLE_EXT, ext);
export const isReadableDoc = (ext: string) => hasExt(DOC_READ_EXT, ext);

export interface FileMeta {
  id: string; name: string; size: number; ext: string; created_at: number;
  /** PDF = 页数；txt/md/csv/json/tex = 页（≈每 2000 tokens 一块，等于 chunks）；图片 = 1 */
  pages?: number | null;
  /** 本次实际解析的页数（受解析上限约束） */
  pages_parsed?: number | null;
  chars?: number | null;
  chunks?: number | null;
  truncated?: boolean;
  index_status?: 'ok' | 'skipped' | 'error';
  /** index_status === 'error' 时给人看的中文原因 */
  index_error?: string | null;
  /** 后端返回的上传结果提示（原样展示，不截断） */
  notice?: string;
}

export type JobStepStatus = 'pending' | 'running' | 'done' | 'error' | 'skipped';

export interface JobStep {
  id: string;
  name: string;
  status: JobStepStatus;
  stepIndex?: number | null;
  stepTotal?: number | null;
  elapsed?: number | null;
  message?: string;
  /** 前端本地记录的进入 running 的时刻（status 接口不返回） */
  startedAt?: number | null;
}

export interface JobProgress {
  currentStep: number;
  totalSteps: number;
  percent: number;
  etaSeconds?: number | null;
}

export interface JobStatusInfo {
  id: string;
  kind: JobKind;
  status: JobStatus;
  steps: JobStep[];
  progress: JobProgress | null;
  artifacts: JobArtifact[];
  error: string | null;
  elapsed_seconds?: number | null;
  /** 后端该任务实际采用的墙上预算（秒），用于前端熔断与进度面板提示 */
  budget_seconds?: number | null;
  content_chars?: number | null;
  /** 该任务发出的 notice（降级原因、沙箱口径等）。刷新后靠它把「为什么这张图是兜底出来的」找回来。 */
  notices?: string[] | null;
  /** 终态任务才回：整段正文（最多 CONTENT_SNAPSHOT_CAP 字），刷新后靠它还原卡片与报告 */
  content?: string | null;
  /** DataFlow 任务的思考协议快照（backend fold_thinking 的原样输出），老 kind 不带。
   *  结构见 lib/thinking.ts 的 ThinkGraph；这里保持松类型以免 api ↔ thinking 互相引用。 */
  thinking?: Record<string, unknown> | null;
}

export interface Stats {
  conversations: number; messages: number; tokens_est: number;
  by_module: { module: string; c: number }[];
  jobs_done: number; files: number;
  scheduler: { model_loaded: string | null; switches_total: number; switch_cost_ms: number; cache_hits: number } | null;
}

export interface ScheduleItem {
  id?: string; title: string; weekday: number; start_min: number; end_min: number;
  weeks?: string; location?: string;
}

export const artifactUrl = (path: string) => `${API_BASE}${path}`;

/**
 * 启动对话类任务时 payload 支持可选 file_ids: string[]（最多 5 个），
 * 附件正文由后端按需检索，前端不得把文件内容塞进 message。
 */
export async function startJob(kind: JobKind, payload: Record<string, unknown>): Promise<string> {
  const r = await jsonOrThrow(await fetch(`${API_BASE}/api/jobs`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind, payload }),
  }));
  // 后端会回它真正采用的墙上预算（科研绘图比通用对话多一张纯 CPU 慢图），
  // 记下来给熔断用，否则前端会按 chat 的秒数把正常出图判死。
  if (r?.id && typeof r.budget_seconds === 'number') JOB_BUDGET_SEC[r.id] = r.budget_seconds;
  return r.id;
}

/** jobId -> 后端预算秒数；刷新页面恢复任务时会被 /status 快照再纠正一次 */
const JOB_BUDGET_SEC: Record<string, number> = {};
export const rememberJobBudget = (id: string, sec: number): void => {
  if (id && Number.isFinite(sec) && sec > 0) JOB_BUDGET_SEC[id] = sec;
};

export async function cancelJob(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/jobs/${id}/cancel`, { method: 'POST' }));
}

/** 任务快照：步骤列表 + 进度 + 产物，用于刷新页面后恢复进度（SSE 的兜底） */
export async function fetchJobStatus(id: string): Promise<JobStatusInfo> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/jobs/${id}/status`, { cache: 'no-store' }));
}

/** `/api/jobs` 的列表行：后端本来就返回 payload 与时间戳，之前只是没写进类型 */
export interface JobSummary {
  id: string;
  kind: JobKind;
  status: JobStatus;
  payload?: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
}

export async function fetchJobs(status?: JobStatus, kind?: JobKind, limit?: number): Promise<JobSummary[]> {
  const p = new URLSearchParams();
  if (status) p.set('status', status);
  if (kind) p.set('kind', kind);
  if (limit) p.set('limit', String(limit));
  const q = p.toString() ? `?${p.toString()}` : '';
  return jsonOrThrow(await fetch(`${API_BASE}/api/jobs${q}`, { cache: 'no-store' }));
}

export interface UploadHandlers {
  /** sent/total 为字节数；total 为 0 时无法计算百分比 */
  onProgress?: (sent: number, total: number) => void;
  signal?: AbortSignal;
}

/**
 * 上传走 XHR：fetch 拿不到上传进度，也无法在中途干净地中止 multipart 请求。
 * 响应只有元信息（页数/字数/分块数），正文绝不回传前端。
 */
export function uploadFile(file: File, handlers: UploadHandlers = {}): Promise<FileMeta> {
  const { onProgress, signal } = handlers;
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError('已取消上传。', 'canceled'));
      return;
    }
    const fd = new FormData();
    fd.append('file', file);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API_BASE}/api/files`);
    if (API_BASE) xhr.withCredentials = true;
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) onProgress?.(e.loaded, e.total);
    };
    xhr.onload = () => {
      let body: any = null;
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 200 && xhr.status < 300 && body && body.id) {
        resolve(body as FileMeta);
        return;
      }
      if (xhr.status === 401 && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
      }
      const detail = (body && (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)))
        || `上传失败 (${xhr.status})`;
      reject(new ApiError(detail, classify(xhr.status), xhr.status));
    };
    xhr.onerror = () => reject(new ApiError('上传中断：网络断开或后端不可用。', 'network'));
    xhr.ontimeout = () => reject(new ApiError('上传超时，请稍后重试。', 'timeout'));
    xhr.onabort = () => reject(new ApiError('已取消上传。', 'canceled'));
    if (signal) signal.addEventListener('abort', () => xhr.abort(), { once: true });
    xhr.send(fd);
  });
}

export async function listFiles(): Promise<FileMeta[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files`, { cache: 'no-store' }));
}

export async function deleteFile(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}`, { method: 'DELETE' }));
}

/** 重新索引并返回文件元信息（不含正文） */
export async function extractFile(id: string): Promise<FileMeta> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}/extract`, { method: 'POST' }));
}

export const fileDownloadUrl = (id: string) => `${API_BASE}/api/files/${id}/download`;

/** 浏览器内原样打开（Content-Disposition: inline）——沉浸式阅读左侧的 PDF 帧用它 */
export const fileViewUrl = (id: string) => `${API_BASE}/api/files/${id}/view`;

/** 阅读正文。只有属主拿得到；扫描件会给出如实 notice 而不是空白 */
export interface ReadingPayload {
  id: string;
  name: string;
  ext: string;
  text: string;
  chars: number;
  truncated: boolean;
  /** file = 纯文本原件逐字；index = 由解析分块重组，排版与原件不同 */
  source: 'file' | 'index';
  notice: string;
}

export async function fetchReadingText(id: string): Promise<ReadingPayload> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}/text`, { cache: 'no-store' }));
}

/** 后端解析出的表格结构：列名必须由后端给，XLSX 是 zip+xml，浏览器自己读只会拿到乱码 */
export interface FileTableNumeric {
  column: string;
  numeric: number;   // 非空且能转成数字的格子数
  probed: number;    // 非空格子数（分母刻意不含空值）
  share: number;
  blank: number;
}

export interface FileTableMeta {
  name: string;
  ext: string;
  rows: number;
  columns: string[];
  /** 绘图真正会用的那几列：与 `columns` 不一致就说明后端把某一列判成了文本列 */
  numeric_cols: string[];
  numeric_detail: FileTableNumeric[];
  min_numeric_share: number;
  truncated: boolean;
  preview: Record<string, string | number | boolean | null>[];
}

/** 415/400/422 的 detail 是后端写好的中文原因，直接展示，不静默失败 */
export async function tableInfo(id: string): Promise<FileTableMeta> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}/table`, { cache: 'no-store' }));
}

/** 附件正文红线：带附件的消息正常只有用户自己敲的字，异常超长即视为正文误入。 */
const FILE_MSG_LIMIT = 8000;

export function sanitizeFileMessage(message: string, fileIds: string[]): string {
  if (!fileIds.length || message.length <= FILE_MSG_LIMIT) return message;
  if (typeof console !== 'undefined') {
    console.warn(`[真知] 带附件的消息达 ${message.length} 字（>${FILE_MSG_LIMIT}），`
      + '疑似文档正文被写入消息，已截断。请检查上传逻辑。');
  }
  return message.slice(0, FILE_MSG_LIMIT) + '\n\n…（消息过长已截断）';
}

export async function fetchStats(): Promise<Stats> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/stats`, { cache: 'no-store' }));
}

export async function fetchProfile(): Promise<{ nickname: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/profile`, { cache: 'no-store' }));
}

export async function saveProfile(nickname: string): Promise<{ nickname: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/profile`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nickname }),
  }));
}

export async function fetchSchedule(): Promise<ScheduleItem[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/schedule`, { cache: 'no-store' }));
}

export async function addSchedule(item: ScheduleItem): Promise<ScheduleItem> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/schedule`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(item),
  }));
}

export async function updateSchedule(id: string, item: ScheduleItem): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/schedule/${id}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(item),
  }));
}

export async function deleteSchedule(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/schedule/${id}`, { method: 'DELETE' }));
}

/* ==================== 模块十：深度联网文献分析 ==================== */

export interface AdvancedResearchResult {
  task_id: string;
  status: JobStatus;
  title?: string;
  markdown: string;
  mermaid: string;
  /** 导出失败时为 null，失败原因见 pdf_error */
  pdf_url: string | null;
  /** PDF 没出来不影响正文，这里如实说明原因，前端给可重试的提示 */
  pdf_error?: string;
  diagram_error?: string;
  pdf_expired?: boolean;
  error: string;
  elapsed_seconds?: number;
  sources?: { title: string; url: string; snippet?: string }[];
  model?: string;
  llm_status?: string;
  conversation_id?: string;
}

export interface AdvancedResearchProgress {
  task_id: string;
  status: JobStatus;
  steps: JobStep[];
  progress: JobProgress | null;
  artifacts: JobArtifact[];
  error: string;
  elapsed_seconds: number;
}

export interface AdvancedResearchOptions {
  fileIds?: string[];
  /** 推理档位，取值集合由后端 LEVELS 校验，这里保持 string 以便直接透传下拉框的值 */
  level?: string;
  modelOverride?: 'fast' | 'big' | null;
  conversationId?: string | null;
}

/** 返回后端 task_id（就是一个 research 任务），进度继续走 /api/jobs/{id}/events 的 SSE。 */
export async function startAdvancedResearch(
  query: string, opts: AdvancedResearchOptions = {},
): Promise<{ task_id: string; status: JobStatus; events_url: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/advanced-research`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query,
      file_ids: opts.fileIds ?? [],
      level: opts.level ?? 'deep',
      model_override: opts.modelOverride ?? null,
      conversation_id: opts.conversationId ?? null,
    }),
  }));
}

export async function fetchAdvancedResearch(taskId: string): Promise<AdvancedResearchProgress> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/advanced-research/${taskId}`, { cache: 'no-store' }));
}

export async function fetchAdvancedResearchResult(taskId: string): Promise<AdvancedResearchResult> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/advanced-research/${taskId}/result`, { cache: 'no-store' }));
}

export const reportUrl = (path: string, inline = false) =>
  `${API_BASE}${path}${inline ? (path.includes('?') ? '&' : '?') + 'inline=1' : ''}`;

export interface ResearchListItem {
  task_id: string; status: JobStatus; query: string; title: string;
  pdf_url: string; has_result: boolean; created_at: number;
}

/** 打开历史会话时找回对应的深度分析报告（后端按 payload.conversation_id 匹配）。 */
export async function listAdvancedResearch(conversationId: string): Promise<ResearchListItem[]> {
  const q = new URLSearchParams({ conversation_id: conversationId, limit: '5' });
  const r = await jsonOrThrow(await fetch(`${API_BASE}/api/advanced-research?${q}`, { cache: 'no-store' }));
  return r?.items ?? [];
}

/* ==================== 模块十一：本地 sd-cpp 文生图 ==================== */

export interface GeneratedImage {
  id: string; name: string; prompt: string; size: number; created_at: number;
  url: string; size_text?: string;
}

export const imageUrl = (path: string) => `${API_BASE}${path}`;

export async function listImages(limit = 24): Promise<GeneratedImage[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/images?limit=${limit}`, { cache: 'no-store' }));
}

export async function deleteImage(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/images/${id}`, { method: 'DELETE' }));
}

/* ==================== 美食推荐：瀑布流 UGC（点赞/收藏/评论/排行榜全部落库） ==================== */

export interface FoodPost {
  id: string;
  title: string;
  body: string;
  cover: string;
  /** 后端存的是逗号分隔串，展示前自行 split */
  tags: string;
  /** user=自己发布，ai=把 AI 推荐存进瀑布流 */
  source: 'user' | 'ai' | string;
  job_id: string;
  created_at: number;
  like_count: number;
  fav_count: number;
  comment_count: number;
  i_liked: boolean;
  i_faved: boolean;
  author?: string;
}

export interface FoodComment {
  id: string;
  post_id: string;
  content: string;
  created_at: number;
  author: string;
}

export interface FoodRankItem {
  rank: number;
  id: string;
  title: string;
  count: number;
  tags: string;
}

export type FoodReactionKind = 'like' | 'fav';
export type FoodRankKind = 'likes' | 'favorites' | 'comments';

export async function listFoodPosts(opts: { tag?: string; q?: string; limit?: number; offset?: number } = {}): Promise<FoodPost[]> {
  const p = new URLSearchParams();
  if (opts.tag) p.set('tag', opts.tag);
  if (opts.q) p.set('q', opts.q);
  p.set('limit', String(opts.limit ?? 60));
  p.set('offset', String(opts.offset ?? 0));
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/posts?${p}`, { cache: 'no-store' }));
}

export async function createFoodPost(input: {
  title: string; body?: string; cover?: string; tags?: string;
  source?: 'user' | 'ai'; job_id?: string;
}): Promise<FoodPost> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/posts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  }));
}

export async function deleteFoodPost(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/food/posts/${id}`, { method: 'DELETE' }));
}

/** 幂等开关：服务端返回该帖的最新计数，前端直接覆盖本地状态，不做乐观加减 */
export async function setFoodReaction(id: string, kind: FoodReactionKind, on: boolean):
  Promise<{ like_count: number; fav_count: number; comment_count: number }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/posts/${id}/reaction`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind, on }),
  }));
}

export async function listFoodComments(id: string): Promise<FoodComment[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/posts/${id}/comments`, { cache: 'no-store' }));
}

export async function addFoodComment(id: string, content: string): Promise<FoodComment> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/posts/${id}/comments`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  }));
}

export async function deleteFoodComment(cid: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/food/comments/${cid}`, { method: 'DELETE' }));
}

export async function listFoodRankings(kind: FoodRankKind, limit = 8): Promise<FoodRankItem[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/food/rankings?kind=${kind}&limit=${limit}`, { cache: 'no-store' }));
}

/* ==================== 知识前沿：arXiv 真接口 + 本站真实点击 ==================== */

export interface ArxivCat { key: string; label: string }

/** citations 为 -1 表示「还没查过被引」，与 0（真·零引用）是两回事，界面要分开显示 */
export interface ArxivItem {
  id: string;
  base: string;
  cat: string;
  title: string;
  authors: string;
  abstract: string;
  link: string;
  pdf: string;
  published: number;
  updated: number;
  tags: string;
  citations: number;
  cited_at: number;
  fetched_at: number;
  read_count: number;
  pdf_count: number;
  i_read: boolean;
  i_pdfed: boolean;
}

/** live=刚抓到 / recent=30s 内抓过直接用库 / cache=抓取失败回落到旧库，三者必须在页面上区分开 */
export type ArxivSource = 'live' | 'recent' | 'cache' | 'none' | string;

export interface ArxivSyncResult {
  ok: boolean;
  source: ArxivSource;
  count: number;
  error: string;
  wait?: number;
  cat: string;
  items: ArxivItem[];
  overview: { count: number; newest: number; fetched_at: number };
  months: { month: string; count: number }[];
}

export interface ArxivRankItem {
  rank: number; id: string; title: string; count: number; published: number; cat: string;
}

export type ArxivRankKind = 'pdf' | 'reads' | 'citations';
export type ArxivOrder = 'latest' | 'citations' | 'reads' | 'pdf';

export async function listArxivCats(): Promise<{ categories: ArxivCat[]; min_fetch_gap_seconds: number }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/cats`, { cache: 'no-store' }));
}

/** days>0 只收近 N 天投稿（网络首发），days=0 收该栏最新一批（本期目次） */
export async function syncArxiv(cat: string, opts: { days?: number; max_results?: number; force?: boolean } = {}): Promise<ArxivSyncResult> {
  const p = new URLSearchParams({ cat });
  p.set('days', String(opts.days ?? 0));
  p.set('max_results', String(opts.max_results ?? 40));
  if (opts.force) p.set('force', 'true');
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/sync?${p}`, { method: 'POST' }));
}

export async function listArxivItems(opts: { cat?: string; month?: string; q?: string; order?: ArxivOrder; limit?: number; offset?: number; days?: number } = {}): Promise<ArxivItem[]> {
  const p = new URLSearchParams();
  if (opts.cat) p.set('cat', opts.cat);
  if (opts.month) p.set('month', opts.month);
  if (opts.q) p.set('q', opts.q);
  // days>0 = 「网络首发」窗口，与 sync 用的 submittedDate 区间同一口径
  if (opts.days) p.set('days', String(opts.days));
  p.set('order', opts.order ?? 'latest');
  p.set('limit', String(opts.limit ?? 30));
  p.set('offset', String(opts.offset ?? 0));
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/items?${p}`, { cache: 'no-store' }));
}

/** 刊头元信息 + 过刊期号：进页面先读库，抓取留给按钮 */
export async function fetchArxivOverview(cat = ''): Promise<{
  overview: { count: number; newest: number; fetched_at: number };
  months: { month: string; count: number }[]; cat: string; label: string;
}> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/overview?cat=${encodeURIComponent(cat)}`, { cache: 'no-store' }));
}

/** 榜单里的行只有 id/标题/计数，点开时用它取整条，免得阅读页摘要空白 */
export async function fetchArxivItem(id: string): Promise<ArxivItem> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/item/${encodeURIComponent(id)}`, { cache: 'no-store' }));
}

export async function listArxivRanking(kind: ArxivRankKind, cat = '', limit = 8): Promise<{ kind: ArxivRankKind; rows: ArxivRankItem[] }> {
  const p = new URLSearchParams({ kind, limit: String(limit) });
  if (cat) p.set('cat', cat);
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/ranking?${p}`, { cache: 'no-store' }));
}

/** 记一次本站点击：同一人同一篇同一类只算一次，所以榜面数量级是「多少人看过」 */
export async function trackArxiv(id: string, kind: 'view' | 'pdf' = 'view'):
  Promise<{ ok: boolean; added?: boolean; count?: number; reason?: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/track`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, kind }),
  }));
}

export async function fetchArxivCite(id: string): Promise<{ id: string; cite: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/cite/${encodeURIComponent(id)}`, { cache: 'no-store' }));
}

/** ids 留空时后端自己挑「还没查过被引」的一批（上限 20），前端不要囤一整页再全量刷 */
export async function refreshArxivCitations(cat = '', ids: string[] = []):
  Promise<{ ok: boolean; asked: number; updated: number; found?: number; error: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/arxiv/citations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cat, ids }),
  }));
}

/* ==================== 模块十二：3D 平滑曲面（scipy 插值 + matplotlib，非 sd-cpp） ==================== */

export interface Surface3DReq {
  x: number[];
  y: number[];
  z: number[];
  method?: 'cubic' | 'linear' | 'nearest';
  grid_resolution?: number;
  title?: string;
  xlabel?: string;
  ylabel?: string;
  zlabel?: string;
  cmap?: string;
  view_elev?: number;
  view_azim?: number;
  /**
   * single = 一张平滑曲面；triptych = 三画面合成一张；
   * gallery = 同一份插值结果一次输出三张独立 PNG（后端默认，前端画廊按 charts 渲染）
   */
  views?: 'single' | 'triptych' | 'gallery';
  /** PNG 主图必出；这里追加 SVG / PDF 矢量下载件（组图模式只对第 1 张生效） */
  exports?: Array<'svg' | 'pdf'>;
}

/** 一次渲染产出的一张独立图片：后端 charts 数组的元素，前端画廊只认这个 */
export interface Surface3DChart {
  kind: string;
  title?: string;
  url: string;
  file_name?: string;
  id?: string;
}

export interface Surface3DRes {
  ok: boolean;
  image_url?: string | null;
  method_used?: string | null;
  grid_shape?: number[] | null;
  points_used?: number | null;
  extrapolated_cells?: number | null;
  views?: string | null;
  panels?: number | null;
  /**
   * 本次渲染真正产出的所有图片（gallery=3 张，single/triptych=1 张）。
   * image_url 恒等于 charts[0].url；画廊渲染只遍历这个数组，不用拿 views 反推张数。
   */
  charts?: Surface3DChart[] | null;
  /** 各插值方法实际补出的网格格数，如 {cubic: 8100, linear: 3200, nearest: 700} */
  method_bands?: Record<string, number> | null;
  /** 已产出的矢量下载件：{svg: '/api/surface3d/exports/x.svg', pdf: ...} */
  exports?: Record<string, string> | null;
  /** 矢量件单张失败的原因；只作说明，不影响 PNG 是否成功 */
  export_errors?: string[] | null;
  /**
   * 几何诊断 + 降级取证：退化度（SVD 最小奇异值/尺度）、凸包内外格数、
   * 每档链的失败原因、是否做过坐标归一化。字段全为可选项，缺了就当没数据。
   */
  diagnostics?: {
    points_raw?: number | null;
    points_used?: number | null;
    non_finite_dropped?: number | null;
    duplicate_merged?: number | null;
    span_x?: number | null;
    span_y?: number | null;
    svd_ratio?: number | null;
    scale_ratio?: number | null;
    near_collinear?: boolean | null;
    scaled?: boolean | null;
    qhull_options?: string | null;
    chain?: string[] | null;
    hull_ok?: boolean | null;
    grid_cells?: number | null;
    interior_cells?: number | null;
    exterior_cells?: number | null;
    interior_unfilled?: number | null;
    rbf?: string | null;
    rbf_kernel?: string | null;
    rbf_max_points?: number | null;
    errors?: Record<string, string> | null;
  } | null;
  /** 留出法（20%）自检：把随机留出的已知点回插，看误差量级；跑不起来时为空对象 */
  holdout?: {
    rmse?: number | null;
    mae?: number | null;
    r2?: number | null;
    z_span?: number | null;
    rmse_over_span?: number | null;
    n_points?: number | null;
    n_train?: number | null;
    n_test?: number | null;
    n_compared?: number | null;
    n_outside_hull?: number | null;
    method?: string | null;
    seed?: number | null;
  } | null;
  /** 可复现性：算法版本、插值参数、清洗规则 */
  provenance?: {
    numpy?: string | null;
    scipy?: string | null;
    matplotlib?: string | null;
    method_requested?: string | null;
    chain?: string[] | null;
    rbf?: string | null;
    seed?: number | null;
    [key: string]: unknown;
  } | null;
  note?: string | null;
  elapsed_seconds?: number | null;
  id?: string | null;
  error?: string | null;
}

/**
 * 同步出图：120×120 网格在 4 核 CPU 上实测亚秒级，没必要绕 jobs 轮询。
 * 渲染失败后端回 200 + {ok:false,error:"中文原因"}（不抛 500），参数非法才回 422；
 * 两种错误都已经是给人看的中文，前端原样展示，不再二次加工。
 */
export async function generate3dSurface(req: Surface3DReq): Promise<Surface3DRes> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/generate-3d-surface`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  }));
}