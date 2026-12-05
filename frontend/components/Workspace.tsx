'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { ApiError, ChatMessage, FileMeta, fetchConversation, sanitizeFileMessage } from '@/lib/api';
import { ModuleConfig } from '@/lib/modules';
import ChatView from './ChatView';
import Composer from './Composer';
import TaskProgressPanel from './TaskProgressPanel';
import { Icon } from './Icons';
import { useApp } from './Shell';
import { useJobs } from './Jobs';

export default function Workspace({ config }: { config: ModuleConfig }) {
  const searchParams = useSearchParams();
  const router = useRouter();
  const cParam = searchParams.get('c');
  const { newChatSignal, bumpConv, setActiveConvId, setModuleConv, modelOverride } = useApp();
  const { jobs, start, cancel } = useJobs();

  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [convId, setConvId] = useState<string | null>(null);
  const [pending, setPending] = useState<{ jobId: string; userText: string; fileIds?: string[] } | null>(null);
  /** 任务结束后仍保留进度面板，直到用户发下一条消息或切走会话 */
  const [finishedJobId, setFinishedJobId] = useState<string | null>(null);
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
    const running = Object.values(jobs).filter(j =>
      j.kind === 'chat' && j.status === 'running' && j.payload.module === config.key);
    const match = running.find(j => j.conversationId && j.conversationId === convId)
      || (!convId ? running[running.length - 1] : undefined);
    if (match) setPending({ jobId: match.id, userText: (match.payload.message as string) || '' });
  }, [jobs, pending, convId, config.key, cParam, newChatSignal]);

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

  useEffect(() => {
    if (!pendingJob || !pending) return;
    if (pendingJob.status === 'done' || pendingJob.status === 'cancelled') {
      const cid = pendingJob.conversationId;
      if (pendingJob.status === 'cancelled') showNotice('任务已取消。');
      setFinishedJobId(pending.jobId);
      if (cid) {
        fetchConversation(cid).then(conv => {
          setHistory(conv.messages);
          setPending(null);
        }).catch(() => setPending(null));
      } else {
        setPending(null);
      }
      bumpConv();
    }
  }, [pendingJob, pending, showNotice, bumpConv]);

  const send = useCallback(async () => {
    const raw = input.trim();
    if (!raw || pendingJob?.status === 'running') return;
    setInput('');
    setError(null);
    const fileIds = attached.map(f => f.id);
    const text = sanitizeFileMessage(raw, fileIds);
    try {
      const id = await start('chat', {
        module: config.key,
        message: text,
        conversation_id: convId,
        reasoning_level: level,
        model_override: modelOverride === 'auto' ? null : modelOverride,
        file_ids: fileIds,
      });
      setAttached([]);
      setFinishedJobId(null);
      setPending({ jobId: id, userText: text, fileIds });
    } catch (e: any) {
      setError(e instanceof ApiError ? `${e.message}（${e.hint}）`
        : '无法提交任务：请确认后端已启动（本机 scripts\\start.bat，服务器 docker compose up -d）。');
    }
  }, [input, pendingJob, attached, config.key, convId, level, modelOverride, start]);

  const retry = useCallback(async () => {
    if (!pending) return;
    const text = pending.userText;
    setError(null);
    try {
      const id = await start('chat', {
        module: config.key,
        message: text,
        conversation_id: convId,
        reasoning_level: level,
        model_override: modelOverride === 'auto' ? null : modelOverride,
        file_ids: pending.fileIds || [],
      });
      setPending({ jobId: id, userText: text, fileIds: pending.fileIds });
    } catch (e: any) {
      setError(e instanceof ApiError ? `重试失败：${e.message}（${e.hint}）` : '重试失败：后端不可达');
    }
  }, [pending, config.key, convId, level, modelOverride, start]);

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
          <div className="hint">Enter 发送 · Shift+Enter 换行 · 切换板块任务不中断</div>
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
          <ChatView messages={messages} streaming={!!streaming} />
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
          {panelJob && (
            <div style={{ maxWidth: 'var(--composer-max-w)', margin: '0 auto', width: '100%' }}>
              <TaskProgressPanel
                job={panelJob}
                onCancel={pending ? () => void cancel(pending.jobId) : undefined}
                onRetry={pending ? () => void retry() : undefined}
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