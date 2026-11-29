'use client';

import React, { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import {
  FileMeta, JobArtifact, Stats, artifactUrl, fetchJobs, fetchStats, listFiles,
} from '@/lib/api';
import { JOB_LABELS, MODULES, MORE_SKILLS } from '@/lib/modules';
import { Icon } from './Icons';
import { useApp } from './Shell';
import { useJobs } from './Jobs';

export function Modal({ title, onClose, children, wide }: {
  title: string; onClose: () => void; children: React.ReactNode; wide?: boolean;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div className="modal-overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className={`modal-panel ${wide ? 'wide' : ''}`} role="dialog" aria-label={title}>
        <div className="modal-head">
          <span>{title}</span>
          <button className="icon-btn" type="button" onClick={onClose} aria-label="关闭">
            <Icon name="close" size={16} />
          </button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}

export function UsagePanel({ onClose }: { onClose: () => void }) {
  const [stats, setStats] = useState<Stats | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => {
    setErr(null);
    fetchStats().then(setStats).catch(e => setErr(e?.message || '统计接口不可用'));
  };
  useEffect(load, []);
  return (
    <Modal title="真实用量统计" onClose={onClose}>
      {err && <div className="chat-error">{err}</div>}
      {!stats && !err && <div className="modal-loading">读取中……</div>}
      {stats && (
        <div className="usage-grid">
          <div className="usage-cell"><b>{stats.conversations}</b><span>会话总数</span></div>
          <div className="usage-cell"><b>{stats.messages}</b><span>消息总数</span></div>
          <div className="usage-cell"><b>{stats.tokens_est.toLocaleString()}</b><span>估算 token 消耗</span></div>
          <div className="usage-cell"><b>{stats.jobs_done}</b><span>已完成任务</span></div>
          <div className="usage-cell"><b>{stats.files}</b><span>文献库文件</span></div>
          <div className="usage-cell">
            <b>{stats.scheduler?.model_loaded || '—'}</b><span>当前显存模型</span>
          </div>
          <div className="usage-list">
            {stats.by_module.map(m => (
              <div key={m.module} className="usage-row">
                <span>{MODULES[m.module as keyof typeof MODULES]?.navLabel || m.module}</span>
                <span>{m.c} 会话</span>
              </div>
            ))}
            {stats.scheduler && (
              <div className="usage-row">
                <span>换模次数 / 最近耗时 / 缓存命中</span>
                <span>{stats.scheduler.switches_total} / {stats.scheduler.switch_cost_ms}ms / {stats.scheduler.cache_hits}</span>
              </div>
            )}
          </div>
          <button className="btn-secondary" type="button" onClick={load}>
            <Icon name="refresh" size={14} /> 刷新
          </button>
        </div>
      )}
    </Modal>
  );
}

export function JobsPanel({ onClose }: { onClose: () => void }) {
  const { jobs, cancel } = useJobs();
  const router = useRouter();
  const [hist, setHist] = useState<any[]>([]);
  useEffect(() => {
    let alive = true;
    fetchJobs(undefined, undefined, 50)
      .then(l => { if (alive) setHist(l); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  const live = Object.values(jobs).reverse();
  const known = new Set(live.map(j => j.id));
  const extras = hist.filter(h => !known.has(h.id)).map(h => ({
    id: h.id as string, kind: h.kind, status: h.status,
    payload: (h.payload || {}) as Record<string, unknown>,
    content: String(h.payload?.topic || h.payload?.message || ''),
    reasoning: '', model: '', llmStatus: '',
    conversationId: (h.payload?.conversation_id as string) || null,
    error: null as string | null, notices: [], artifacts: [] as JobArtifact[],
  }));
  const list = [...live, ...extras];
  return (
    <Modal title="任务中心（切换板块不会中断）" onClose={onClose} wide>
      {list.length === 0 && <div className="modal-loading">暂无任务。发送消息或运行技能后，任务会在这里持续跟踪。</div>}
      <div className="jobs-list">
        {list.map(j => (
          <div key={j.id} className="job-row">
            <span className={`job-badge ${j.status}`}>
              {j.status === 'running' ? '运行中' : j.status === 'done' ? '已完成' : j.status === 'error' ? '失败' : '已取消'}
            </span>
            <span className="job-kind">{JOB_LABELS[j.kind]}</span>
            <span className="job-preview">
              {j.error || j.content.slice(0, 60) || (j.status === 'running' ? '等待模型输出……' : '（无文本产出）')}
            </span>
            <span className="job-actions">
              {j.status === 'running' && (
                <button className="btn-secondary" type="button" onClick={() => void cancel(j.id)}>取消</button>
              )}
              {j.kind === 'chat' && j.conversationId && (
                <button className="btn-secondary" type="button" onClick={() => {
                  const mod = (j.payload.module as string) || 'agent';
                  router.push(`${MODULES[mod as keyof typeof MODULES]?.path || '/'}?c=${j.conversationId}`);
                  onClose();
                }}>查看</button>
              )}
              {j.artifacts.map(a => (
                <a key={a.url} className="btn-secondary" href={artifactUrl(a.url)} download={a.name}>
                  <Icon name="doc" size={14} /> {a.name}
                </a>
              ))}
            </span>
          </div>
        ))}
      </div>
    </Modal>
  );
}

export function HelpPanel({ onClose }: { onClose: () => void }) {
  const { health } = useApp();
  return (
    <Modal title="帮助与自检" onClose={onClose}>
      <div className="help-block">
        <h4>日常命令（项目根目录）</h4>
        <ul>
          <li><code>scripts\start.bat</code> 启动并自动打开浏览器</li>
          <li><code>scripts\stop.bat</code> 停止（保留数据与模型）</li>
          <li><code>scripts\logs.bat</code> 查看后端/前端日志</li>
          <li><code>scripts\doctor.bat</code> 四项自检</li>
          <li><code>scripts\reset.bat</code> 重建容器（二次确认，不删数据）</li>
        </ul>
        <h4>当前服务状态</h4>
        <p>
          {health
            ? `后端 ${health.status === 'ok' ? '在线' : '降级'} · 适配器 ${health.llm?.adapter || '未知'}`
            : '后端未连接：请运行 scripts\\start.bat'}
        </p>
        <h4>对话快捷键</h4>
        <ul>
          <li>Enter 发送 · Shift+Enter 换行</li>
          <li>切换板块时运行中的任务继续执行，可在顶栏铃铛/任务中心查看</li>
        </ul>
        <h4>我的PS 快捷键</h4>
        <ul>
          <li>Ctrl+Z 撤销 · Ctrl+Shift+Z 重做 · Ctrl+S 保存工程</li>
          <li>B 画笔 · E 橡皮 · V 移动 · M 选框 · T 文字 · G 油漆桶 · I 吸管 · H 抓手 · Z 缩放</li>
          <li>D 默认色 · X 交换色 · Delete 清除选区内容 · Esc 取消选择</li>
        </ul>
      </div>
    </Modal>
  );
}

export function LibraryPicker({ onPick, onClose }: {
  onPick: (f: FileMeta) => void; onClose: () => void;
}) {
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    listFiles().then(setFiles).catch(e => setErr(e?.message || '文献库不可用'));
  }, []);
  return (
    <Modal title="从文献库选择文件" onClose={onClose}>
      {err && <div className="chat-error">{err}</div>}
      {!err && files.length === 0 && (
        <div className="modal-loading">文献库为空。请先在「更多技能 → 文献库」上传文件。</div>
      )}
      <div className="picker-list">
        {files.map(f => (
          <button key={f.id} className="picker-row" type="button" onClick={() => { onPick(f); onClose(); }}>
            <Icon name="doc" size={16} />
            <span className="picker-name">{f.name}</span>
            <span className="picker-meta">{(f.size / 1024).toFixed(1)} KB · {f.ext}</span>
          </button>
        ))}
      </div>
      <div className="modal-foot">
        <button className="btn-secondary" type="button" onClick={() => { window.location.href = '/skill/library'; }}>
          前往文献库管理
        </button>
      </div>
    </Modal>
  );
}

export function WorkspacePicker({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const go = (path: string) => { router.push(path); onClose(); };
  return (
    <Modal title="切换工作区" onClose={onClose}>
      <div className="picker-list">
        {Object.values(MODULES).map(m => (
          <button key={m.key} className="picker-row" type="button" onClick={() => go(m.path)}>
            <Icon name={m.navIcon} size={16} />
            <span className="picker-name">{m.workspace}</span>
            <span className="picker-meta">{m.navLabel}</span>
          </button>
        ))}
        {MORE_SKILLS.map(s => (
          <button key={s.id} className="picker-row" type="button" onClick={() => go(`/skill/${s.id}`)}>
            <Icon name="sparkle" size={16} />
            <span className="picker-name">{s.label}</span>
            <span className="picker-meta">技能</span>
          </button>
        ))}
      </div>
    </Modal>
  );
}