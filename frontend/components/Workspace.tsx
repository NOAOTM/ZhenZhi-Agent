'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { ApiError, ChatMessage, FileMeta, fetchAdvancedResearchResult, fetchConversation, listAdvancedResearch, sanitizeFileMessage, startAdvancedResearch } from '@/lib/api';
import { ModuleConfig } from '@/lib/modules';
import ChatView from './ChatView';
import Composer from './Composer';
import ResearchReport from './ResearchReport';
import TaskProgressPanel from './TaskProgressPanel';
import { Icon } from './Icons';
import { useApp } from './Shell';
import { useJobs } from './Jobs';
import type { AdvancedResearchResult } from '@/lib/api';

/** 深度分析的用户气泡与后端写进会话历史的占位行保持一致 */
const RESEARCH_PREFIX = '🔬 深度联网文献分析：';

export default function Workspace({ config }: { config: ModuleConfig }) {
  const searchParams = useSearchParams();
  const router = useRouter();
  const cParam = searchParams.get('c');
  const { newChatSignal, bumpConv, setActiveConvId, setModuleConv, modelOverride } = useApp();
  const { jobs, start, adopt, cancel } = useJobs();

  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [convId, setConvId] = useState<string | null>(null);
  const [pending, setPending] = useState<{ jobId: string; userText: string; fileIds?: string[] } | null>(null);
  /** 任务结束后仍保留进度面板，直到用户发下一条消息或切走会话 */
  const [finishedJobId, setFinishedJobId] = useState<string | null>(null);
  const [deepMode, setDeepMode] = useState(false);
  const [researchResult, setResearchResult] = useState<AdvancedResearchResult | null>(null);
  const [input, setInput] = useState('');
  const [attached, setAttached] = useState<FileMeta[]>([]);
  const [level, setLevel] = useState('standard');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [recsVisible, setRecsVisible] = useState(true);
  const [recSeed, setRecSeed] = useState(0);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastNewChat = useRef(newChatSignal);
  const skipResume = useRef(false);
  /** 自己 router.replace 写入的会话 id，用于区分「用户导航」与「任务回填 URL」 */
  const selfNav = useRef<string | null>(null);
  /** 每个会话只回查一次深度分析产物，避免来回切会话反复打接口 */
  const researchProbed = useRef<Set<string>>(new Set());


  const showNotice = useCallback((msg: string) => {
    setNotice(msg);
    if (noticeTimer.current) clearTimeout(noticeTimer.current);
    noticeTimer.current = setTimeout(() => setNotice(null), 6000);
  }, []);

  useEffect(() => {
    let alive = true;
    skipResume.current = newChatSignal !== lastNewChat.current;
    lastNewChat.current = newChatSignal;
    // 任务回填 ?c= 属于同一次视图，不重建（否则刚完成的面板会被立刻卸载）
    if (!skipResume.current && cParam && selfNav.current === cParam) {
      selfNav.current = null;
      return () => { alive = false; };
    }
    selfNav.current = null;
    setPending(null);
    setFinishedJobId(null);
    setAttached([]);
    setError(null);
    setResearchResult(null);
    if (cParam) {
      fetchConversation(cParam)
        .then(conv => {
          if (!alive) return;
          setHistory(conv.messages);
          setConvId(conv.id);
          setActiveConvId(conv.id);
          setModuleConv(config.key, conv.id);
        })
        .catch(() => {
          if (!alive) return;
          setHistory([]);
          setConvId(null);
          setActiveConvId(null);
        });
    } else {
      setHistory([]);
      setConvId(null);
      setActiveConvId(null);
      setModuleConv(config.key, null);
    }
    return () => { alive = false; };
  }, [cParam, newChatSignal, config.key, setActiveConvId, setModuleConv]);

  const pendingJob = pending ? jobs[pending.jobId] : undefined;
  const panelJob = pendingJob || (finishedJobId ? jobs[finishedJobId] : undefined);

  useEffect(() => {
    if (pending || skipResume.current) return;
    const running = Object.values(jobs).filter(j => {
      if (j.status !== 'running') return false;
      // research 任务的 payload 没有 module 字段，它固定归属 agent 板块
      return j.kind === 'research' ? config.key === 'agent' : j.payload.module === config.key;
    });
    const match = running.find(j => j.conversationId && j.conversationId === convId)
      || (!convId ? running[running.length - 1] : undefined);
    if (match) setPending({ jobId: match.id, userText: (match.payload.message as string)
      || `${RESEARCH_PREFIX}${(match.payload.query as string) || ''}` });
  }, [jobs, pending, convId, config.key, cParam, newChatSignal]);

  /** 刷新页面/从历史打开会话：找回这段对话对应的深度分析报告 */
  useEffect(() => {
    if (config.key !== 'agent' || !convId || pending || finishedJobId) return;
    if (researchProbed.current.has(convId)) return;
    researchProbed.current.add(convId);
    void listAdvancedResearch(convId).then(list => {
      const hit = list.find(i => i.has_result) || list.find(i => i.status === 'running');
      if (!hit) return;
      adopt(hit.task_id, 'research', { query: hit.query, conversation_id: convId });
      if (hit.status === 'running') {
        setPending({ jobId: hit.task_id, userText: `${RESEARCH_PREFIX}${hit.query}` });
        return;
      }
      setFinishedJobId(hit.task_id);
      void fetchAdvancedResearchResult(hit.task_id)
        .then(r => setResearchResult(r))
        .catch(() => setResearchResult(null));
    }).catch(() => {});
  }, [convId, config.key, pending, finishedJobId, adopt]);

  useEffect(() => {
    if (!panelJob) return;
    if (panelJob.conversationId && panelJob.conversationId !== convId) {
      setConvId(panelJob.conversationId);
      setActiveConvId(panelJob.conversationId);
      setModuleConv(config.key, panelJob.conversationId);
      selfNav.current = panelJob.conversationId;
      router.replace(`${config.path}?c=${panelJob.conversationId}`);
    }
  }, [panelJob, convId, config.key, config.path, router, setActiveConvId, setModuleConv]);

  /**
   * 终态收口：done / cancelled 清掉 pending 让位给下一条消息；
   * timeout 与 error 一样保留 pending，失败卡片才能一直挂着「重试」「缩短文献后重试」。
   */
  useEffect(() => {
    if (!pendingJob || !pending) return;
    const st = pendingJob.status;
    if (st !== 'done' && st !== 'cancelled' && st !== 'timeout') return;
    const cid = pendingJob.conversationId;
    if (st === 'cancelled') showNotice('任务已取消。');
    if (st === 'timeout') showNotice('任务超时，后端已自动收口，可点击「重试」或「缩短文献后重试」。');
    setFinishedJobId(pending.jobId);
    if (pendingJob.kind === 'research') {
      void fetchAdvancedResearchResult(pending.jobId)
        .then(r => setResearchResult(r))
        .catch(() => setResearchResult(null));
    }
    if (st === 'timeout') {
      bumpConv();
      return;
    }
    if (cid) {
      fetchConversation(cid).then(conv => {
        setHistory(conv.messages);
        setPending(null);
      }).catch(() => setPending(null));
    } else {
      setPending(null);
    }
    bumpConv();
  }, [pendingJob, pending, showNotice, bumpConv]);

  /** 失败时后端仍会把已完成的中间产物落库，这里取回来好让用户看到部分结果 */
  useEffect(() => {
    if (!pendingJob || pendingJob.kind !== 'research' || pendingJob.status !== 'error') return;
    if (researchResult) return;
    void fetchAdvancedResearchResult(pendingJob.id)
      .then(r => { if (r.markdown || r.sources?.length || r.error) setResearchResult(r); })
      .catch(() => {});
  }, [pendingJob, researchResult]);

  const send = useCallback(async () => {
    const raw = input.trim();
    if (!raw || pendingJob?.status === 'running') return;
    setInput('');
    setError(null);
    const fileIds = attached.map(f => f.id);
    const text = sanitizeFileMessage(raw, fileIds);
    const override = modelOverride === 'auto' ? null : modelOverride;
    try {
      if (deepMode && config.key === 'agent') {
        // 走 /api/advanced-research（提示词约定的入口），再把返回的 task_id 交给 SSE 跟踪
        const r = await startAdvancedResearch(text, {
          fileIds, level, modelOverride: override, conversationId: convId,
        });
        setAttached([]);
        setResearchResult(null);
        setFinishedJobId(null);
        setPending({ jobId: r.task_id, userText: `${RESEARCH_PREFIX}${text}`, fileIds });
        adopt(r.task_id, 'research', {
          query: text, file_ids: fileIds, level, model_override: override, conversation_id: convId,
        });
        return;
      }
      const id = await start('chat', {
        module: config.key,
        message: text,
        conversation_id: convId,
        reasoning_level: level,
        model_override: override,
        file_ids: fileIds,
      });
      setAttached([]);
      setFinishedJobId(null);
      setResearchResult(null);
      setPending({ jobId: id, userText: text, fileIds });
    } catch (e: any) {
      setError(e instanceof ApiError ? `${e.message}（${e.hint}）`
        : '无法提交任务：请确认后端已启动（本机 scripts\\start.bat，服务器 docker compose up -d）。');
    }
  }, [input, pendingJob, attached, config.key, convId, level, modelOverride, deepMode, start, adopt]);

  /** shorter=true：超时后的「缩短文献后重试」——去掉附件并降到轻量推理，别再撞同一堵墙 */
  const retry = useCallback(async (shorter = false) => {
    if (!pending) return;
    const text = pending.userText;
    setError(null);
    const isResearch = jobs[pending.jobId]?.kind === 'research'
      || text.startsWith(RESEARCH_PREFIX);
    const query = isResearch ? text.replace(RESEARCH_PREFIX, '') : text;
    const override = modelOverride === 'auto' ? null : modelOverride;
    const fileIds = shorter ? [] : (pending.fileIds || []);
    const useLevel = shorter ? 'light' : level;
    try {
      if (isResearch) {
        const r = await startAdvancedResearch(query, {
          fileIds, level: useLevel, modelOverride: override, conversationId: convId,
        });
        setResearchResult(null);
        setPending({ jobId: r.task_id, userText: `${RESEARCH_PREFIX}${query}`, fileIds });
        adopt(r.task_id, 'research', {
          query, file_ids: fileIds, level: useLevel, model_override: override, conversation_id: convId,
        });
        return;
      }
      const id = await start('chat', {
        module: config.key,
        message: text,
        conversation_id: convId,
        reasoning_level: useLevel,
        model_override: modelOverride === 'auto' ? null : modelOverride,
        file_ids: fileIds,
      });
      setPending({ jobId: id, userText: text, fileIds });
    } catch (e: any) {
      setError(e instanceof ApiError ? `重试失败：${e.message}（${e.hint}）` : '重试失败：后端不可达');
    }
  }, [pending, jobs, config.key, convId, level, modelOverride, start, adopt]);

  const messages = useMemo<ChatMessage[]>(() => {
    if (!pending || !pendingJob) return history;
    return [
      ...history,
      { role: 'user', content: pending.userText },
      {
        role: 'assistant',
        content: pendingJob.content,
        reasoning: pendingJob.reasoning,
        model: pendingJob.model,
        status: pendingJob.status === 'error' ? 'error' : pendingJob.llmStatus || 'ok',
      },
    ];
  }, [history, pending, pendingJob]);

  const streaming = pendingJob?.status === 'running';
  const liveNotice = pendingJob?.notices[pendingJob.notices.length - 1] || notice;
  const liveError = pendingJob?.status === 'error' ? pendingJob.error : error;

  const recs = recsVisible
    ? [...config.recs.slice(recSeed % config.recs.length), ...config.recs.slice(0, recSeed % config.recs.length)]
    : null;

  const onRecClick = (prompt: string) => setInput(prompt);

  const composer = (compact: boolean) => (
    <Composer
      config={config}
      input={input}
      setInput={setInput}
      level={level}
      setLevel={setLevel}
      onSend={send}
      streaming={!!streaming}
      recs={compact ? null : recs}
      onRecClick={onRecClick}
      onRecRefresh={() => setRecSeed(s => s + 1)}
      onRecClose={() => setRecsVisible(false)}
      onNotice={showNotice}
      attached={attached}
      onAttachedChange={setAttached}
      compact={compact}
      deepMode={deepMode}
      onDeepModeChange={config.key === 'agent' ? setDeepMode : undefined}
    />
  );

  const empty = messages.length === 0;

  return (
    <>
      {empty ? (
        <div className="home">
          <span className="badge-pill"><Icon name="sparkle" size={14} /> {config.badge}</span>
          <h1 className="hero-title">{config.hero}</h1>
          {liveNotice && <div className="chat-notice" style={{ marginBottom: 'var(--space-3)' }}>{liveNotice}</div>}
          {liveError && <div className="chat-error" style={{ marginBottom: 'var(--space-3)' }}>{liveError}</div>}
          {composer(false)}
          <div className="hint">
            {deepMode
              ? '深度联网分析：联网检索 → 文献要点 → 深度分析 → 逻辑图 → 导出 PDF，全程约 1~3 分钟，切换板块不会中断'
              : 'Enter 发送 · Shift+Enter 换行 · 切换板块任务不中断'}
          </div>
          <div className="quick-chips">
            {config.chips.map(c => (
              <button key={c.label} className="quick-chip" type="button" onClick={() => onRecClick(c.prompt)}>
                <Icon name={c.icon} size={14} /> {c.label}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <>
          <ChatView messages={messages} streaming={!!streaming}
                    reportLive={panelJob?.kind === 'research'} />
          {liveNotice && <div className="chat-notice" style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>{liveNotice}</div>}
          {liveError && (
            <div className="chat-error" style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>
              {liveError}
              {pending && <button className="btn-secondary" type="button" onClick={() => void retry()}>重试</button>}
            </div>
          )}
          {streaming && pending && (
            <div className="chat-notice" style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>
              任务运行中，切换板块不会中断。
            </div>
          )}
          {panelJob && panelJob.kind === 'research' && (
            <div style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>
              <ResearchReport
                result={researchResult}
                artifacts={panelJob.artifacts}
                running={panelJob.status === 'running'}
                error={panelJob.status === 'error' || panelJob.status === 'timeout'
                  ? (panelJob.error || researchResult?.error || '') : null}
              />
            </div>
          )}
          {panelJob && (
            <div style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>
              <TaskProgressPanel
                job={panelJob}
                onCancel={pending ? () => void cancel(pending.jobId) : undefined}
                onRetry={pending ? () => void retry() : undefined}
                onRetryShorter={pending ? () => void retry(true) : undefined}
                artifactNames={panelJob.artifacts.map(a => ({ name: a.name, url: a.url }))}
              />
            </div>
          )}
          <div className="chat-composer">{composer(true)}</div>
        </>
      )}
    </>
  );
}