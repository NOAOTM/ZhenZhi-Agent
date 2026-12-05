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
  config?: { llm_mode?: string; db_mode?: string; max_upload_mb?: number; job_timeout_seconds?: number };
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
    return (await r.json()) as Health;
  } catch {
    return null;
  }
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

export type JobKind = 'chat' | 'lit-guide' | 'chart' | 'knowledge-front' | 'food' | 'inspiration';
export type JobStatus = 'running' | 'done' | 'error' | 'cancelled';

export interface JobArtifact { kind: string; name: string; url: string }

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
  content_chars?: number | null;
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
  return r.id;
}

export async function cancelJob(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/jobs/${id}/cancel`, { method: 'POST' }));
}

/** 任务快照：步骤列表 + 进度 + 产物，用于刷新页面后恢复进度（SSE 的兜底） */
export async function fetchJobStatus(id: string): Promise<JobStatusInfo> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/jobs/${id}/status`, { cache: 'no-store' }));
}

export async function fetchJobs(status?: JobStatus, kind?: JobKind, limit?: number): Promise<{ id: string; kind: JobKind; status: JobStatus }[]> {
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