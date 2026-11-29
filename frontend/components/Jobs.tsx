'use client';

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { API_BASE, JobArtifact, JobKind, JobStatus, fetchJobs, startJob, cancelJob, UNAUTHORIZED_EVENT } from '@/lib/api';
import { useApp } from './Shell';

export interface JobRuntime {
  id: string;
  kind: JobKind;
  payload: Record<string, unknown>;
  status: JobStatus;
  content: string;
  reasoning: string;
  model: string;
  llmStatus: string;
  conversationId: string | null;
  error: string | null;
  notices: string[];
  artifacts: JobArtifact[];
}

interface JobsCtx {
  jobs: Record<string, JobRuntime>;
  start: (kind: JobKind, payload: Record<string, unknown>) => Promise<string>;
  cancel: (id: string) => Promise<void>;
  restoreLatest: (kind: JobKind) => Promise<void>;
  runningCount: number;
}

const Ctx = createContext<JobsCtx>({ jobs: {}, start: async () => '', cancel: async () => {}, restoreLatest: async () => {}, runningCount: 0 });
export const useJobs = () => useContext(Ctx);

const TERMINAL: JobStatus[] = ['done', 'error', 'cancelled'];

export function JobsProvider({ children }: { children: React.ReactNode }) {
  const [jobs, setJobs] = useState<Record<string, JobRuntime>>({});
  const seqRef = useRef<Record<string, number>>({});
  const aliveRef = useRef<Record<string, boolean>>({});
  const { bumpConv } = useApp();

  const patch = useCallback((id: string, fn: (j: JobRuntime) => JobRuntime) => {
    setJobs(prev => (prev[id] ? { ...prev, [id]: fn(prev[id]) } : prev));
  }, []);

  const apply = useCallback((id: string, ev: any) => {
    if (typeof ev.seq === 'number') seqRef.current[id] = ev.seq;
    switch (ev.type) {
      case 'meta':
        patch(id, j => ({ ...j, conversationId: ev.conversation_id }));
        break;
      case 'reasoning':
        patch(id, j => ({ ...j, reasoning: j.reasoning + ev.delta }));
        break;
      case 'content':
        patch(id, j => ({ ...j, content: j.content + ev.delta }));
        break;
      case 'notice':
        patch(id, j => ({ ...j, notices: [...j.notices.slice(-2), ev.message] }));
        break;
      case 'artifact':
        patch(id, j => ({ ...j, artifacts: [...j.artifacts, { kind: ev.kind, name: ev.name, url: ev.url }] }));
        break;
      case 'done':
        patch(id, j => (j.status === 'cancelled' ? j : { ...j, status: 'done', model: ev.model || j.model, llmStatus: ev.status || 'ok', conversationId: ev.conversation_id || j.conversationId }));
        bumpConv();
        break;
      case 'error':
        patch(id, j => (j.status === 'cancelled' ? j : { ...j, status: 'error', error: ev.message }));
        break;
      case 'cancelled':
        patch(id, j => ({ ...j, status: 'cancelled' }));
        break;
    }
  }, [patch, bumpConv]);

  const attach = useCallback(async (id: string, kind: JobKind, payload: Record<string, unknown>) => {
    aliveRef.current[id] = true;
    setJobs(prev => ({
      ...prev,
      [id]: prev[id] || {
        id, kind, payload, status: 'running', content: '', reasoning: '', model: '',
        llmStatus: '', conversationId: (payload.conversation_id as string) || null,
        error: null, notices: [], artifacts: [],
      },
    }));
    let retries = 0;
    while (aliveRef.current[id]) {
      const from = (seqRef.current[id] || 0) + 1;
      try {
        const r = await fetch(`${API_BASE}/api/jobs/${id}/events?from_seq=${from}`, { cache: 'no-store' });
        if (r.status === 401) {
          window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
          aliveRef.current[id] = false;
          return;
        }
        if (!r.ok || !r.body) throw new Error(`事件流失败 (${r.status})`);
        const reader = r.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        let terminal = false;
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf('\n\n')) >= 0) {
            const chunk = buf.slice(0, idx).trim();
            buf = buf.slice(idx + 2);
            if (!chunk.startsWith('data:')) continue;
            try {
              const ev = JSON.parse(chunk.slice(5).trim());
              apply(id, ev);
              if (TERMINAL.includes(ev.type)) terminal = true;
            } catch {}
          }
        }
        if (terminal) { aliveRef.current[id] = false; return; }
      } catch {
        retries += 1;
        if (retries > 20) {
          patch(id, j => ({ ...j, status: 'error', error: '事件流连接中断，请刷新页面恢复任务状态' }));
          aliveRef.current[id] = false;
          return;
        }
        await new Promise(res => setTimeout(res, 1500));
      }
    }
  }, [apply, patch]);

  const start = useCallback(async (kind: JobKind, payload: Record<string, unknown>) => {
    const id = await startJob(kind, payload);
    seqRef.current[id] = 0;
    void attach(id, kind, payload);
    return id;
  }, [attach]);

  const cancel = useCallback(async (id: string) => { await cancelJob(id); }, []);

  const attachRunning = useCallback(async () => {
    try {
      const list = await fetchJobs('running');
      for (const j of list) {
        if (aliveRef.current[j.id] || seqRef.current[j.id]) continue;
        const r = await fetch(`${API_BASE}/api/jobs/${j.id}`, { cache: 'no-store' });
        if (!r.ok) continue;
        const full = await r.json();
        void attach(j.id, j.kind, full.payload || {});
      }
    } catch {}
  }, [attach]);

  useEffect(() => {
    void attachRunning();
    const t = setInterval(() => void attachRunning(), 5000);
    return () => {
      clearInterval(t);
      Object.keys(aliveRef.current).forEach(k => { aliveRef.current[k] = false; });
    };
  }, [attachRunning]);

  const restoreLatest = useCallback(async (kind: JobKind) => {
    try {
      const list = await fetchJobs(undefined, kind, 1);
      const j = list[0];
      if (!j || aliveRef.current[j.id] || seqRef.current[j.id]) return;
      const r = await fetch(`${API_BASE}/api/jobs/${j.id}`, { cache: 'no-store' });
      if (!r.ok) return;
      const full = await r.json();
      void attach(j.id, j.kind, full.payload || {});
    } catch {}
  }, [attach]);

  const runningCount = Object.values(jobs).filter(j => j.status === 'running').length;

  return <Ctx.Provider value={{ jobs, start, cancel, restoreLatest, runningCount }}>{children}</Ctx.Provider>;
}