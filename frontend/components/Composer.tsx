'use client';

import React, { useRef, useState } from 'react';
import { ModuleConfig, RecCard } from '@/lib/modules';
import { FileMeta, uploadFile } from '@/lib/api';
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
  onAttachedChange: (files: FileMeta[]) => void;
  compact?: boolean;
}

const MODEL_OPTS: { id: 'auto' | 'fast' | 'big'; label: string; desc: string }[] = [
  { id: 'auto', label: '自动', desc: '双模型调度器按任务与推理档位选择' },
  { id: 'fast', label: '轻量模型', desc: 'qwen3:4b · 快，适合抽取/格式化' },
  { id: 'big', label: '深度模型', desc: 'deepseek-r1:7b · 慢，适合复杂推理' },
];

const MAX_ATTACH = 5;

function fmtSize(n: number): string {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;
}

function chipMeta(f: FileMeta): string {
  const parts = [fmtSize(f.size)];
  if (f.pages) parts.push(`共 ${f.pages} 页`);
  else if (f.chunks) parts.push(`${f.chunks} 块`);
  return parts.join(' · ');
}

export default function Composer({
  config, input, setInput, level, setLevel, onSend, streaming,
  recs, onRecClick, onRecRefresh, onRecClose, onNotice,
  attached, onAttachedChange, compact,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const { modelOverride, setModelOverride } = useApp();
  const [modelOpen, setModelOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const modelRef = useRef<HTMLDivElement>(null);

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSend();
    }
  };

  const addAttached = (meta: FileMeta) => {
    if (attached.some(a => a.id === meta.id)) { onNotice('该文件已在附件中。'); return; }
    if (attached.length >= MAX_ATTACH) { onNotice(`最多附加 ${MAX_ATTACH} 个文件。`); return; }
    onAttachedChange([...attached, meta]);
  };

  // 附件只上传登记，正文绝不写入输入框（后端按需检索）
  const onFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (attached.length >= MAX_ATTACH) { onNotice(`最多附加 ${MAX_ATTACH} 个文件。`); return; }
    setAttaching(true);
    try {
      const meta = await uploadFile(file);
      addAttached(meta);
    } catch (err: any) {
      onNotice(err?.message || '上传失败');
    } finally {
      setAttaching(false);
    }
  };

  const removeAttached = (id: string) => onAttachedChange(attached.filter(a => a.id !== id));

  const lastNotice = attached.length ? attached[attached.length - 1].notice : null;

  const moduleChipIcon = config.key === 'polish'
    ? <TextIcon text="Aa" />
    : <Icon name={config.navIcon} size={14} />;
  const currentModel = MODEL_OPTS.find(m => m.id === modelOverride) || MODEL_OPTS[0];

  return (
    <div className="composer-wrap">
      <div className="composer-card">
        <div className="composer-accent" />
        <textarea
          className="composer-input"
          placeholder={config.placeholder}
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          rows={compact ? 2 : 4}
        />
        {attached.length > 0 && (
          <div className="attach-area">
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
            {lastNotice && <div className="attach-notice">{lastNotice}</div>}
          </div>
        )}
        <div className="composer-toolbar">
          <button className="tool-btn" type="button" title="上传文本 / PDF 文件作为附件" disabled={attaching}
                  onClick={() => fileRef.current?.click()}>
            <Icon name="clip" size={16} />
          </button>
          <input ref={fileRef} type="file" accept=".txt,.md,.csv,.json,.tex,.pdf" hidden onChange={onFile} />
          <button className="tool-btn" type="button" title="从文献库选择文件作为附件" disabled={attaching}
                  onClick={() => setPickerOpen(true)}>
            <Icon name="folder" size={16} />
          </button>
          {attaching && <span className="attach-hint">上传附件中……</span>}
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
          <span className="toolbar-spacer" />
          <button className="send-btn" type="button" disabled={streaming || !input.trim()} onClick={onSend} aria-label="发送">
            <Icon name="send" size={18} />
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