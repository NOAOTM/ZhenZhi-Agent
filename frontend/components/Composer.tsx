'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ModuleConfig, RecCard } from '@/lib/modules';
import { ApiError, FileMeta, uploadFile } from '@/lib/api';
import { Icon, TextIcon } from './Icons';
import ReasoningDropdown from './ReasoningDropdown';
import Pop from './Pop';
import { LibraryPicker } from './Modals';
import { useApp } from './Shell';

interface Props {
  config: ModuleConfig;
  input: string;
  setInput: (v: string) => void;
  level: string;
  setLevel: (v: string) => void;
  onSend: () => void;
  streaming: boolean;
  recs: RecCard[] | null;
  onRecClick: (prompt: string) => void;
  onRecRefresh: () => void;
  onRecClose: () => void;
  onNotice: (msg: string) => void;
  /** 已上传的附件元信息（正文不进前端消息，发送时由上层取 file_ids） */
  attached: FileMeta[];
  onAttachedChange: (updater: FileMeta[] | ((prev: FileMeta[]) => FileMeta[])) => void;
  compact?: boolean;
  /** 模块十：深度联网文献分析开关（仅 agent 板块展示） */
  deepMode?: boolean;
  onDeepModeChange?: (v: boolean) => void;
}

const MODEL_OPTS: { id: 'auto' | 'fast' | 'big'; label: string; desc: string }[] = [
  { id: 'auto', label: '自动', desc: '双模型调度器按任务与推理档位选择' },
  { id: 'fast', label: '轻量模型', desc: 'qwen3:4b · 快，适合抽取/格式化' },
  { id: 'big', label: '深度模型', desc: 'deepseek-r1:7b · 慢，适合复杂推理' },
];

const MAX_ATTACH = 5;
/** 一次点 10 个文件也要能并行推进，但不如全部并发：索引在服务端是 CPU 活 */
const CONCURRENCY = 2;

interface UpTask {
  key: string;
  file: File;
  name: string;
  size: number;
  sent: number;
  status: 'queued' | 'uploading' | 'failed';
  error?: string;
  hint?: string;
}

function fmtSize(n: number): string {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;
}

function chipMeta(f: FileMeta): string {
  const parts = [fmtSize(f.size)];
  if (f.ext === 'pdf' && f.pages) parts.push(`共 ${f.pages} 页`);
  else if (f.chunks) parts.push(`共 ${f.chunks} 段`);
  else if (f.pages) parts.push(`共 ${f.pages} 页`);
  return parts.join(' · ');
}

export default function Composer({
  config, input, setInput, level, setLevel, onSend, streaming,
  recs, onRecClick, onRecRefresh, onRecClose, onNotice,
  attached, onAttachedChange, compact, deepMode, onDeepModeChange,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const { modelOverride, setModelOverride, health } = useApp();
  const [modelOpen, setModelOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [uploads, setUploads] = useState<UpTask[]>([]);
  const [chipsOpen, setChipsOpen] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [, setTick] = useState(0);
  const modelRef = useRef<HTMLDivElement>(null);

  const attachedRef = useRef(attached);
  attachedRef.current = attached;
  const controllers = useRef(new Map<string, AbortController>());
  const started = useRef(new Set<string>());
  const inFlight = useRef(0);

  const maxBytes = (health?.config?.max_upload_mb ?? 5 * 1024) * 1024 * 1024;
  const busy = uploads.length > 0;

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSend();
    }
  };

  const addAttached = useCallback((meta: FileMeta) => {
    const cur = attachedRef.current;
    if (cur.some(a => a.id === meta.id)) { onNotice('该文件已在附件中。'); return; }
    if (cur.length >= MAX_ATTACH) { onNotice(`最多附加 ${MAX_ATTACH} 个文件，请先移除部分附件。`); return; }
    // 函数式更新：连点多个「移除」或并发上传完成时不会互相覆盖
    onAttachedChange(prev => (prev.some(a => a.id === meta.id) || prev.length >= MAX_ATTACH
      ? prev : [...prev, meta]));
  }, [onAttachedChange, onNotice]);

  const removeAttached = (id: string) => onAttachedChange(prev => prev.filter(a => a.id !== id));

  const patch = (key: string, fn: (u: UpTask) => UpTask) =>
    setUploads(prev => prev.map(u => (u.key === key ? fn(u) : u)));

  const drop = (key: string) => {
    setUploads(prev => prev.filter(u => u.key !== key));
    started.current.delete(key);
  };

  const enqueue = (files: File[]) => {
    const room = MAX_ATTACH - attachedRef.current.length - uploads.length;
    if (room <= 0) { onNotice(`最多附加 ${MAX_ATTACH} 个文件，请先移除部分附件。`); return; }
    if (files.length > room) {
      onNotice(`附件上限 ${MAX_ATTACH} 个，本次只添加前 ${room} 个，已忽略 ${files.length - room} 个。`);
    }
    const picked: UpTask[] = [];
    let skipped = 0;
    for (const file of files.slice(0, room)) {
      if (file.size > maxBytes) {
        onNotice(`「${file.name}」${fmtSize(file.size)} 超过上限 ${fmtSize(maxBytes)}，已跳过。`);
        skipped += 1;
        continue;
      }
      if (file.size === 0) {
        onNotice(`「${file.name}」是空文件，已跳过。`);
        skipped += 1;
        continue;
      }
      if (attachedRef.current.some(a => a.name === file.name && a.size === file.size)) { skipped += 1; continue; }
      picked.push({
        key: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
        file, name: file.name, size: file.size, sent: 0, status: 'queued',
      });
    }
    if (!picked.length) {
      onNotice(skipped ? '没有可上传的新文件（超过大小上限、空文件或已添加）。' : '没有选择文件。');
      return;
    }
    if (skipped) onNotice(`已跳过 ${skipped} 个文件（超过 ${fmtSize(maxBytes)}、空文件或已在附件中）。`);
    setUploads(prev => [...prev, ...picked]);
  };

  const onFiles = (e: React.ChangeEvent<HTMLInputElement>) => {
    const list = Array.from(e.target.files || []);
    e.target.value = '';
    if (list.length) enqueue(list);
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragging(false);
    const list = Array.from(e.dataTransfer?.files || []);
    if (list.length) enqueue(list);
  };

  // 队列泵：每有空位就启动下一个排队文件；某个结束后 setTick 再驱动下一轮
  useEffect(() => {
    if (inFlight.current >= CONCURRENCY) return;
    const next = uploads.find(u => u.status === 'queued' && !started.current.has(u.key));
    if (!next) return;
    started.current.add(next.key);
    const ac = new AbortController();
    controllers.current.set(next.key, ac);
    inFlight.current += 1;
    patch(next.key, u => ({ ...u, status: 'uploading', sent: 0, error: undefined, hint: undefined }));
    uploadFile(next.file, {
      signal: ac.signal,
      onProgress: (sent, total) => patch(next.key, u => ({ ...u, sent, size: total || u.size })),
    }).then(meta => {
      addAttached(meta);
      drop(next.key);
    }).catch(err => {
      if (err instanceof ApiError && err.kind === 'canceled') {
        started.current.delete(next.key);
        setUploads(prev => prev.filter(u => u.key !== next.key));
        return;
      }
      patch(next.key, u => ({
        ...u, status: 'failed',
        error: (err as Error)?.message || '上传失败',
        hint: err instanceof ApiError ? err.hint : '',
      }));
    }).finally(() => {
      inFlight.current -= 1;
      controllers.current.delete(next.key);
      setTick(t => t + 1);
    });
  }, [uploads, addAttached]);

  const cancelUpload = (key: string) => controllers.current.get(key)?.abort();

  const retryUpload = (key: string) => {
    started.current.delete(key);
    patch(key, u => ({ ...u, status: 'queued', sent: 0, error: undefined, hint: undefined }));
    setTick(t => t + 1);
  };

  useEffect(() => () => {
    controllers.current.forEach(ac => ac.abort());
    controllers.current.clear();
  }, []);

  const lastNotice = attached.length ? attached[attached.length - 1].notice : null;
  const pending = uploads.length;

  const moduleChipIcon = config.key === 'polish'
    ? <TextIcon text="Aa" />
    : <Icon name={config.navIcon} size={14} />;
  const currentModel = MODEL_OPTS.find(m => m.id === modelOverride) || MODEL_OPTS[0];

  return (
    <div className="composer-wrap">
      <div className={`composer-card ${dragging ? 'is-drag' : ''}`}
           onDragOver={e => { e.preventDefault(); setDragging(true); }}
           onDragLeave={() => setDragging(false)}
           onDrop={onDrop}>
        <div className="composer-accent" />
        <div className="attach-area">
          {attached.length > 0 && (
            <>
              <div className="attach-head">
                <button className="attach-toggle" type="button"
                        onClick={() => setChipsOpen(v => !v)} aria-expanded={chipsOpen}>
                  <Icon name="chevron" size={12} /> 附件 {attached.length} · 正文不入对话
                </button>
                <span className="attach-sum">
                  {attached.map(f => f.name).join('、')}
                </span>
                <button className="attach-clear" type="button" onClick={() => onAttachedChange([])}>
                  全部移除
                </button>
              </div>
              {chipsOpen && (
                <div className="attach-chips">
                  {attached.map(f => (
                    <span key={f.id} className={`attach-chip ${f.index_status === 'error' ? 'is-error' : ''}`}>
                      <Icon name="clip" size={12} />
                      <span className="attach-chip-name" title={f.name}>{f.name}</span>
                      <span className="attach-chip-meta">{chipMeta(f)}</span>
                      <button className="attach-chip-x" type="button" aria-label={`移除 ${f.name}`}
                              onClick={() => removeAttached(f.id)}>
                        <Icon name="close" size={12} />
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </>
          )}
          {uploads.map(u => {
            const pct = u.size ? Math.min(100, Math.round(u.sent / u.size * 100)) : 0;
            return (
              <div key={u.key} className={`up-row up-${u.status}`}>
                <div className="up-line">
                  <Icon name="clip" size={12} />
                  <span className="up-name" title={u.name}>{u.name}</span>
                  <span className="up-size">{fmtSize(u.size)}</span>
                  <span className="up-bar"><i style={{ width: `${u.status === 'failed' ? 100 : pct}%` }} /></span>
                  <span className="up-state">
                    {u.status === 'queued' ? '排队中'
                      : u.status === 'failed' ? '上传失败' : `已上传 ${pct}%`}
                  </span>
                  {u.status === 'uploading' && (
                    <button className="up-act" type="button" onClick={() => cancelUpload(u.key)}>取消</button>
                  )}
                  {u.status === 'failed' && (
                    <>
                      <button className="up-act" type="button" onClick={() => retryUpload(u.key)}>重试</button>
                      <button className="up-act is-quiet" type="button" onClick={() => drop(u.key)}>移除</button>
                    </>
                  )}
                </div>
                {u.status === 'failed' && (
                  <div className="up-err">{u.error}{u.hint ? ` ${u.hint}` : ''}</div>
                )}
              </div>
            );
          })}
          {lastNotice && <div className="attach-notice">{lastNotice}</div>}
          {/* 能不能解析由后端判定，这里不预告类型限制，只说明判定口径 */}
          <div className="attach-notice">支持选择任意文件，服务端处理能力以实际上传结果为准。</div>
        </div>
        <textarea
          className="composer-input"
          placeholder={config.placeholder}
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          rows={compact ? 2 : 4}
        />
        {dragging && <div className="drop-hint">松开即添加为附件（仅上传，不写入正文）</div>}
        <div className="composer-toolbar">
          <button className="tool-btn" type="button" title="选择任意文件作为附件（可多选）"
                  onClick={() => fileRef.current?.click()}>
            <Icon name="clip" size={16} />
          </button>
          <input ref={fileRef} type="file" multiple hidden onChange={onFiles} />
          <button className="tool-btn" type="button" title="从文献库选择文件作为附件"
                  onClick={() => setPickerOpen(true)}>
            <Icon name="folder" size={16} />
          </button>
          {pending > 0 && <span className="attach-hint">上传中 {pending} 个……</span>}
          {attached.length > 0 && (
            <button className="chip file-chip" type="button" onClick={() => setChipsOpen(v => !v)}
                    title="点击折叠/展开附件列表">
              <Icon name="clip" size={14} /> 文件 {attached.length}
            </button>
          )}
          <span className="chip module-chip">{moduleChipIcon} {config.key === 'figure' ? 'Nature Figure' : config.key === 'polish' ? 'Nature Polishing' : config.navLabel}</span>
          <div className="pop-anchor" ref={modelRef}>
            <button className="chip" type="button" onClick={() => setModelOpen(o => !o)}>
              <Icon name="sparkle" size={14} /> 模型 · {currentModel.label} <Icon name="chevron" size={12} />
            </button>
            <Pop anchorRef={modelRef} open={modelOpen} onClose={() => setModelOpen(false)}>
              <div className="reason-title"><Icon name="sparkle" size={16} /> 选择模型策略</div>
              <div className="reason-grid">
                {MODEL_OPTS.map(m => (
                  <button
                    key={m.id}
                    type="button"
                    className={`reason-opt ${m.id === modelOverride ? 'selected' : ''}`}
                    onClick={() => { setModelOverride(m.id); setModelOpen(false); }}
                  >
                    <div className="reason-label">{m.label}</div>
                    <div className="reason-desc">{m.desc}</div>
                    {m.id === modelOverride && <span className="reason-check"><Icon name="check" size={14} /></span>}
                  </button>
                ))}
              </div>
            </Pop>
          </div>
          <ReasoningDropdown level={level} onChange={setLevel} />
          {config.key === 'agent' && onDeepModeChange && (
            <button
              type="button"
              className={`chip deep-chip ${deepMode ? 'is-on' : ''}`}
              aria-pressed={!!deepMode}
              disabled={streaming}
              title={deepMode
                ? '已开启：本次提问走「联网检索 → 文献要点 → 深度分析 → 逻辑图 → PDF 导出」，耗时数分钟'
                : '开启后按文献分析流程生成结构化报告，可导出 PDF（需后端配置 TAVILY_API_KEY）'}
              onClick={() => onDeepModeChange(!deepMode)}
            >
              <Icon name="search" size={14} /> 深度联网分析
            </button>
          )}
          <span className="toolbar-spacer" />
          <button className="send-btn" type="button" disabled={streaming || !input.trim()}
                  onClick={onSend} aria-label={deepMode ? '开始深度分析' : '发送'}>
            <Icon name={deepMode ? 'sparkle' : 'send'} size={18} />
          </button>
        </div>
        {recs && (
          <div className="recs-panel">
            <div className="recs-head">
              <span className="recs-title">为你推荐</span>
              <span className="recs-actions">
                <button className="icon-btn" type="button" onClick={onRecRefresh} aria-label="换一批">
                  <Icon name="refresh" size={14} />
                </button>
                <button className="icon-btn" type="button" onClick={onRecClose} aria-label="关闭推荐">
                  <Icon name="close" size={14} />
                </button>
              </span>
            </div>
            <div className="recs-grid">
              {recs.map(r => (
                <button key={r.title} className="rec-card" type="button" onClick={() => onRecClick(r.prompt)}>
                  <span className="rec-icon"><Icon name={r.icon} size={16} /></span>
                  <span className="rec-title">{r.title}</span>
                  <span className="rec-desc">{r.desc}</span>
                  <span className="rec-arrow"><Icon name="arrow" size={14} /></span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
      {pickerOpen && <LibraryPicker onPick={addAttached} onClose={() => setPickerOpen(false)} />}
    </div>
  );
}
