'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { JobStep, jobStatusLabel } from '@/lib/api';
import { JobRuntime, useJobs } from './Jobs';
import { Icon } from './Icons';

const KIND_LABELS: Record<string, string> = {
  chat: '对话生成',
  'lit-guide': '文献导读',
  chart: '数据图表',
  'knowledge-front': '知识前沿',
  food: '美食推荐',
  inspiration: '灵感前沿',
};

const DOT: Record<JobStep['status'], string> = {
  pending: 'var(--color-text-faint)',
  running: 'var(--color-settings)',
  done: 'var(--color-primary)',
  error: 'var(--color-danger)',
  skipped: 'var(--color-border-strong)',
};

function fmt(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(Math.round(n));
}

function sec(n: number): string {
  if (!Number.isFinite(n)) return '0';
  return n >= 60 ? `${Math.floor(n / 60)}分${Math.round(n % 60)}秒` : `${n < 10 ? n.toFixed(1) : Math.round(n)}秒`;
}

/**
 * 后台思考的小浮窗：默认缩成一行，可展开看步骤节点图 + 实时推理流，可放大/缩小/拖动。
 * 只读展示，不改任务行为；关闭后同一任务不再自动弹出。
 */
export default function ThinkingWindow() {
  const { jobs } = useJobs();
  const [mode, setMode] = useState<'mini' | 'panel' | 'big'>('mini');
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const dragRef = useRef<{ px: number; py: number; ox: number; oy: number } | null>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const [, setTick] = useState(0);

  const job: JobRuntime | null = useMemo(() => {
    const all = Object.values(jobs).filter(j => !dismissed.has(j.id));
    if (!all.length) return null;
    const running = all.filter(j => j.status === 'running');
    if (running.length) return running[running.length - 1];
    return all.sort((a, b) => (b.endedAt || b.startedAt) - (a.endedAt || a.startedAt))[0] || null;
  }, [jobs, dismissed]);

  const jobId = job?.id || null;
  useEffect(() => {
    if (jobId) setMode('mini');
  }, [jobId]);

  useEffect(() => {
    if (!job || job.status !== 'running') return;
    const t = setInterval(() => setTick(x => x + 1), 1000);
    return () => clearInterval(t);
  }, [job]);

  useEffect(() => {
    const el = streamRef.current;
    if (el && mode !== 'mini') el.scrollTop = el.scrollHeight;
  }, [job?.reasoning, mode, job?.content]);

  if (!job) return null;

  const running = job.status === 'running';
  const steps = job.steps;
  const cur = steps.find(s => s.status === 'running');
  const now = job.endedAt || Date.now();
  const used = Math.max(0, (now - job.startedAt) / 1000);
  const chars = job.content.length + job.reasoning.length;
  const eta = job.progress?.etaSeconds ?? null;
  const pct = running ? (job.progress?.percent ?? 0) : job.status === 'done' ? 100 : job.progress?.percent ?? 0;
  const failed = job.status === 'error' || job.status === 'timeout';
  const statusText = running ? '思考中' : jobStatusLabel(job.status);

  const onPointerDown = (e: React.PointerEvent) => {
    dragRef.current = { px: e.clientX, py: e.clientY, ox: offset.x, oy: offset.y };
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    const x = d.ox + (e.clientX - d.px);
    const y = d.oy + (e.clientY - d.py);
    setOffset({
      x: Math.max(-window.innerWidth + 200, Math.min(40, x)),
      y: Math.max(-window.innerHeight + 160, Math.min(40, y)),
    });
  };
  const onPointerUp = () => { dragRef.current = null; };

  const close = () => setDismissed(prev => new Set(prev).add(job.id));

  return (
    <div className={`tw tw-${mode}`} style={{ transform: `translate(${offset.x}px, ${offset.y}px)` }}>
      <div className="tw-head" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}>
        <span className={`tw-dot tw-${job.status}`} />
        <span className="tw-title">{running ? '深度思考中' : `思考${statusText}`}</span>
        <span className="tw-kind">{KIND_LABELS[job.kind] || job.kind}</span>
        <span className="tw-spacer" />
        <button className="tw-btn" type="button" title={mode === 'mini' ? '展开思考窗口' : '收起为小条'}
                onClick={() => setMode(m => (m === 'mini' ? 'panel' : 'mini'))}>
          <Icon name={mode === 'mini' ? 'panel' : 'chevron'} size={13} />
        </button>
        {mode !== 'mini' && (
          <button className="tw-btn" type="button" title={mode === 'big' ? '缩小' : '放大'}
                  onClick={() => setMode(m => (m === 'big' ? 'panel' : 'big'))}>
            <Icon name={mode === 'big' ? 'eye' : 'grid'} size={13} />
          </button>
        )}
        <button className="tw-btn" type="button" title="关闭" onClick={close}>
          <Icon name="close" size={13} />
        </button>
      </div>

      {mode === 'mini' ? (
        <button className="tw-mini" type="button" onClick={() => setMode('panel')}>
          <span className="tw-nodes">
            {steps.map((s, i) => (
              <React.Fragment key={s.id}>
                {i > 0 && <i className="tw-edge" />}
                <i className="tw-nd" style={{ background: DOT[s.status] }} title={s.name} />
              </React.Fragment>
            ))}
          </span>
          <span className="tw-mini-text">
            {running
              ? <>第 {cur?.stepIndex || job.progress?.currentStep || 1}/{steps.length || job.progress?.totalSteps || 1} 步 · {cur?.name || '准备中'}
                  {eta != null && ` · 约剩 ${sec(eta)}`}</>
              : job.status === 'done' ? `已完成 · 用时 ${sec(used)}`
                : job.status === 'cancelled' ? '任务已取消'
                : job.status === 'timeout' ? '任务超时 · 已停止等待'
                : (job.error || '任务未完成')}
          </span>
          <span className="tw-mini-go">查看 ›</span>
        </button>
      ) : (
        <div className="tw-body">
          <div className="tw-hud">
            <span><b>{fmt(chars * 0.7)}</b> tokens≈</span>
            <span><b>{fmt(chars)}</b> 字符</span>
            <span><b>{sec(used)}</b> 用时</span>
            <span><b>{eta == null ? '—' : sec(eta)}</b> 预计剩余</span>
          </div>
          <div className="tw-bar"><i style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} /></div>
          <div className="tw-cols">
            <svg className="tw-graph" viewBox={`0 0 168 ${Math.max(1, steps.length) * 46 + 8}`}
                 preserveAspectRatio="xMinYMin meet" role="img" aria-label="思考步骤节点图">
              {steps.map((s, i) => {
                const y = 8 + i * 46;
                return (
                  <g key={s.id} className={`tw-g-${s.status}`}>
                    {i > 0 && (
                      <>
                        <line x1={22} y1={y - 30} x2={22} y2={y - 2} className="tw-gline" />
                        <text x={28} y={y - 12} className="tw-glab">
                          {steps[i - 1].elapsed != null ? `${steps[i - 1].elapsed}s` : ''}
                        </text>
                      </>
                    )}
                    <circle cx={22} cy={y + 12} r={7} className="tw-gnode" style={{ fill: DOT[s.status] }} />
                    {s.status === 'running' && <circle cx={22} cy={y + 12} r={11} className="tw-gring" />}
                    <text x={40} y={y + 11} className="tw-gname">{s.name}</text>
                    <text x={40} y={y + 24} className="tw-gmsg">
                      {(s.message || (s.status === 'pending' ? '等待中' : s.status === 'skipped' ? '已跳过' : '')).slice(0, 16)}
                    </text>
                  </g>
                );
              })}
            </svg>
            <div className="tw-stream" ref={streamRef}>
              {job.reasoning
                ? <div className="tw-reason">{job.reasoning}</div>
                : job.content
                  ? <div className="tw-reason is-answer">{job.content}</div>
                  : <div className="tw-idle">模型尚未返回思考内容（该档位可能不输出推理过程）。</div>}
            </div>
          </div>
          <div className="tw-console">
            <span>Keyan.Think({job.kind})</span>
            <span className={running ? 'is-run' : failed ? 'is-err' : 'is-ok'}>
              {running ? 'RUNNING' : job.status.toUpperCase()}
            </span>
            <span>Time: {sec(used)} · chars: {fmt(chars)}{job.model ? ` · ${job.model}` : ''}</span>
          </div>
        </div>
      )}
    </div>
  );
}
