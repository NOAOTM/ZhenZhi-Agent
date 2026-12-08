'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError, ChatMessage, FileMeta, fetchConversation, fetchReadingText, fileDownloadUrl,
  fileViewUrl, sanitizeFileMessage,
} from '@/lib/api';
import { useJobs } from '../Jobs';
import ChatView from '../ChatView';
import { Icon } from '../Icons';

/** 划词提问的引用上限：一整页粘进输入框只会让模型抓不住重点 */
const QUOTE_MAX = 600;
/** 一次问到底用 standard 就够；面板是窄气泡，不需要长报告 */
const CHAT_PLACEHOLDER = '就这篇文献提问，例如「式 (3) 里的 γ 是什么」「这段的结论有证据吗」';

const isPdf = (ext: string) => (ext || '').toLowerCase() === 'pdf';

export default function ReadingRoom({ file, onClose }: { file: FileMeta; onClose: () => void }) {
  const { jobs, start, cancel } = useJobs();
  const [pane, setPane] = useState<'source' | 'text'>(isPdf(file.ext) ? 'source' : 'text');
  const [doc, setDoc] = useState<{ text: string; notice: string; truncated: boolean } | null>(null);
  const [docErr, setDocErr] = useState<string | null>(null);
  const [docBusy, setDocBusy] = useState(true);
  const [quote, setQuote] = useState('');
  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [convId, setConvId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [pending, setPending] = useState<{ jobId: string; userText: string } | null>(null);
  const [chatErr, setChatErr] = useState<string | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    let alive = true;
    setDocBusy(true);
    fetchReadingText(file.id)
      .then(r => { if (alive) { setDoc({ text: r.text, notice: r.notice, truncated: r.truncated }); } })
      .catch((e: unknown) => {
        if (!alive) return;
        setDocErr(e instanceof ApiError ? `${e.message}（${e.hint}）` : '正文加载失败');
      })
      .finally(() => { if (alive) setDocBusy(false); });
    return () => { alive = false; };
  }, [file.id]);

  // 覆盖层打开时锁掉背景滚动，关掉时恢复——否则退出后页面会跳到顶部
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = prev;
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  const job = pending ? jobs[pending.jobId] : undefined;
  const streaming = job?.status === 'running';

  // 任务收尾：把这一轮落进历史，并接住后端真正建的会话 id（下一轮才是连续对话）
  useEffect(() => {
    if (!pending || !job) return;
    if (streaming) return;
    const turn: ChatMessage[] = [
      { role: 'user', content: pending.userText },
      { role: 'assistant', content: job.content, reasoning: job.reasoning, model: job.model,
        status: job.status === 'done' ? (job.llmStatus || 'ok') : 'error' },
    ];
    if (job.error && !job.content) turn[1].content = `本次没能回答：${job.error}`;
    setHistory(prev => [...prev, ...turn]);
    if (job.conversationId) setConvId(job.conversationId);
    if (job.status !== 'done') setChatErr(job.error || '任务已结束但没有内容');
    setPending(null);
  }, [pending, job, streaming]);

  const messages = useMemo<ChatMessage[]>(() => {
    if (!pending || !job) return history;
    return [...history, { role: 'user', content: pending.userText },
            { role: 'assistant', content: job.content, reasoning: job.reasoning, model: job.model,
              status: job.llmStatus || 'ok' }];
  }, [history, pending, job]);

  const ask = useCallback(async (raw?: string) => {
    const body = (raw ?? input).trim();
    if (!body || streaming) return;
    const text = quote && !body.includes(quote)
      ? `原文：“${quote.slice(0, QUOTE_MAX)}”\n\n我的问题：${body}`
      : body;
    const send = sanitizeFileMessage(text, [file.id]);
    setInput('');
    setQuote('');
    setChatErr(null);
    try {
      const id = await start('chat', {
        module: 'library', message: send, conversation_id: convId,
        reasoning_level: 'standard', file_ids: [file.id],
      });
      setPending({ jobId: id, userText: send });
    } catch (e: unknown) {
      setChatErr(e instanceof ApiError ? `${e.message}（${e.hint}）` : '无法提交问题：后端不可达');
    }
  }, [input, quote, streaming, convId, file.id, start]);

  /** 划词即提问：选完就把原文挂到右侧并聚焦输入框，等用户补一句想问什么 */
  const onMouseUp = () => {
    const sel = window.getSelection()?.toString().trim() ?? '';
    if (sel.length >= 2) {
      setQuote(sel.slice(0, QUOTE_MAX));
      inputRef.current?.focus();
    }
  };

  const resume = () => {
    if (!convId) return;
    fetchConversation(convId)
      .then(c => setHistory(c.messages))
      .catch(() => setChatErr('历史对话没取回来，继续提问不受影响'));
  };

  return (
    <div className="rr-root" role="dialog" aria-label={`精读 ${file.name}`}>
      <header className="rr-bar">
        <span className="rr-title" title={file.name}>
          <Icon name="book" size={15} />
          <b>{file.name}</b>
          <em>{file.ext.toUpperCase()} · {((file.size / 1024) | 0)} KB</em>
        </span>
        <div className="rr-seg" role="tablist" aria-label="左侧视图">
          {isPdf(file.ext) && (
            <button type="button" role="tab" aria-selected={pane === 'source'}
              className={`rr-seg-btn ${pane === 'source' ? 'active' : ''}`}
              onClick={() => setPane('source')}>PDF 原件</button>
          )}
          <button type="button" role="tab" aria-selected={pane === 'text'}
            className={`rr-seg-btn ${pane === 'text' ? 'active' : ''}`}
            onClick={() => setPane('text')}>可划词正文</button>
          {isPdf(file.ext) && pane === 'text' && (
            <span className="rr-hint">扫描件抽不出正文时看左边原件</span>
          )}
        </div>
        <div className="rr-bar-right">
          <a className="rr-link" href={fileViewUrl(file.id)} target="_blank" rel="noreferrer">
            <Icon name="eye" size={13} /> 新窗口打开
          </a>
          <a className="rr-link" href={fileDownloadUrl(file.id)} download={file.name}>
            <Icon name="arrow" size={13} /> 下载
          </a>
          <button className="rr-close" type="button" onClick={onClose} aria-label="退出精读">
            <Icon name="close" size={15} /> 退出精读
          </button>
        </div>
      </header>

      <div className="rr-body">
        <section className="rr-source">
          {pane === 'source' ? (
            <iframe className="rr-frame" src={fileViewUrl(file.id)} title={`${file.name} 原件`} />
          ) : docBusy ? (
            <div className="rr-blank">正在取回正文……</div>
          ) : docErr ? (
            <div className="rr-blank is-error">{docErr}</div>
          ) : !doc?.text ? (
            <div className="rr-blank">
              {doc?.notice || '这份文件没有可抽取的正文。'}
              {isPdf(file.ext) && (
                <div style={{ marginTop: 10 }}>
                  <button className="rr-seg-btn active" type="button"
                    onClick={() => setPane('source')}>改看 PDF 原件</button>
                </div>
              )}
            </div>
          ) : (
            <>
              {doc.notice && <div className="rr-notice">{doc.notice}</div>}
              <div className="rr-text" onMouseUp={onMouseUp}>{doc.text}</div>
            </>
          )}
        </section>

        <aside className="rr-chat">
          <div className="rr-chat-head">
            <Icon name="bubble" size={14} /> 就这篇提问
            <span className="rr-chat-sub">
              {convId ? `连续对话 · ${history.length / 2} 轮` : '每次提问都带上本篇检索摘录'}
            </span>
            {history.length > 0 && (
              <button className="rr-mini" type="button" onClick={resume}>重新载入历史</button>
            )}
          </div>

          {quote && (
            <div className="rr-quote">
              <span className="rr-quote-text">“{quote}”</span>
              <button className="rr-mini" type="button"
                onClick={() => { setInput(''); setQuote(''); }}>清除引用</button>
            </div>
          )}

          <div className="rr-chat-scroll">
            {messages.length === 0 ? (
              <div className="rr-blank">
                在左边选中一句话就能带着原文提问；也可以直接问整篇的结构、公式、证据强度。
              </div>
            ) : (
              <ChatView messages={messages} streaming={streaming} />
            )}
          </div>

          {chatErr && <div className="rr-err" role="alert">{chatErr}</div>}

          <div className="rr-composer">
            <textarea
              ref={inputRef}
              className="rr-input"
              rows={3}
              placeholder={CHAT_PLACEHOLDER}
              value={input}
              disabled={streaming}
              onChange={e => setInput(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void ask();
                }
              }}
            />
            <div className="rr-composer-row">
              <span className="rr-tip">Enter 发送 · Shift+Enter 换行</span>
              {streaming ? (
                <button className="rr-btn ghost" type="button"
                  onClick={() => pending && void cancel(pending.jobId)}>停止</button>
              ) : (
                <button className="rr-btn" type="button" disabled={!input.trim()}
                  onClick={() => void ask()}><Icon name="send" size={13} /> 提问</button>
              )}
            </div>
          </div>
        </aside>
      </div>
    </div>
  );
}
