'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { JobKind, artifactUrl, jobStatusLabel } from '@/lib/api';
import { useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import { Icon } from '../Icons';
import BlogMarkdown from './blogMarkdown';
import './blog.css';

interface BlogPost {
  title: string;
  tags: string[];
  summary: string;
  body: string;
}

const KIND: JobKind = 'knowledge-front';
const DISCLAIMER = '本专栏内容基于模型知识生成，非实时文献检索，重要结论请核对原始文献。';

function normalizePosts(data: unknown): BlogPost[] | null {
  const posts = (data as { posts?: unknown })?.posts;
  if (!Array.isArray(posts)) return null;
  const list = posts
    .filter((p): p is Record<string, unknown> => !!p && typeof p === 'object' && typeof (p as any).title === 'string' && typeof (p as any).body === 'string')
    .map(p => ({
      title: String(p.title),
      tags: Array.isArray(p.tags) ? (p.tags as unknown[]).filter((t): t is string => typeof t === 'string') : [],
      summary: typeof p.summary === 'string' ? p.summary : '',
      body: String(p.body),
    }));
  return list.length ? list : null;
}

function parseContent(content: string, status: string | undefined) {
  const idx = content.indexOf('```json');
  let intro = (idx < 0 ? content : content.slice(0, idx)).trim();
  let posts: BlogPost[] | null = null;
  if (idx >= 0) {
    const end = content.indexOf('```', idx + 7);
    if (end >= 0 || status === 'done') {
      const raw = content.slice(idx + 7, end >= 0 ? end : undefined);
      try { posts = normalizePosts(JSON.parse(raw)); } catch {}
    }
  } else if (status === 'done' && content.trim()) {
    try { posts = normalizePosts(JSON.parse(content)); } catch {}
  }
  if (posts && idx < 0) intro = '';
  return { intro, posts };
}

const wordCount = (body: string) => body.replace(/\s+/g, '').length;

export default function KnowledgeBlog() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();
  const [jobId, setJobId] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [topic, setTopic] = useState('');
  const [extra, setExtra] = useState('');
  const [level, setLevel] = useState('deep');
  const [formError, setFormError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [activeTag, setActiveTag] = useState<string | null>(null);
  const [readingIdx, setReadingIdx] = useState<number | null>(null);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === KIND);
    const running = mine.filter(j => j.status === 'running');
    if (running.length) setJobId(running[running.length - 1].id);
    else if (mine.length) setJobId(mine[mine.length - 1].id);
    else void restoreLatest(KIND);
  }, [jobs, jobId, restoreLatest]);

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setModalOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [modalOpen]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';
  const content = job?.content || '';
  const status = job?.status;

  const { intro, posts } = useMemo(() => parseContent(content, status), [content, status]);
  const formatError = status === 'done' && !posts;

  const visible = useMemo(() => {
    if (!posts) return [];
    const q = search.trim().toLowerCase();
    return posts
      .map((p, i) => ({ p, i }))
      .filter(({ p }) =>
        (!q || p.title.toLowerCase().includes(q) || p.summary.toLowerCase().includes(q)) &&
        (!activeTag || p.tags.includes(activeTag))
      );
  }, [posts, search, activeTag]);

  const tagCounts = useMemo(() => {
    const m = new Map<string, number>();
    (posts || []).forEach(p => p.tags.forEach(t => m.set(t, (m.get(t) || 0) + 1)));
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1]);
  }, [posts]);

  const totalWords = useMemo(() => (posts || []).reduce((s, p) => s + wordCount(p.body), 0), [posts]);

  const submit = useCallback(async () => {
    if (!topic.trim()) { setFormError('请先填写「研究方向」，例如：钙钛矿太阳能电池的界面钝化策略。'); return; }
    setFormError(null);
    try {
      const id = await start(KIND, {
        topic: topic.trim(), extra, level,
        model_override: modelOverride === 'auto' ? null : modelOverride,
      });
      setJobId(id);
      setModalOpen(false);
      setReadingIdx(null);
      setActionError(null);
    } catch (e: any) {
      setFormError(e?.message || '无法连接后端服务，请确认后端已启动。');
    }
  }, [topic, extra, level, modelOverride, start]);

  const retry = useCallback(async () => {
    if (!job) return;
    setActionError(null);
    const p = job.payload || {};
    try {
      const id = await start(KIND, {
        topic: p.topic ?? topic, extra: p.extra ?? extra, level: p.level ?? level,
        model_override: p.model_override ?? (modelOverride === 'auto' ? null : modelOverride),
      });
      setJobId(id);
      setReadingIdx(null);
    } catch (e: any) {
      setActionError(e?.message || '无法连接后端服务，请确认后端已启动。');
    }
  }, [job, topic, extra, level, modelOverride, start]);

  const toggleTag = (t: string) => {
    setActiveTag(prev => (prev === t ? null : t));
    setReadingIdx(null);
  };

  const reading = readingIdx !== null && posts ? posts[readingIdx] : null;
  const readPos = reading ? visible.findIndex(v => v.i === readingIdx) : -1;
  const prev = readPos > 0 ? visible[readPos - 1] : null;
  const next = readPos >= 0 && readPos < visible.length - 1 ? visible[readPos + 1] : null;

  const filterLabel = activeTag ? `标签筛选：${activeTag}` : search.trim() ? `搜索：${search.trim()}` : '未筛选';

  return (
    <div className="blog-root">
      <nav className="blog-nav">
        <div className="blog-brand">
          <span className="blog-brand-name">前沿随笔 · 知识前沿</span>
          <span className="blog-brand-sub">基于模型知识的学科专栏</span>
        </div>
        <div className="blog-nav-right">
          <div className="blog-search">
            <Icon name="search" size={14} />
            <input
              type="text"
              placeholder="搜索文章"
              value={search}
              onChange={e => { setSearch(e.target.value); setReadingIdx(null); }}
            />
          </div>
          <button className="blog-new-btn" type="button" onClick={() => { setFormError(null); setModalOpen(true); }}>
            <Icon name="plus" size={14} /> 新随笔
          </button>
        </div>
      </nav>

      <div className="blog-body">
        <main className="blog-main">
          {job && (
            <div className="blog-statusbar">
              <span className={`blog-badge ${job.status}`}>{jobStatusLabel(job.status)}</span>
              {job.model && <span className="blog-status-model">{job.model}</span>}
              <span className="blog-status-spacer" />
              {running && (
                <button className="blog-btn" type="button" onClick={() => void cancel(job.id)}>取消任务</button>
              )}
              {(job.status === 'error' || job.status === 'cancelled' || job.status === 'timeout') && (
                <button className="blog-btn" type="button" onClick={() => void retry()}>
                  <Icon name="refresh" size={13} /> 重试
                </button>
              )}
              {job.artifacts.map(a => (
                <a key={a.url} className="blog-btn" href={artifactUrl(a.url)} download={a.name}>
                  <Icon name="doc" size={13} /> 下载 {a.name}
                </a>
              ))}
            </div>
          )}

          {actionError && <div className="blog-error">{actionError}</div>}
          {job?.error && <div className="blog-error">{job.error}</div>}

          {job?.reasoning && (
            <details className="blog-reasoning">
              <summary><Icon name="agent" size={13} /> 推理过程</summary>
              <div className="blog-reasoning-content">{job.reasoning}</div>
            </details>
          )}

          {formatError && (
            <div className="blog-card blog-format-error">
              <div className="blog-error">模型返回格式异常，未能解析出随笔列表。以下为模型原始输出：</div>
              <pre className="blog-raw">{content}</pre>
            </div>
          )}

          {running && !posts && (
            <>
              {intro && <div className="blog-notice">{intro}</div>}
              <div className="blog-notice">正在生成随笔，请稍候……</div>
              {[0, 1, 2].map(i => (
                <div className="blog-card blog-skeleton" key={i}>
                  <div className="blog-sk-line w60" />
                  <div className="blog-sk-line w100" />
                  <div className="blog-sk-line w80" />
                  <div className="blog-sk-line w40" />
                </div>
              ))}
            </>
          )}

          {job?.status === 'cancelled' && !posts && <div className="blog-notice">任务已取消，可点击「重试」重新生成。</div>}

          {job?.status === 'timeout' && !posts && (
            <div className="blog-error">
              {job.error || '任务超时未返回，可点击「重试」重新生成（后端已自动收口，不会继续占用算力）。'}
            </div>
          )}

          {reading && (
            <article className="blog-card blog-article">
              <button className="blog-back" type="button" onClick={() => setReadingIdx(null)}>
                <Icon name="arrow" size={13} className="blog-back-icon" /> 返回文章列表
              </button>
              <h1 className="blog-article-title">{reading.title}</h1>
              <div className="blog-meta">
                <span className="blog-column-badge">AI 前沿专栏</span>
                <span className="blog-meta-item">{wordCount(reading.body)} 字</span>
              </div>
              <BlogMarkdown text={reading.body} />
              {reading.tags.length > 0 && (
                <div className="blog-article-tags">
                  {reading.tags.map(t => (
                    <button key={t} type="button" className={`blog-tag ${activeTag === t ? 'active' : ''}`} onClick={() => toggleTag(t)}>
                      {t}
                    </button>
                  ))}
                </div>
              )}
              <div className="blog-pager">
                {prev ? (
                  <button className="blog-pager-link" type="button" onClick={() => setReadingIdx(prev.i)}>
                    上一篇：{prev.p.title}
                  </button>
                ) : <span className="blog-pager-none">没有上一篇了</span>}
                {next ? (
                  <button className="blog-pager-link" type="button" onClick={() => setReadingIdx(next.i)}>
                    下一篇：{next.p.title}
                  </button>
                ) : <span className="blog-pager-none">没有下一篇了</span>}
              </div>
              <div className="blog-disclaimer">{DISCLAIMER}</div>
            </article>
          )}

          {!reading && posts && (
            <>
              {visible.length === 0 && (
                <div className="blog-card blog-empty">没有匹配的文章，试试调整搜索词或取消标签筛选。</div>
              )}
              {visible.map(({ p, i }) => (
                <div className="blog-card blog-post" key={i}>
                  <button className="blog-post-title" type="button" onClick={() => setReadingIdx(i)}>{p.title}</button>
                  {p.summary && <p className="blog-post-summary">{p.summary}</p>}
                  <div className="blog-meta">
                    <span className="blog-column-badge">AI 前沿专栏</span>
                    {p.tags.map(t => (
                      <button key={t} type="button" className={`blog-tag ${activeTag === t ? 'active' : ''}`} onClick={() => toggleTag(t)}>
                        {t}
                      </button>
                    ))}
                    <span className="blog-meta-item">{wordCount(p.body)} 字</span>
                  </div>
                </div>
              ))}
            </>
          )}

          {!job && (
            <div className="blog-card blog-empty">
              <p>专栏还没有随笔。输入一个研究方向，让模型为你撰写一组知识前沿随笔。</p>
              <button className="blog-new-btn" type="button" onClick={() => { setFormError(null); setModalOpen(true); }}>
                <Icon name="plus" size={14} /> 写第一篇随笔
              </button>
            </div>
          )}
        </main>

        <aside className="blog-side">
          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="bell" size={14} /> 公告</div>
            <p className="blog-side-text">{intro || DISCLAIMER}</p>
            {intro && <p className="blog-side-text blog-side-faint">{DISCLAIMER}</p>}
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="grid" size={14} /> 标签云</div>
            {tagCounts.length === 0 ? (
              <p className="blog-side-text blog-side-faint">生成随笔后，这里会展示全部标签。</p>
            ) : (
              <div className="blog-tagcloud">
                {tagCounts.map(([t, c]) => (
                  <button key={t} type="button" className={`blog-tag ${activeTag === t ? 'active' : ''}`} onClick={() => toggleTag(t)}>
                    {t} <span className="blog-tag-count">{c}</span>
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="chart" size={14} /> 统计</div>
            <div className="blog-stats">
              <div className="blog-stat-row"><span>随笔</span><b>{posts?.length || 0} 篇</b></div>
              <div className="blog-stat-row"><span>总字数</span><b>{totalWords} 字</b></div>
              <div className="blog-stat-row"><span>当前列表</span><b>{visible.length} 篇</b></div>
              <div className="blog-stat-row"><span>筛选</span><b className="blog-stat-filter">{filterLabel}</b></div>
            </div>
          </div>
        </aside>
      </div>

      {modalOpen && (
        <div
          className="blog-modal-mask"
          onMouseDown={e => { if (e.target === e.currentTarget) setModalOpen(false); }}
        >
          <div className="blog-modal" role="dialog" aria-modal="true" aria-label="新随笔">
            <div className="blog-modal-head">
              <span className="blog-modal-title"><Icon name="edit" size={16} /> 新随笔</span>
              <button className="blog-modal-close" type="button" aria-label="关闭" onClick={() => setModalOpen(false)}>
                <Icon name="close" size={16} />
              </button>
            </div>
            <div className="blog-field-label">研究方向（必填）</div>
            <input
              className="blog-input"
              placeholder="例如：钙钛矿太阳能电池的界面钝化策略"
              value={topic}
              onChange={e => setTopic(e.target.value)}
            />
            <div className="blog-field-label">补充要求（可选）</div>
            <textarea
              className="blog-textarea"
              rows={3}
              placeholder="例如：侧重近三年的方法演进，面向研究生读者……"
              value={extra}
              onChange={e => setExtra(e.target.value)}
            />
            <div className="blog-modal-toolbar">
              <ReasoningDropdown level={level} onChange={setLevel} />
              <span className="blog-model-hint">
                模型：{modelOverride === 'auto' ? '自动调度' : modelOverride === 'fast' ? 'qwen3:4b' : 'deepseek-r1:7b'}
              </span>
            </div>
            {formError && <div className="blog-error">{formError}</div>}
            <div className="blog-modal-foot">
              <button className="blog-btn" type="button" onClick={() => setModalOpen(false)}>取消</button>
              <button className="blog-new-btn" type="button" disabled={running} onClick={() => void submit()}>
                <Icon name="send" size={14} /> {running ? '已有任务运行中……' : '开始生成'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}