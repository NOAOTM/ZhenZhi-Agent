'use client';

import { useState } from 'react';
import { API_BASE } from '@/lib/api';

const TEMPLATES = [
  '文献汇报看板：顶部标题与日期，左侧论文列表，右侧核心结论与图表占位',
  '组会汇报页：本周进展、实验结果卡片、下周计划三栏布局',
  '实验数据看板：关键指标卡、趋势图占位、异常记录表',
];

export default function OpenUIPage() {
  const [prompt, setPrompt] = useState(TEMPLATES[0]);
  const [html, setHtml] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  const generate = async () => {
    setBusy(true); setErr('');
    try {
      const r = await fetch(`${API_BASE}/api/openui/generate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '生成失败');
      setHtml(d.html);
    } catch (e) { setErr(e instanceof Error ? e.message : '生成失败'); }
    setBusy(false);
  };

  const download = () => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([html], { type: 'text/html' }));
    a.download = '界面原型.html'; a.click();
  };

  return (
    <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 12, height: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>界面生成 · OpenUI</h2>
        <p style={{ margin: '6px 0 0', opacity: 0.75 }}>
          一句话描述想要的组会汇报页 / 数据看板原型，实时渲染，可导出 HTML 代码。
        </p>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {TEMPLATES.map(t => (
          <button key={t} type="button" onClick={() => setPrompt(t)}
            style={{ padding: '6px 10px', borderRadius: 999, cursor: 'pointer' }}>
            {t.split('：')[0]}
          </button>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8 }}>
        <input value={prompt} onChange={e => setPrompt(e.target.value)}
          style={{ flex: 1, padding: 10, borderRadius: 8 }} placeholder="描述你想要的界面…" />
        <button type="button" onClick={generate} disabled={busy}
          style={{ padding: '10px 18px', borderRadius: 8, cursor: 'pointer' }}>
          {busy ? '生成中…' : '生成界面'}
        </button>
        {html && <button type="button" onClick={download}
          style={{ padding: '10px 18px', borderRadius: 8, cursor: 'pointer' }}>导出 HTML</button>}
      </div>
      {err && <div role="alert" style={{ padding: 12, border: '1px solid #d97706', borderRadius: 8 }}>{err}</div>}
      {html
        ? <iframe title="界面预览" sandbox="" srcDoc={html}
            style={{ flex: 1, minHeight: 560, width: '100%', border: '1px solid #ddd', borderRadius: 12 }} />
        : <p style={{ opacity: 0.7 }}>输入描述后点「生成界面」，预览会显示在这里。</p>}
    </div>
  );
}
