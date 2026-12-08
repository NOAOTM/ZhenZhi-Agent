'use client';

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { API_BASE, ApiError, FALLBACK_BREAK_MS, JobArtifact, JobKind, JobProgress, JobStatus, JobStep, fetchJobStatus, fetchJobs, jobBreakMs, rememberJobBudget, startJob, cancelJob, UNAUTHORIZED_EVENT } from '@/lib/api';
import { ThinkGraph, applyThinkingEvent, thinkingFromSnapshot } from '@/lib/thinking';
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
  /** SSE step 事件按 stepId 覆盖合并，保留首次出现顺序 */
  steps: JobStep[];
  /** DataFlow 思考协议折叠出的推理图；老 kind 恒为 null，画布继续走 steps 线性布局 */
  thinking: ThinkGraph | null;
  progress: JobProgress | null;
  startedAt: number;
  endedAt: number | null;
}

interface JobsCtx {
  jobs: Record<string, JobRuntime>;
  start: (kind: JobKind, payload: Record<string, unknown>) => Promise<string>;
  /** 接管一个已经存在的任务 id（/api/advanced-research 这类不走 /api/jobs 的入口） */
  adopt: (id: string, kind: JobKind, payload?: Record<string, unknown>) => void;
  cancel: (id: string) => Promise<void>;
  restoreLatest: (kind: JobKind) => Promise<void>;
  runningCount: number;
}

const Ctx = createContext<JobsCtx>({ jobs: {}, start: async () => '', adopt: () => {}, cancel: async () => {}, restoreLatest: async () => {}, runningCount: 0 });
export const useJobs = () => useContext(Ctx);

const TERMINAL: JobStatus[] = ['done', 'error', 'timeout', 'cancelled'];

/**
 * 这条事件是否该收口 SSE。error 只有在「不是可恢复错误」时才算终态：
 * 思考协议里的 error{recoverable:true} 意思是「这一步没成、图还能继续长」，
 * 停流会让后面的 chart.spec / final 永远收不到，画布就冻在半路。
 */
function stopsStream(ev: any): boolean {
  if (!TERMINAL.includes(ev?.type as JobStatus)) return false;
  return !(ev.type === 'error' && ev.recoverable === true && !ev.terminal_status);
}

/** 思考协议事件：全部并进 thinking 图，与 steps 双轨共存，老 kind 一条都不会命中。 */
const THINKING_EVENTS = new Set([
  'step.start', 'thinking.delta', 'tool.call', 'tool.result', 'phase.awaiting_tool',
  'graph.node', 'graph.edge', 'ir.ready', 'chart.candidates', 'chart.spec',
  'verify.result', 'final',
]);
/** SSE 断线重连退避：1s → 2s → 3s → 封顶 5s（固定 1.5s 重连是「疯狂轮询」的一半成因） */
const BACKOFF_MS = [1000, 2000, 3000, 5000];

export function JobsProvider({ children }: { children: React.ReactNode }) {
  const [jobs, setJobs] = useState<Record<string, JobRuntime>>({});
  const seqRef = useRef<Record<string, number>>({});
  const aliveRef = useRef<Record<string, boolean>>({});
  const abortRef = useRef<Record<string, AbortController>>({});
  const breakerRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  const jobsRef = useRef<Record<string, JobRuntime>>({});
  jobsRef.current = jobs;
  const { bumpConv } = useApp();

  const patch = useCallback((id: string, fn: (j: JobRuntime) => JobRuntime) => {
    setJobs(prev => (prev[id] ? { ...prev, [id]: fn(prev[id]) } : prev));
  }, []);

  const apply = useCallback((id: string, ev: any) => {
    if (typeof ev.seq === 'number') seqRef.current[id] = ev.seq;
    if (THINKING_EVENTS.has(ev?.type)) {
      patch(id, j => ({ ...j, thinking: applyThinkingEvent(j.thinking, ev) }));
    }
    switch (ev.type) {
      case 'meta':
        patch(id, j => ({ ...j, conversationId: ev.conversation_id }));
        break;
      case 'reasoning':
        patch(id, j => ({ ...j, reasoning: j.reasoning + ev.delta }));
        break;
      case 'content':
        // 已终态就不再叠正文：刷新时「快照 + SSE 重放」会把同一段内容送到两次，
        // 用户看到的是摘要重复两遍。流式中的任务（status=running）不受影响，照旧逐段追加。
        patch(id, j => (TERMINAL.includes(j.status) && j.content ? j : { ...j, content: j.content + ev.delta }));
        break;
      case 'notice':
        patch(id, j => ({ ...j, notices: [...j.notices.slice(-2), ev.message] }));
        break;
      case 'artifact':
        // 刷新后 SSE 会从 seq=1 重放，同一个产物会再来一次事件，按 url 去重才不会成双
        // 组图一次 emit 三张 png，中文名（平滑曲面/等高线投影/线框）只有后端知道，原样带过去
        patch(id, j => (j.artifacts.some(a => a.url === ev.url) ? j
          : { ...j, artifacts: [...j.artifacts,
              { kind: ev.kind, name: ev.name, url: ev.url, title: ev.title }] }));
        break;
      case 'step':
        patch(id, j => {
          if (!ev.stepId) return j;
          const i = j.steps.findIndex(s => s.id === ev.stepId);
          if (i < 0) {
            return {
              ...j,
              steps: [...j.steps, {
                id: ev.stepId, name: ev.stepName || ev.stepId,
                status: ev.status || 'pending',
                stepIndex: ev.stepIndex ?? null, stepTotal: ev.stepTotal ?? null,
                elapsed: ev.elapsed ?? null, message: ev.message || '',
                startedAt: ev.status === 'running' ? Date.now() : null,
              }],
            };
          }
          const prev = j.steps[i];
          const status: JobStep['status'] = ev.status || prev.status;
          const merged: JobStep = {
            ...prev,
            name: ev.stepName || prev.name,
            status,
            stepIndex: ev.stepIndex ?? prev.stepIndex ?? null,
            stepTotal: ev.stepTotal ?? prev.stepTotal ?? null,
            elapsed: ev.elapsed ?? prev.elapsed ?? null,
            message: ev.message || prev.message || '',
            startedAt: status === 'running' && prev.status !== 'running' ? Date.now() : prev.startedAt ?? null,
          };
          const steps = j.steps.slice();
          steps[i] = merged;
          return { ...j, steps };
        });
        break;
      case 'progress':
        patch(id, j => ({
          ...j,
          progress: {
            currentStep: ev.currentStep ?? j.progress?.currentStep ?? 0,
            totalSteps: ev.totalSteps ?? j.progress?.totalSteps ?? 0,
            percent: ev.percent ?? j.progress?.percent ?? 0,
            etaSeconds: ev.etaSeconds ?? null,
          },
        }));
        break;
      case 'done':
        patch(id, j => (j.status === 'cancelled' ? j : { ...j, status: 'done', endedAt: Date.now(), model: ev.model || j.model, llmStatus: ev.status || 'ok', conversationId: ev.conversation_id || j.conversationId }));
        bumpConv();
        break;
      case 'error':
        // 可恢复错误只记一条提示：判任务失败会让后面的产物永远显示不出来
        if (ev.recoverable === true && !ev.terminal_status) {
          patch(id, j => ({
            ...j,
            notices: [...j.notices.slice(-2), ev.message || '该步骤未完成，后续步骤继续'],
          }));
          break;
        }
        // 后端把超时也作为 error 事件下发，terminal_status 决定卡片是「失败」还是「超时」
        patch(id, j => (j.status === 'cancelled' ? j : {
          ...j,
          status: ev.terminal_status === 'timeout' ? 'timeout' : 'error',
          endedAt: Date.now(), error: ev.message,
        }));
        break;
      case 'timeout':
        patch(id, j => (j.status === 'cancelled' ? j : { ...j, status: 'timeout', endedAt: Date.now(), error: ev.message }));
        break;
      case 'cancelled':
        patch(id, j => ({ ...j, status: 'cancelled', endedAt: j.endedAt ?? Date.now() }));
        break;
    }
  }, [patch, bumpConv]);

  const stop = useCallback((id: string) => {
    aliveRef.current[id] = false;
    const t = breakerRef.current[id];
    if (t) { clearTimeout(t); delete breakerRef.current[id]; }
    const ac = abortRef.current[id];
    if (ac) { ac.abort(); delete abortRef.current[id]; }
  }, []);

  /** 运行时长熔断：到点就停表落 timeout，绝不允许页面无限转圈 */
  const armBreaker = useCallback((id: string, kind: JobKind, startedAt: number) => {
    const prev = breakerRef.current[id];
    if (prev) clearTimeout(prev);
    // 优先用后端为该任务下发的预算：module=figure 要多等一张纯 CPU 慢图，比通用对话长得多
    const limit = jobBreakMs(kind, id);
    const left = Math.max(3000, startedAt + limit - Date.now());
    breakerRef.current[id] = setTimeout(() => {
      delete breakerRef.current[id];
      if (!aliveRef.current[id]) return;
      patch(id, j => {
        if (TERMINAL.includes(j.status)) return j;
        // 话术按任务分岔：生图（含科研绘图）卡在纯 CPU 队列上，
        // 「缩短文献篇幅」那套只对长文本任务成立，用在生图上属于误导。
        const imageLike = j.kind === 'image' || j.payload?.module === 'figure';
        const advice = imageLike
          ? 'CPU 算力正在排队，请稍后在历史记录中查看'
          : '请缩短文献篇幅或减少联网分析范围后重试。';
        return {
          ...j, status: 'timeout', endedAt: Date.now(),
          error: j.error || `任务已超过 ${Math.round(limit / 1000)} 秒仍未完成，前端已停止等待。${advice}`,
        };
      });
      void cancelJob(id).catch(() => { /* 后端可能已经下线，取消失败不影响停表 */ });
      stop(id);
    }, left);
  }, [patch, stop]);

  /** /status 快照的 404 计数：连续 3 次即认定任务不存在，停表报错，绝不空转 */
  const missRef = useRef<Record<string, number>>({});

  /**
   * A.3 轮询防护：job_id 为空绝不发请求（否则就是抓包里 /api/jobs//status 的 404）；
   * 404 单独计数并连错 3 次才收口，其它错误只忽略本次——SSE 才是主通道，这里只做快照兜底。
   */
  const safeStatus = useCallback(async (id: string) => {
    if (!id) return null;
    try {
      const st = await fetchJobStatus(id);
      missRef.current[id] = 0;
      if (typeof st.budget_seconds === 'number') rememberJobBudget(id, st.budget_seconds);
      return st;
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        const n = (missRef.current[id] || 0) + 1;
        missRef.current[id] = n;
        if (n >= 3) {
          patch(id, j => (TERMINAL.includes(j.status) ? j : {
            ...j, status: 'error', endedAt: Date.now(),
            error: '后端连续 3 次查不到这个任务（status 返回 404），已停止查询。'
              + '通常是后端服务重启过，请重新发起一次。',
          }));
          stop(id);
        }
      }
      return null;
    }
  }, [patch, stop]);

  const attach = useCallback(async (id: string, kind: JobKind, payload: Record<string, unknown>) => {
    if (!id) return;                    // 空 job_id 一律不接管，也不发任何 /status、/events 请求
    aliveRef.current[id] = true;
    setJobs(prev => ({
      ...prev,
      [id]: prev[id] || {
        id, kind, payload, status: 'running', content: '', reasoning: '', model: '',
        llmStatus: '', conversationId: (payload.conversation_id as string) || null,
        error: null, notices: [], artifacts: [],
        steps: [], thinking: null, progress: null, startedAt: Date.now(), endedAt: null,
      },
    }));
    const startedAt = Date.now();
    armBreaker(id, kind, startedAt);
    // 刷新页面恢复任务时本地还没有 steps，先用 /status 快照预填充（404 由 safeStatus 计数收口）
    void safeStatus(id).then(st => {
      if (!st) return;
      if (TERMINAL.includes(st.status)) {
        // 终态任务也得把折叠好的思考图捞回来：否则刷新后悬浮窗退回线性视图，
        // 而 startedAt 停在「点刷新那一刻」，卡片会显示「用时 0.1 秒」。
        const ended = Date.now();
        const secs = typeof st.elapsed_seconds === 'number' ? st.elapsed_seconds : null;
        patch(id, j => ({
          ...j,
          status: st.status, endedAt: ended,
          startedAt: secs != null ? ended - secs * 1000 : j.startedAt,
          steps: j.steps.length ? j.steps : (st.steps || []).map(s => ({ ...s, startedAt: null })),
          progress: st.progress || j.progress,
          artifacts: j.artifacts.length ? j.artifacts : (st.artifacts || []),
          // notice 是「这张图为什么是兜底出来的」的唯一出处（内置库替参数、沙箱没挂 rlimit…），
          // 只活在 SSE 里就会被刷新抹掉；SSE 重放已攒到的更长，就不被快照截断的那几条覆盖。
          notices: j.notices.length >= (st.notices?.length || 0) ? j.notices : (st.notices || []),
          // 终态任务下面立刻 stop()，SSE 重放很可能一个字都没到；正文只能从快照取。
          // 取更长的那份：重放已经攒了一半时不能被更短的快照覆盖掉。
          content: (st.content && st.content.length >= j.content.length) ? st.content : j.content,
          thinking: j.thinking || thinkingFromSnapshot(st.thinking) || null,
          error: j.error || st.error || null,
        }));
        stop(id);
        return;
      }
      // 用后端的真实耗时纠正起点，熔断才不会从「刷新那一刻」重新计时
      const real = typeof st.elapsed_seconds === 'number'
        ? Date.now() - st.elapsed_seconds * 1000 : startedAt;
      patch(id, j => ({
        ...j,
        steps: j.steps.length ? j.steps : (st.steps || []).map(s => ({ ...s, startedAt: null })),
        // 刷新页面时 SSE 是从 from_seq=1 重放的，但快照先到；先用后端折好的图占位，
        // 后面的重放是幂等 upsert，不会出现两份节点。
        thinking: j.thinking || thinkingFromSnapshot(st.thinking),
        progress: st.progress || j.progress,
        error: j.error || st.error || null,
        startedAt: real,
      }));
      armBreaker(id, kind, real);
    });
    let retries = 0;
    while (aliveRef.current[id]) {
      const from = (seqRef.current[id] || 0) + 1;
      const ac = new AbortController();
      abortRef.current[id] = ac;
      try {
        const r = await fetch(`${API_BASE}/api/jobs/${id}/events?from_seq=${from}`,
          { cache: 'no-store', signal: ac.signal });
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
        retries = 0;                     // 连上就算恢复，退避重新从 1s 开始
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
              if (stopsStream(ev)) terminal = true;
            } catch { /* 半截 JSON：下一拍补齐即可，不值得打断流 */ }
          }
        }
        if (terminal) { stop(id); return; }
        throw new Error('事件流提前结束');
      } catch {
        if (!aliveRef.current[id]) return;          // 主动 abort / 已终态：不是失败
        retries += 1;
        if (retries > 8) {
          patch(id, j => (TERMINAL.includes(j.status) ? j : {
            ...j, status: 'timeout', endedAt: Date.now(),
            error: `无法连接后端事件流（已重试 ${retries} 次）。请检查服务是否仍在运行，或刷新页面恢复任务。`,
          }));
          stop(id);
          return;
        }
        const wait = BACKOFF_MS[Math.min(retries - 1, BACKOFF_MS.length - 1)];
        await new Promise(res => setTimeout(res, wait));
      } finally {
        delete abortRef.current[id];
      }
    }
    stop(id);
  }, [apply, patch, stop, armBreaker, safeStatus]);

  const start = useCallback(async (kind: JobKind, payload: Record<string, unknown>) => {
    const id = await startJob(kind, payload);
    if (!id) throw new ApiError('后端未返回任务编号（job_id 为空）', 'server');
    seqRef.current[id] = 0;
    void attach(id, kind, payload);
    return id;
  }, [attach]);

  const cancel = useCallback(async (id: string) => {
    await cancelJob(id);
    // stop() 之后再也收不到后端的 cancelled 事件，所以本地自己落终态：
    // 否则面板会永远停在「⏳ 进行中 + 取消任务」，用户以为还在跑。
    patch(id, j => ({
      ...j,
      status: 'cancelled',
      endedAt: j.endedAt ?? Date.now(),
      steps: (j.steps || []).map(s => (s.status === 'running' || s.status === 'pending'
        ? { ...s, status: s.status === 'running' ? 'skipped' as const : s.status, message: s.status === 'running' ? '已取消' : s.message }
        : s)),
    }));
    stop(id);
  }, [patch, stop]);

  const adopt = useCallback((id: string, kind: JobKind, payload: Record<string, unknown> = {}) => {
    if (!id || aliveRef.current[id] || seqRef.current[id]) return;   // 空 id 直接忽略
    seqRef.current[id] = 0;
    void attach(id, kind, payload);
  }, [attach]);

  /** 兜底恢复：只做「发现还没接管的任务」，正常进度全部走 SSE，不做忙等轮询 */
  const attachRunning = useCallback(async () => {
    if (typeof document !== 'undefined' && document.hidden) return;
    try {
      const list = await fetchJobs('running');
      for (const j of list) {
        if (aliveRef.current[j.id] || seqRef.current[j.id]) continue;
        const r = await fetch(`${API_BASE}/api/jobs/${j.id}`, { cache: 'no-store' });
        if (!r.ok) continue;
        const full = await r.json();
        // 早就该被看门狗收口的僵尸不再接管：否则页面永远挂着一个不会结束的「进行中」
        const age = (Date.now() / 1000) - Number(full.created_at || 0);
        if (Number.isFinite(age) && age > jobBreakMs(j.kind, j.id) / 1000 + 60) {
          seqRef.current[j.id] = -1;   // 标记为已处理，避免每次兜底都重新拉一遍
          continue;
        }
        void attach(j.id, j.kind, full.payload || {});
      }
    } catch { /* 后端暂时不可达：下一拍再试，这里不报错打扰用户 */ }
  }, [attach]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const tick = async () => {
      if (stopped) return;
      await attachRunning();
      // 有任务在跑时 5s 兜底一次，空闲时退到 20s，别把 /api/jobs?status=running 打成心跳风暴
      const busy = Object.values(jobsRef.current).some(j => j.status === 'running');
      const wait = busy ? 5000 : (typeof document !== 'undefined' && document.hidden ? 30000 : 20000);
      timer = setTimeout(tick, wait);
    };
    void tick();
    const onVisible = () => { if (!document.hidden) void attachRunning(); };
    document.addEventListener?.('visibilitychange', onVisible);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
      document.removeEventListener?.('visibilitychange', onVisible);
      Object.keys(aliveRef.current).forEach(k => stop(k));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attachRunning, stop]);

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

  return <Ctx.Provider value={{ jobs, start, adopt, cancel, restoreLatest, runningCount }}>{children}</Ctx.Provider>;
}