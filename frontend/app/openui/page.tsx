'use client';

import { useEffect, useState } from 'react';
import { API_BASE } from '@/lib/api';

interface OpenUIStatus {
  configured: boolean;
  ok: boolean;
  detail?: string;
  status_code?: number;
}

const TEMPLATES = [
  '文献汇报看板：顶部标题与日期，左侧论文列表，右侧核心结论与图表占位',
  '组会汇报页：本周进展、实验结果卡片、下周计划三栏布局',
  '实验数据看板：关键指标卡、趋势图占位、异常记录表',
];

export default function OpenUIPage() {
  const [status, setStatus] = useState<OpenUIStatus | null>(null);
  const [copied, setCopied] = useState('');

  useEffect(() => {
    fetch(`${API_BASE}/api/openui/status`, { cache: 'no-store' })
      .then(r => r.json())
      .then(setStatus)
      .catch(() => setStatus({ configured: false, ok: false, detail: '连不上后端服务' }));
  }, []);

  const copy = async (t: string) => {
    try { await navigator.clipboard.writeText(t); setCopied(t); } catch { setCopied(''); }
  };

  return (
    <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 12, height: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>界面生成 · OpenUI</h2>
        <p style={{ margin: '6px 0 0', opacity: 0.75 }}>
          一句话描述想要的组会汇报页 / 数据看板原型，实时渲染，可导出 React 代码。
        </p>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {TEMPLATES.map(t => (
          <button key={t} type="button" onClick={() => copy(t)}
            style={{ padding: '6px 10px', borderRadius: 999, cursor: 'pointer' }}>
            {copied === t ? '已复制，粘贴到下方输入框' : t.split('：')[0]}
          </button>
        ))}
      </div>
      {status && !status.ok && (
        <div role="alert" style={{ padding: 12, border: '1px solid #d97706', borderRadius: 8 }}>
          {status.detail || 'OpenUI 服务未就绪'}。部署方法见仓库 deploy/openui/README.md。
        </div>
      )}
      {status?.ok && (
        <iframe title="OpenUI 界面生成" src={`${API_BASE}/api/openui/proxy/`}
          style={{ flex: 1, minHeight: 560, width: '100%', border: '1px solid #ddd', borderRadius: 12 }} />
      )}
      {!status && <p>正在检查 OpenUI 服务状态…</p>}
    </div>
  );
}
