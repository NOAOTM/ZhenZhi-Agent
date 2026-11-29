'use client';

import React, { useRef, useState } from 'react';
import { ModuleConfig, RecCard } from '@/lib/modules';
import { API_BASE, FileMeta, extractFile, uploadFile } from '@/lib/api';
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
  compact?: boolean;
}

const MODEL_OPTS: { id: 'auto' | 'fast' | 'big'; label: string; desc: string }[] = [
  { id: 'auto', label: '自动', desc: '双模型调度器按任务与推理档位选择' },
  { id: 'fast', label: '轻量模型', desc: 'qwen3:4b · 快，适合抽取/格式化' },
  { id: 'big', label: '深度模型', desc: 'deepseek-r1:7b · 慢，适合复杂推理' },
];

export default function Composer({
  config, input, setInput, level, setLevel, onSend, streaming,
  recs, onRecClick, onRecRefresh, onRecClose, onNotice, compact,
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

  const appendText = (name: string, text: string) => {
    const capped = text.length > 12000 ? `${text.slice(0, 12000)}\n……（内容过长，已截断至 12000 字）` : text;
    setInput(input ? `${input}\n\n【${name}】\n${capped}` : `【${name}】\n${capped}`);
  };

  const attachMeta = async (f: FileMeta) => {
    setAttaching(true);
    try {
      if (/\.(txt|md|csv|json|tex)$/i.test(f.name)) {
        const r = await fetch(`${API_BASE}/api/files/${f.id}/download`);
        if (!r.ok) throw new Error(`下载失败 (${r.status})`);
        appendText(f.name, await r.text());
      } else if (/\.pdf$/i.test(f.name)) {
        const ex = await extractFile(f.id);
        appendText(f.name, ex.text);
        onNotice(`已解析 ${f.name}（${ex.chars} 字）并附加到输入框。`);
      } else {
        onNotice('图片文件请前往「我的PS」编辑，或「数据图表」使用 CSV；对话附件支持文本与 PDF。');
      }
    } catch (e: any) {
      onNotice(e?.message || '附件解析失败');
    } finally {
      setAttaching(false);
    }
  };

  const onFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (/\.(txt|md|csv|json|tex)$/i.test(file.name)) {
      appendText(file.name, await file.text());
      return;
    }
    setAttaching(true);
    try {
      const meta = await uploadFile(file);
      await attachMeta(meta);
    } catch (err: any) {
      onNotice(err?.message || '上传失败');
    } finally {
      setAttaching(false);
    }
  };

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
        <div className="composer-toolbar">
          <button className="tool-btn" type="button" title="附加文本 / PDF 文件" disabled={attaching}
                  onClick={() => fileRef.current?.click()}>
            <Icon name="clip" size={16} />
          </button>
          <input ref={fileRef} type="file" accept=".txt,.md,.csv,.json,.tex,.pdf" hidden onChange={onFile} />
          <button className="tool-btn" type="button" title="从文献库选择文件" disabled={attaching}
                  onClick={() => setPickerOpen(true)}>
            <Icon name="folder" size={16} />
          </button>
          {attaching && <span className="attach-hint">解析附件中……</span>}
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
      {pickerOpen && <LibraryPicker onPick={f => void attachMeta(f)} onClose={() => setPickerOpen(false)} />}
    </div>
  );
}