'use client';

import React, { useEffect, useState } from 'react';
import { ProfilePanel } from '@/components/EnhancePanels';
import { fetchPrefs, Prefs, savePrefs } from '@/lib/api';
import { Icon } from '@/components/Icons';

const MODES = [
  { id: 'quick', label: '快速回答', desc: '适合定义、整理和轻量分析' },
  { id: 'deep', label: '深度研究', desc: '完整检索、核验和成果整理' },
  { id: 'broad', label: '广度研究', desc: '并行探索多个方向和证据分支' },
] as const;

const LANGS = [
  { id: 'zh', label: '中文' },
  { id: 'en', label: 'English' },
  { id: 'bilingual', label: '中英双语' },
] as const;

const CITATIONS = [
  { id: 'gbt7714', label: 'GB/T 7714' },
  { id: 'apa7', label: 'APA 7' },
  { id: 'nature', label: 'Nature' },
  { id: 'vancouver', label: 'Vancouver' },
] as const;

export default function PrefsPage() {
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState<{ text: string; err?: boolean } | null>(null);

  useEffect(() => {
    fetchPrefs().then(setPrefs).catch(() => setToast({ text: '无法读取偏好，请确认后端已启动', err: true }));
  }, []);

  const update = (patch: Partial<Prefs>) => setPrefs(p => (p ? { ...p, ...patch } : p));

  const onSave = async () => {
    if (!prefs) return;
    setSaving(true);
    setToast(null);
    try {
      const saved = await savePrefs(prefs);
      setPrefs(saved);
      setToast({ text: '已保存' });
      setTimeout(() => setToast(null), 3000);
    } catch (e: any) {
      setToast({ text: e?.message || '保存失败', err: true });
    } finally {
      setSaving(false);
    }
  };

  if (!prefs) {
    return <div className="prefs-page"><div className="prefs-sub">{toast?.text || '加载偏好中……'}</div></div>;
  }

  return (
    <div className="prefs-page"><ProfilePanel />
      <div className="prefs-eyebrow">个人研究空间</div>
      <h1 className="prefs-title">工作台偏好</h1>
      <div className="prefs-sub">这些设置会用于之后创建的研究任务，任务内仍可单独调整。</div>

      <div className="prefs-card">
        <div className="pref-row">
          <div className="pref-info">
            <span className="pref-icon"><Icon name="prefs" size={16} /></span>
            <div>
              <div className="pref-label">研究模式</div>
              <div className="pref-desc">控制默认的研究范围与执行深度</div>
            </div>
          </div>
          <div className="pref-control">
            {MODES.map(m => (
              <button
                key={m.id}
                type="button"
                className={`mode-opt ${prefs.research_mode === m.id ? 'selected' : ''}`}
                onClick={() => update({ research_mode: m.id })}
              >
                <div className="mode-label">{m.label}</div>
                <div className="mode-desc">{m.desc}</div>
                {prefs.research_mode === m.id && <span className="mode-check"><Icon name="check" size={16} /></span>}
              </button>
            ))}
          </div>
        </div>

        <div className="pref-row">
          <div className="pref-info">
            <span className="pref-icon"><Icon name="globe" size={16} /></span>
            <div>
              <div className="pref-label">输出语言</div>
              <div className="pref-desc">选择默认输出语言</div>
            </div>
          </div>
          <div className="pill-group">
            {LANGS.map(l => (
              <button key={l.id} type="button"
                      className={`pill ${prefs.language === l.id ? 'selected' : ''}`}
                      onClick={() => update({ language: l.id })}>
                {l.label}
              </button>
            ))}
          </div>
        </div>

        <div className="pref-row">
          <div className="pref-info">
            <span className="pref-icon"><Icon name="quote" size={16} /></span>
            <div>
              <div className="pref-label">引用格式</div>
              <div className="pref-desc">用于参考文献和引文导出</div>
            </div>
          </div>
          <div className="pill-group">
            {CITATIONS.map(c => (
              <button key={c.id} type="button"
                      className={`pill ${prefs.citation === c.id ? 'selected' : ''}`}
                      onClick={() => update({ citation: c.id })}>
                {c.label}
              </button>
            ))}
          </div>
        </div>

        <div className="pref-row" style={{ borderBottom: 'none' }}>
          <div className="pref-info">
            <span className="pref-icon"><Icon name="eye" size={16} /></span>
            <div>
              <div className="pref-label">过程与来源</div>
              <div className="pref-desc">决定任务中默认展示的信息范围</div>
            </div>
          </div>
          <div className="pref-control">
            <div className="toggle-row">
              <div>
                <div className="toggle-label">展示执行过程</div>
                <div className="toggle-desc">显示检索、核验与产物生成步骤</div>
              </div>
              <button type="button" aria-label="展示执行过程"
                      className={`switch ${prefs.show_process ? 'on' : ''}`}
                      onClick={() => update({ show_process: !prefs.show_process })} />
            </div>
            <div className="toggle-row">
              <div>
                <div className="toggle-label">允许联网检索</div>
                <div className="toggle-desc">在当前模型服务已验证支持时检索公开网页和学术来源；不可用时任务会明确以无联网模式执行</div>
              </div>
              <button type="button" aria-label="允许联网检索"
                      className={`switch ${prefs.allow_web ? 'on' : ''}`}
                      onClick={() => update({ allow_web: !prefs.allow_web })} />
            </div>
          </div>
        </div>

        <div className="prefs-footer" style={{ borderTop: '1px solid var(--color-border)' }}>
          <span className="prefs-note">更改只影响你的个人研究空间</span>
          <span>
            {toast && <span className={`save-toast ${toast.err ? 'err' : ''}`}>{toast.text}</span>}
            <button className="save-btn" type="button" disabled={saving} onClick={onSave}>
              {saving ? '保存中…' : '保存设置'}
            </button>
          </span>
        </div>
      </div>
    </div>
  );
}