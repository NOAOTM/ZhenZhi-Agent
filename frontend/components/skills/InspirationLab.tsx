'use client';

/**
 * 灵感前沿：一个词 → 5 条互不相同的跨学科「野路子」。
 *
 * 版式照 journals.aps.org/prd 的月刊门户（刊头 + 期号 + 文章条目），
 * 但每个控件都挂真活：批次任务、深挖任务、附件检索、导出、往期切换全走 /api/jobs，
 * 没有一个按钮是装饰。
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ApiError, artifactUrl, fetchJobs, JobSummary } from '@/lib/api';
import { JobRuntime, useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import TaskProgressPanel from '../TaskProgressPanel';
import { Icon } from '../Icons';
import BlogMarkdown from './blogMarkdown';
import FileAttach from './FileAttach';
import './inspiration.css';

const KIND = 'inspiration';
const ISSUE = new Date().toISOString().slice(0, 7);

interface Direction {
  discipline: string;
  hook: string;
  motivation: string;
  method: string;
  validation: string;
  risk: string;
  odds: number;
}

const FIELDS: [keyof Direction, string][] = [
  ['motivation', '为什么现在做得动'],
  ['method', '方法骨架'],
  ['validation', '怎么证伪'],
  ['risk', '最可能死在哪'],
];

function errText(e: unknown, fallback: string): string {
  if (e instanceof ApiError) return `${e.message}（${e.hint}）`;
  return e instanceof Error ? e.message : fallback;
}

const str = (v: unknown, max = 400) => (typeof v === 'string' ? v.trim().slice(0, max) : '');

function normalizeDir(raw: any): Direction {
  const odds = Math.min(5, Math.max(1, Math.round(Number(raw?.odds) || 3)));
  return {
    discipline: str(raw?.discipline, 24) || '未标注学科',
    hook: str(raw?.hook, 60) || '（模型未给出卖点）',
    motivation: str(raw?.motivation),
    method: str(raw?.method),
    validation: str(raw?.validation),
    risk: str(raw?.risk),
    odds,
  };
}

/** 与后端 SKILL_SYSTEM.inspiration 的契约同构：正文散文 + 一个 ```json 代码块 */
function parseDirections(content: string, done: boolean) {
  const idx = content.indexOf('```json');
  const summary = (idx < 0 ? content : content.slice(0, idx)).trim();
  if (idx < 0) return { summary, dirs: null as Direction[] | null, parseError: done };
  const after = content.slice(idx + 7);
  const close = after.indexOf('```');
  const closed = close >= 0;
  if (!closed && !done) return { summary, dirs: null as Direction[] | null, parseError: false };
  try {
    const obj = JSON.parse(closed ? after.slice(0, close) : after);
    if (!Array.isArray(obj?.directions) || !obj.directions.length) {
      return { summary, dirs: null, parseError: done };
    }
    return { summary, dirs: (obj.directions as unknown[]).map(normalizeDir), parseError: false };
  } catch {
    return { summary, dirs: null as Direction[] | null, parseError: done };
  }
}

const isDrill = (j: JobRuntime) => !!j.payload && typeof j.payload.drill === 'object';

function Odds({ n }: { n: number }) {
  return (
    <span className="ins-odds" aria-label={`可行性 ${n} / 5`} title={`可行性 ${n}/5`}>
      {[1, 2, 3, 4, 5].map(i => <i key={i} className={i <= n ? 'on' : ''} />)}
    </span>
  );
}

function DirCard({ d, index, onDrill, drilled, disabled }: {
  d: Direction; index: number; drilled: boolean; disabled: boolean;
  onDrill: (d: Direction) => void;
}) {
  const [open, setOpen] = useState(index === 0);
  const [copied, setCopied] = useState('');

  const asMarkdown = useCallback(() => [
    `## ${index + 1}. ${d.hook}`,
    `**母学科**：${d.discipline} · **可行性** ${d.odds}/5`,
    d.motivation && `### 为什么现在做得动\n${d.motivation}`,
    d.method && `### 方法骨架\n${d.method}`,
    d.validation && `### 怎么证伪\n${d.validation}`,
    d.risk && `### 最可能死在哪\n${d.risk}`,
  ].filter(Boolean).join('\n\n'), [d, index]);

  const copy = useCallback(async () => {
    const text = asMarkdown();
    try {
      await navigator.clipboard.writeText(text);
      setCopied('已复制到剪贴板');
    } catch {
      // 非安全上下文（http://局域网IP）里 clipboard API 会被浏览器拒掉，给一条能用的退路
      setCopied('浏览器拒绝了剪贴板写入，请改用「下载这条」');
    }
    setTimeout(() => setCopied(''), 4000);
  }, [asMarkdown]);

  const download = useCallback(() => {
    const blob = new Blob([asMarkdown()], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `灵感-${index + 1}-${(d.discipline || 'direction').replace(/[\\/:*?"<>|]/g, '')}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }, [asMarkdown, index, d.discipline]);

  return (
    <article className={`ins-card ${open ? 'open' : ''}`}>
      <header className="ins-card-head" onClick={() => setOpen(o => !o)}>
        <span className="ins-card-no">{String(index + 1).padStart(2, '0')}</span>
        <div className="ins-card-title">
          <h3>{d.hook}</h3>
          <p className="ins-card-meta">
            <span className="ins-disc">{d.discipline}</span>
            <Odds n={d.odds} />
          </p>
        </div>
        <Icon name="chevron" size={16} />
      </header>
      {open && (
        <div className="ins-card-body">
          {FIELDS.filter(([k]) => d[k]).map(([k, label]) => (
            <section key={k} className="ins-field">
              <h4>{label}</h4>
              <p>{d[k]}</p>
            </section>
          ))}
          <div className="ins-card-actions">
            <button className="ins-btn ins-btn-primary" type="button"
              disabled={disabled} onClick={() => onDrill(d)}>
              <Icon name="flask" size={13} /> {drilled ? '重新深挖' : '深挖这一条'}
            </button>
            <button className="ins-btn" type="button" onClick={() => void copy()}>复制</button>
            <button className="ins-btn" type="button" onClick={download}>下载这条</button>
            {copied && <span className="ins-copied">{copied}</span>}
          </div>
        </div>
      )}
    </article>
  );
}

export default function InspirationLab() {
  const { jobs, start, adopt, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();
  const [topic, setTopic] = useState('');
  const [extra, setExtra] = useState('');
  const [level, setLevel] = useState('deep');
  const [jobId, setJobId] = useState<string | null>(null);
  const [drillJobId, setDrillJobId] = useState<string | null>(null);
  const [drillOf, setDrillOf] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [onlyFeasible, setOnlyFeasible] = useState(false);
  const [fileIds, setFileIds] = useState<string[]>([]);
  const [history, setHistory] = useState<JobSummary[]>([]);
  const [histError, setHistError] = useState(false);

  // 批次与深挖是两条独立的任务线：刷新后各自接回最近一个，互不覆盖
  useEffect(() => {
    const mine = Object.values(jobs).filter(j => j.kind === KIND);
    if (!jobId) {
      const batch = mine.filter(j => !isDrill(j));
      const running = batch.filter(j => j.status === 'running');
      const pick = (running.length ? running : batch).sort((a, b) => a.startedAt - b.startedAt).pop();
      if (pick) setJobId(pick.id);
      else if (!mine.length) void restoreLatest(KIND);
    }
    if (!drillJobId) {
      const drills = mine.filter(isDrill);
      const run = drills.filter(j => j.status === 'running');
      const pick = (run.length ? run : drills).sort((a, b) => a.startedAt - b.startedAt).pop();
      if (pick) {
        setDrillJobId(pick.id);
        setDrillOf(String((pick.payload?.drill as any)?.hook || ''));
      }
    }
  }, [jobs, jobId, drillJobId, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const drill = drillJobId ? jobs[drillJobId] : undefined;
  const running = job?.status === 'running';
  const drillRunning = drill?.status === 'running';
  const done = job?.status === 'done';
  const parsed = useMemo(() => parseDirections(job?.content ?? '', !!done), [job?.content, done]);
  const dirs = parsed.dirs;

  // 「往期批次」读后端真实历史：只靠内存里的 jobs，刷新后这一栏就空了，
  // 而任务其实都在库里。列表接口带 payload，所以点开的条目能原样接回。
  const finished = Object.values(jobs).filter(j => j.kind === KIND && j.status !== 'running').length;
  useEffect(() => {
    let alive = true;
    fetchJobs(undefined, KIND, 8)
      .then(list => { if (alive) { setHistory(Array.isArray(list) ? list : []); setHistError(false); } })
      .catch(() => { if (alive) setHistError(true); });
    return () => { alive = false; };
  }, [finished]);

  const batches = useMemo(() => {
    const rows = new Map<string, { id: string; topic: string; status: string; at: number; payload: Record<string, unknown> }>();
    const put = (id: string, payload: Record<string, unknown>, status: string, at: number) =>
      rows.set(id, { id, topic: String(payload?.topic || '（无主题）'), status, at, payload });
    for (const h of history) {
      if (h.kind !== KIND) continue;
      const p = (h.payload || {}) as Record<string, unknown>;
      if (p.drill && typeof p.drill === 'object') continue;      // 深挖档不进批次列表
      const live = jobs[h.id];
      put(h.id, p, String(live?.status ?? h.status), h.created_at ?? 0);
    }
    for (const j of Object.values(jobs)) {
      if (j.kind !== KIND || isDrill(j) || rows.has(j.id)) continue;
      put(j.id, j.payload || {}, j.status, j.startedAt / 1000);
    }
    return Array.from(rows.values()).sort((a, b) => b.at - a.at).slice(0, 8);
  }, [history, jobs]);

  const modelOf = useCallback(
    () => (modelOverride === 'auto' ? null : modelOverride),
    [modelOverride],
  );

  const launch = useCallback(async (payload: Record<string, unknown>, asDrill: string | null) => {
    setError(null);
    try {
      const id = await start(KIND, payload);
      if (asDrill) {
        setDrillJobId(id);
        setDrillOf(asDrill);
      } else {
        setJobId(id);
        setDrillJobId(null);
        setDrillOf('');
      }
    } catch (e) {
      setError(errText(e, '无法连接后端服务，请确认 scripts\\start.bat 已运行。'));
    }
  }, [start]);

  const runBatch = useCallback((avoid: string[] = []) => {
    const text = topic.trim();
    if (!text) { setError('先写一个词或一个方向，例如「固体电解质」「古籍纸张老化」。'); return; }
    const avoidNote = avoid.length ? `本轮必须避开这些母学科：${avoid.join('、')}。` : '';
    void launch({
      topic: text,
      extra: `${extra.trim()} ${avoidNote}`.trim(),
      level,
      file_ids: fileIds,
      model_override: modelOf(),
    }, null);
  }, [topic, extra, level, fileIds, modelOf, launch]);

  const runDrill = useCallback((d: Direction) => {
    void launch({
      topic: topic.trim(), drill: d, extra: extra.trim(), level,
      file_ids: fileIds, model_override: modelOf(),
    }, d.hook);
  }, [topic, extra, level, fileIds, modelOf, launch]);

  const shown = useMemo(
    () => (dirs ?? []).filter(d => !onlyFeasible || d.odds >= 4),
    [dirs, onlyFeasible],
  );

  // 批次只有 1 条时「换一批学科」确实没意义，但整批 Markdown 照样该能下载
  const mdArts = useMemo(
    () => (job?.artifacts ?? []).filter(a => a.url.endsWith('.md')),
    [job?.artifacts],
  );

  return (
    <div className="ins-root">
      <header className="ins-mast">
        <div className="ins-mast-brand">
          <span className="ins-mast-logo"><Icon name="logo" size={22} /></span>
          <div>
            <b>Inspiration</b>
            <em>灵感前沿 · 跨学科选题</em>
          </div>
        </div>
        <div className="ins-mast-nav">
          <span className="ins-issue">Vol. {ISSUE.replace('-', '.')}</span>
          <a className="ins-anchor" href="#ins-brainstorm">本期脑暴</a>
          <a className="ins-anchor" href="#ins-history">往期批次</a>
          <a className="ins-anchor" href="#ins-about">关于</a>
        </div>
      </header>

      <section className="ins-hero" id="ins-brainstorm">
        <h1>一个词，换五个学科的解法</h1>
        <p>
          五条方向的母学科必须互不相同——「用深度学习做 X」不算灵感。
          可挂文献库附件作为依据，模型只允许引用摘录里的事实。
        </p>
        <div className="ins-form">
          <input
            className="ins-input"
            placeholder="输入一个词或方向：固体电解质 / 古籍纸张老化 / 城市热岛"
            value={topic}
            onChange={e => setTopic(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') runBatch(dirs?.map(d => d.discipline) ?? []); }}
          />
          <div className="ins-form-row">
            <textarea
              className="ins-extra"
              rows={2}
              placeholder="补充要求（可选）：只考虑本科一年内能做完、不需要贵仪器……"
              value={extra}
              onChange={e => setExtra(e.target.value)}
            />
            <div className="ins-files-wrap">
              <FileAttach fileIds={fileIds} onChange={setFileIds} compact />
            </div>
          </div>
          <div className="ins-toolbar">
            <ReasoningDropdown level={level} onChange={setLevel} />
            <span className="ins-hint">
              模型：{modelOverride === 'auto' ? '自动调度' : modelOverride === 'fast' ? 'qwen3:4b' : 'deepseek-r1:7b'}
            </span>
            <label className="ins-check">
              <input type="checkbox" checked={onlyFeasible} onChange={e => setOnlyFeasible(e.target.checked)} />
              只看可行性 ≥4
            </label>
            <button className="ins-btn ins-btn-primary" type="button" disabled={running}
              onClick={() => runBatch(dirs?.map(d => d.discipline) ?? [])}>
              <Icon name="sparkle" size={14} /> {running ? '脑暴中……' : dirs ? '重新脑暴' : '开始脑暴'}
            </button>
          </div>
        </div>
      </section>

      {error && <div className="ins-error">{error}</div>}

      {job && (
        <section className="ins-panel">
          <div className="ins-panel-head">
            <span className={`job-badge ${job.status}`}>
              {job.status === 'running' ? '运行中' : job.status === 'done' ? '已完成'
                : job.status === 'error' ? '失败' : '已取消'}
            </span>
            {job.model && <span className="ins-panel-model">{job.model}</span>}
            <span className="toolbar-spacer" />
            {running && (
              <button className="ins-btn" type="button" onClick={() => void cancel(job.id)}>取消</button>
            )}
            {job.status === 'error' && (
              <button className="ins-btn" type="button" onClick={() => runBatch([])}>重试</button>
            )}
          </div>
          <TaskProgressPanel
            job={job}
            onCancel={running ? () => void cancel(job.id) : undefined}
            artifactNames={job.artifacts.map(a => ({ name: a.name, url: a.url }))}
          />
          {job.error && <div className="ins-error">{job.error}</div>}
          {parsed.summary && <p className="ins-lede">{parsed.summary}</p>}
          {running && !parsed.summary && <p className="ins-lede">正在等待模型响应……</p>}
          {parsed.parseError && (
            <div className="ins-error">
              模型没有按契约输出 directions JSON。已导出原始正文，可点「重新脑暴」或换「轻量模型」再试。
            </div>
          )}
          {dirs && shown.length === 0 && (
            <p className="ins-lede">这批五条的可行性都不到 4，取消「只看可行性 ≥4」看全部内容。</p>
          )}
          <div className="ins-cards">
            {shown.map((d, i) => (
              <DirCard key={`${d.discipline}-${i}`} d={d} index={dirs ? dirs.indexOf(d) : i}
                drilled={drillOf === d.hook} disabled={drillRunning} onDrill={runDrill} />
            ))}
          </div>
          {dirs && (dirs.length > 1 || mdArts.length > 0) && (
            <div className="ins-panel-foot">
              {dirs.length > 1 && (
                <button className="ins-btn" type="button" disabled={running}
                  onClick={() => runBatch(dirs.map(d => d.discipline))}>
                  <Icon name="refresh" size={13} /> 换一批学科（避开{dirs.map(d => d.discipline).join('、')}）
                </button>
              )}
              {mdArts.map(a => (
                <a key={a.url} className="ins-btn" href={artifactUrl(a.url)} download={a.name}>
                  <Icon name="doc" size={13} /> 下载整批 {a.name}
                </a>
              ))}
            </div>
          )}
        </section>
      )}

      {drill && (
        <section className="ins-panel ins-panel-drill">
          <div className="ins-panel-head">
            <b>深挖：{drillOf || '选中的方向'}</b>
            <span className={`job-badge ${drill.status}`}>
              {drill.status === 'running' ? '评审中' : drill.status === 'done' ? '已完成'
                : drill.status === 'error' ? '失败' : '已取消'}
            </span>
            <span className="toolbar-spacer" />
            {drillRunning && (
              <button className="ins-btn" type="button" onClick={() => void cancel(drill.id)}>取消</button>
            )}
            <button className="ins-btn" type="button"
              onClick={() => { setDrillJobId(null); setDrillOf(''); }}>收起</button>
          </div>
          <TaskProgressPanel
            job={drill}
            onCancel={drillRunning ? () => void cancel(drill.id) : undefined}
            artifactNames={drill.artifacts.map(a => ({ name: a.name, url: a.url }))}
          />
          {drill.error && <div className="ins-error">{drill.error}</div>}
          <div className="ins-drill-body">
            <BlogMarkdown text={drill.content} streaming={drillRunning} />
          </div>
        </section>
      )}

      <div className="ins-cols">
        <section className="ins-col" id="ins-history">
          <h2>往期批次</h2>
          {histError && <p className="ins-lede">往期批次没加载出来（后端未响应），下面的列表只含本浏览器已知的记录。</p>}
          {batches.length === 0 && !histError && (
            <p className="ins-lede">还没有脑暴记录。任务在后台运行，切板块不会中断；这一栏读的是服务端历史，刷新后也还在。</p>
          )}
          <ul className="ins-batches">
            {batches.map(b => (
              <li key={b.id}>
                <button type="button" className={b.id === jobId ? 'active' : ''}
                  onClick={() => { adopt(b.id, KIND, b.payload); setJobId(b.id); }}>
                  <span className="ins-batch-topic">{b.topic}</span>
                  <em className={`job-badge ${b.status}`}>
                    {b.status === 'running' ? '运行中' : b.status === 'done' ? '已完成'
                      : b.status === 'timeout' ? '超时' : b.status === 'cancelled' ? '已取消'
                        : b.status === 'error' ? '失败' : b.status}
                  </em>
                </button>
              </li>
            ))}
          </ul>
        </section>
        <section className="ins-col" id="ins-about">
          <h2>关于本栏目</h2>
          <p className="ins-lede">
            灵感来自学科之间的空隙。这里的五条方向由模型给出，未经文献核实：
            凡涉及具体数据集、仪器、指标，务必先检索再立项。附件只能约束模型「引用什么」，
            不能替你验证「是否成立」。
          </p>
          <p className="ins-lede">
            「深挖这一条」会把方向压成实验设计：研究问题、最小可验证假设、三步走路线、
            止损条件、对照组与退选题目——本周就能开工的那种。
          </p>
        </section>
      </div>
    </div>
  );
}
