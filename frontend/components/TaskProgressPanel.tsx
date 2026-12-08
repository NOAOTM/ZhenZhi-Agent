'use client';

import React, { useEffect, useRef, useState } from 'react';
import { artifactUrl, jobBreakMs } from '@/lib/api';
import { JobRuntime } from './Jobs';
import { Icon } from './Icons';

const KIND_LABELS: Record<string, string> = {
  chat: '对话生成',
  'lit-guide': '文献导读',
  chart: '数据图表',
  image: '本地文生图',
  surface3d: '3D 曲面图',
  'knowledge-front': '知识前沿',
  food: '美食推荐',
  inspiration: '灵感前沿',
  research: '深度联网分析',
  dataflow: '数据编排',
  ppt: '组会汇报 PPT',
};

const STEP_ICONS: Record<string, string> = {
  done: '✅',
  running: '⏳',
  pending: '⏸',
  error: '❌',
  skipped: '⏭',
};

function fmtSec(n: number): string {
  return Number.isFinite(n) ? (n >= 10 ? String(Math.round(n)) : n.toFixed(1)) : '0';
}

/**
 * 任务步骤进度面板：默认折叠为一行摘要，点击展开查看每一步。
 * running → done 自动折叠；error / timeout 自动展开并给出可点的重试按钮，
 * 绝不允许出现「无限转圈且没有任何出口」的状态。
 */
export default function TaskProgressPanel({ job, onCancel, onRetry, onRetryShorter, artifactNames }: {
  job: JobRuntime;
  onCancel?: () => void;
  onRetry?: () => void;
  /** 超时专用：去掉附件、降档重试 */
  onRetryShorter?: () => void;
  artifactNames?: { name: string; url: string }[];
}) {
  const [expanded, setExpanded] = useState(false);
  const [, setTick] = useState(0);
  const prevStatus = useRef(job.status);

  // running 期间本地 1s tick，驱动已用秒数刷新
  useEffect(() => {
    if (job.status !== 'running') return;
    const t = setInterval(() => setTick(x => x + 1), 1000);
    return () => clearInterval(t);
  }, [job.status]);

  // running -> done 时自动折叠（仅在展开状态下折叠一次）；失败/超时时强制展开，红色 + 重试
  useEffect(() => {
    if (prevStatus.current === 'running' && job.status === 'done' && expanded) setExpanded(false);
    if (job.status === 'error' || job.status === 'timeout') setExpanded(true);
    prevStatus.current = job.status;
  }, [job.status, expanded]);

  const running = job.status === 'running';
  const steps = job.steps;
  const doneArtifacts = artifactNames && artifactNames.length ? artifactNames : job.artifacts;

  const currentStep = steps.find(s => s.status === 'running')
    || (job.progress ? steps.find(s => s.stepIndex === job.progress?.currentStep && s.status !== 'done') : undefined)
    || steps.find(s => s.status === 'pending');
  const totalSteps = job.progress?.totalSteps || currentStep?.stepTotal || steps.length;
  const stepNo = job.progress?.currentStep || currentStep?.stepIndex
    || (currentStep ? steps.indexOf(currentStep) + 1 : 0);

  const now = Date.now();
  const elapsedSec = running
    ? (now - job.startedAt) / 1000
    : job.endedAt ? (job.endedAt - job.startedAt) / 1000 : null;
  const eta = job.progress?.etaSeconds ?? null;
  const breakSec = Math.round(jobBreakMs(job.kind, job.id) / 1000);
  // 到预算 80% 就先打招呼，而不是等熔断那一刻才告诉用户
  const nearing = running && elapsedSec != null && elapsedSec > breakSec * 0.8;

  let summary: React.ReactNode;
  if (job.status === 'done') {
    summary = (
      <>
        <span className="tp-line">✅ 任务完成{elapsedSec != null ? `（耗时 ${fmtSec(elapsedSec)} 秒）` : ''}</span>
        {doneArtifacts.length > 0 && (
          <span className="tp-links">
            {doneArtifacts.map(a => (
              <a key={a.url} href={artifactUrl(a.url)} download={a.name}>点击下载产物 · {a.name}</a>
            ))}
          </span>
        )}
      </>
    );
  } else if (job.status === 'error') {
    summary = (
      <span className="tp-line is-error">
        ❌ 任务失败{job.error ? `：${job.error}` : ''}
        {onRetry && (
          <button className="btn-secondary tp-retry" type="button" onClick={onRetry}>重试</button>
        )}
      </span>
    );
  } else if (job.status === 'timeout') {
    summary = (
      <span className="tp-line is-error">
        ⏱ 任务超时{job.error ? `：${job.error}`
          : `：已超过 ${breakSec} 秒仍未完成，前端已停止等待`}
        {onRetry && (
          <button className="btn-secondary tp-retry" type="button" onClick={onRetry}>重试</button>
        )}
        {onRetryShorter && (
          <button className="btn-secondary tp-retry" type="button" onClick={onRetryShorter}>
            缩短文献后重试
          </button>
        )}
      </span>
    );
  } else if (job.status === 'cancelled') {
    summary = <span className="tp-line">⏹ 任务已取消</span>;
  } else {
    summary = (
      <span className="tp-line">
        {totalSteps > 0 && `第 ${stepNo}/${totalSteps} 步`}
        {totalSteps > 0 && currentStep?.name && ' · '}
        {currentStep?.name || '运行中'}
        {eta != null && ` · 预计剩余 ~${fmtSec(eta)}s`}
        {elapsedSec != null && ` · 已用 ${fmtSec(elapsedSec)}s`}
        {nearing && ` · 接近 ${breakSec}s 上限，超时将自动结束`}
      </span>
    );
  }

  const percent = running
    ? (job.progress?.percent ?? (steps.length ? steps.filter(s => s.status === 'done').length / steps.length * 100 : 0))
    : job.status === 'done' ? 100 : job.progress?.percent ?? 0;

  return (
    <div className={`tp-panel ${expanded ? 'tp-open' : ''}`}>
      <button className="tp-summary" type="button" aria-expanded={expanded}
              onClick={() => setExpanded(v => !v)}>
        <span className={`tp-dot tp-${job.status}`} />
        <span className="tp-kind">{KIND_LABELS[job.kind] || job.kind}</span>
        <span className="tp-brief">{summary}</span>
        <span className={`tp-caret ${expanded ? 'chev-open' : ''}`}><Icon name="chevron" size={12} /></span>
      </button>
      <div className="tp-body-wrap">
        <div className="tp-body">
          <div className="tp-bar" role="progressbar" aria-valuenow={Math.round(percent)} aria-valuemin={0} aria-valuemax={100}>
            <i style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
          </div>
          {steps.length === 0 && running && (
            <div className="tp-empty">任务已提交，等待后端上报步骤……</div>
          )}
          {steps.map(s => {
            const sec = s.status === 'running'
              ? (now - (s.startedAt ?? job.startedAt)) / 1000
              : s.elapsed ?? null;
            return (
              <div key={s.id} className={`tp-step tp-step-${s.status}`}>
                <span className="tp-step-icon">{STEP_ICONS[s.status] || '•'}</span>
                <span className="tp-step-name">{s.name}</span>
                <span className="tp-step-msg">
                  {s.status === 'done' && s.message}
                  {s.status === 'error' && s.message}
                  {s.status === 'skipped' && (s.message || '已跳过')}
                </span>
                <span className="tp-step-meta">
                  {s.status === 'running' && sec != null && `已用 ${fmtSec(sec)}s`}
                  {s.status === 'done' && sec != null && `${fmtSec(sec)}s`}
                </span>
              </div>
            );
          })}
          {running && onCancel && (
            <button className="btn-secondary tp-cancel" type="button" onClick={onCancel}>取消任务</button>
          )}
        </div>
      </div>
    </div>
  );
}
