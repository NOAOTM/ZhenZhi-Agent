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
    throw new Error(detail);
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

export interface FileMeta { id: string; name: string; size: number; ext: string; created_at: number }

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

export async function fetchJobs(status?: JobStatus, kind?: JobKind, limit?: number): Promise<{ id: string; kind: JobKind; status: JobStatus }[]> {
  const p = new URLSearchParams();
  if (status) p.set('status', status);
  if (kind) p.set('kind', kind);
  if (limit) p.set('limit', String(limit));
  const q = p.toString() ? `?${p.toString()}` : '';
  return jsonOrThrow(await fetch(`${API_BASE}/api/jobs${q}`, { cache: 'no-store' }));
}

export async function uploadFile(file: File): Promise<FileMeta> {
  const fd = new FormData();
  fd.append('file', file);
  return jsonOrThrow(await fetch(`${API_BASE}/api/files`, { method: 'POST', body: fd }));
}

export async function listFiles(): Promise<FileMeta[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files`, { cache: 'no-store' }));
}

export async function deleteFile(id: string): Promise<void> {
  await jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}`, { method: 'DELETE' }));
}

export async function extractFile(id: string): Promise<{ text: string; chars: number; name: string }> {
  return jsonOrThrow(await fetch(`${API_BASE}/api/files/${id}/extract`, { method: 'POST' }));
}

export const fileDownloadUrl = (id: string) => `${API_BASE}/api/files/${id}/download`;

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