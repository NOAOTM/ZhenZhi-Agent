'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { artifactUrl, jobStatusLabel } from '@/lib/api';
import { useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import { Icon } from '../Icons';
import './food.css';

interface FoodNote {
  title: string;
  body: string;
  tags: string[];
  price: number;
  rating: number;
  cover: string;
}

const COVERS = ['noodles', 'roast', 'hotpot', 'dumplings', 'snacks', 'rice', 'dessert', 'bbq'];
const LIKES_KEY = 'keyan-food-likes';
const EXAMPLES = [
  '河北大学本部 人均30 想吃辣',
  '保定市区 人均50 聚餐 不吃辣',
  '学校附近 人均15 早餐 出餐快',
];
const AVATAR_COLOR: Record<string, string> = {
  noodles: '#e8a33d', roast: '#c0392b', hotpot: '#e74c3c', dumplings: '#7f8fa6',
  snacks: '#d4a017', rice: '#a0522d', dessert: '#e91e63', bbq: '#b03a2e', text: '#5b6ee1',
};

function normalizeNote(raw: any): FoodNote {
  const tags = Array.isArray(raw?.tags) ? raw.tags.filter((t: unknown) => typeof t === 'string') : [];
  const cover = typeof raw?.cover === 'string' && raw.cover ? raw.cover : 'text';
  const rating = Math.min(5, Math.max(1, Math.round(Number(raw?.rating) || 3)));
  return {
    title: typeof raw?.title === 'string' ? raw.title : '未命名笔记',
    body: typeof raw?.body === 'string' ? raw.body : '',
    tags,
    price: Number(raw?.price) || 0,
    rating,
    cover,
  };
}

function parseFood(content: string, done: boolean) {
  const idx = content.indexOf('```json');
  const summary = (idx < 0 ? content : content.slice(0, idx)).trim();
  if (idx < 0) return { summary, notes: null as FoodNote[] | null, parseError: done };
  const after = content.slice(idx + 7);
  const close = after.indexOf('```');
  const closed = close >= 0;
  const jsonStr = closed ? after.slice(0, close) : after;
  if (!closed && !done) return { summary, notes: null as FoodNote[] | null, parseError: false };
  try {
    const obj = JSON.parse(jsonStr);
    if (!Array.isArray(obj?.notes)) return { summary, notes: null as FoodNote[] | null, parseError: done };
    return { summary, notes: obj.notes.map(normalizeNote) as FoodNote[], parseError: false };
  } catch {
    return { summary, notes: null as FoodNote[] | null, parseError: done };
  }
}

function Heart({ filled }: { filled: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill={filled ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 21.2l7.8-7.8 1-1a5.5 5.5 0 0 0 0-7.8z" />
    </svg>
  );
}

function Stars({ rating }: { rating: number }) {
  return (
    <span className="food-stars" aria-label={`评分 ${rating} / 5`}>
      {[1, 2, 3, 4, 5].map(i => (
        <svg key={i} width="14" height="14" viewBox="0 0 24 24" fill={i <= rating ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 2l3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1L12 2z" />
        </svg>
      ))}
    </span>
  );
}

function NoteCard({ note, index, liked, onLike, onOpen }: {
  note: FoodNote; index: number; liked: boolean;
  onLike: (i: number) => void; onOpen: (i: number) => void;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  const isText = note.cover === 'text' || imgFailed || !COVERS.includes(note.cover);
  const letter = (note.cover || 't').charAt(0).toUpperCase();
  const color = AVATAR_COLOR[note.cover] || '#5b6ee1';
  return (
    <article className={`food-card ${isText ? 'text-card' : ''}`} onClick={() => onOpen(index)}>
      {!isText && (
        <img
          className="food-cover"
          src={`/food/${note.cover}.jpg`}
          alt={note.title}
          loading="lazy"
          onError={() => setImgFailed(true)}
        />
      )}
      {isText && <p className="food-card-excerpt">{note.body || note.title}</p>}
      <div className="food-card-body">
        <h3 className="food-card-title">{note.title}</h3>
        <div className="food-card-foot">
          <span className="food-avatar" style={{ background: color }}>{letter}</span>
          <span className="food-author">AI 美食笔记</span>
          <button
            type="button"
            className={`food-like ${liked ? 'liked' : ''}`}
            onClick={e => { e.stopPropagation(); onLike(index); }}
            aria-label={liked ? '取消点赞' : '点赞'}
          >
            <Heart filled={liked} />
            <span>{liked ? 1 : 0}</span>
          </button>
        </div>
      </div>
    </article>
  );
}

export default function FoodFeed() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();
  const [topic, setTopic] = useState('');
  const [level, setLevel] = useState('deep');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeTag, setActiveTag] = useState('综合');
  const [panelOpen, setPanelOpen] = useState(true);
  const [selected, setSelected] = useState<number | null>(null);
  const [likes, setLikes] = useState<Record<string, boolean>>({});

  useEffect(() => {
    try {
      const raw = localStorage.getItem(LIKES_KEY);
      if (raw) setLikes(JSON.parse(raw));
    } catch {}
  }, []);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === 'food');
    const running = mine.filter(j => j.status === 'running');
    if (running.length) setJobId(running[running.length - 1].id);
    else if (mine.length) setJobId(mine[mine.length - 1].id);
    else void restoreLatest('food');
  }, [jobs, jobId, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';
  const done = job?.status === 'done';
  const parsed = useMemo(() => parseFood(job?.content ?? '', done), [job?.content, done]);
  const notes = parsed.notes;

  const tags = useMemo(() => {
    const set = new Set<string>();
    (notes ?? []).forEach(n => n.tags.forEach(t => set.add(t)));
    return Array.from(set);
  }, [notes]);

  const visible = useMemo(() => {
    const all = (notes ?? []).map((n, i) => ({ n, i }));
    return activeTag === '综合' ? all : all.filter(x => x.n.tags.includes(activeTag));
  }, [notes, activeTag]);

  const runPayload = useCallback(async (payload: Record<string, unknown>) => {
    setError(null);
    setSelected(null);
    setActiveTag('综合');
    try {
      const id = await start('food', payload);
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [start]);

  const submit = useCallback(() => {
    if (!topic.trim()) { setError('请先输入搜索内容，例如地点、预算或口味。'); return; }
    const override = modelOverride === 'auto' ? null : modelOverride;
    void runPayload({ topic: topic.trim(), extra: '', level, model_override: override });
  }, [topic, level, modelOverride, runPayload]);

  const toggleLike = useCallback((index: number) => {
    if (!jobId) return;
    const key = `${jobId}:${index}`;
    setLikes(prev => {
      const next = { ...prev, [key]: !prev[key] };
      try { localStorage.setItem(LIKES_KEY, JSON.stringify(next)); } catch {}
      return next;
    });
  }, [jobId]);

  useEffect(() => {
    if (selected === null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setSelected(null); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selected]);

  const selNote = selected !== null && notes ? notes[selected] : null;
  const selLiked = selected !== null && jobId ? !!likes[`${jobId}:${selected}`] : false;
  const showSkeletons = running && !notes;

  return (
    <div className={`food-root ${panelOpen ? 'with-ai' : ''}`}>
      <div className="food-top">
        <form
          className="food-search"
          onSubmit={e => { e.preventDefault(); submit(); }}
        >
          <Icon name="search" size={16} className="food-search-icon" />
          <input
            className="food-search-input"
            placeholder="搜索美食笔记：地点 / 预算 / 口味"
            value={topic}
            onChange={e => setTopic(e.target.value)}
          />
          <button className="food-search-btn" type="submit" aria-label="搜索" disabled={running}>
            <Icon name="arrow" size={16} />
          </button>
        </form>
      </div>

      <div className="food-chips">
        <div className="food-chips-left">
          {['综合', ...tags].map(t => (
            <button
              key={t}
              type="button"
              className={`food-chip ${activeTag === t ? 'active' : ''}`}
              onClick={() => setActiveTag(t)}
            >
              {t}
            </button>
          ))}
        </div>
        <div className="food-chips-right">
          <ReasoningDropdown level={level} onChange={setLevel} />
          <button
            type="button"
            className={`food-chip food-ai-toggle ${panelOpen ? 'active' : ''}`}
            onClick={() => setPanelOpen(o => !o)}
          >
            <Icon name="sparkle" size={14} /> AI 总结
          </button>
        </div>
      </div>

      {error && <div className="food-error">{error}</div>}

      {job && (
        <div className="food-status">
          <span className={`food-badge ${job.status}`}>
            {running ? '生成中' : done ? '已完成' : jobStatusLabel(job.status)}
          </span>
          {job.model && <span className="food-status-model">{job.model}</span>}
          <span className="food-status-spacer" />
          {running && (
            <button className="food-btn" type="button" onClick={() => void cancel(job.id)}>取消任务</button>
          )}
          {(job.status === 'error' || job.status === 'timeout') && (
            <button className="food-btn" type="button" onClick={() => void runPayload(job.payload)}>重试</button>
          )}
          {done && job.artifacts.map(a => (
            <a key={a.url} className="food-btn" href={artifactUrl(a.url)} download={a.name}>
              <Icon name="doc" size={14} /> 下载 {a.name}
            </a>
          ))}
        </div>
      )}

      {job?.error && <div className="food-error">{job.error}</div>}

      {done && parsed.parseError && (
        <div className="food-error">
          <div>模型返回格式异常，无法解析笔记列表。</div>
          <details className="food-raw">
            <summary>查看原始返回</summary>
            <pre>{job?.content}</pre>
          </details>
        </div>
      )}

      <div className="food-body">
        <div className="food-main">
          {!job && (
            <div className="food-guide">
              <span className="food-guide-icon"><Icon name="sparkle" size={22} /></span>
              <h2 className="food-guide-title">发现附近的好味道</h2>
              <p className="food-guide-desc">输入地点、预算或口味，AI 为你生成一屏美食笔记。推荐基于模型知识，营业信息请以实际为准。</p>
              <div className="food-guide-examples">
                {EXAMPLES.map(p => (
                  <button key={p} type="button" className="food-example" onClick={() => setTopic(p)}>{p}</button>
                ))}
              </div>
            </div>
          )}

          {showSkeletons && (
            <div className="food-masonry">
              {Array.from({ length: 8 }).map((_, i) => (
                <div key={i} className="food-skeleton">
                  <div className="food-skeleton-img" />
                  <div className="food-skeleton-line" />
                  <div className="food-skeleton-line short" />
                </div>
              ))}
            </div>
          )}

          {notes && notes.length === 0 && !running && (
            <div className="food-empty">本次没有生成笔记，换个说法再试试。</div>
          )}

          {notes && notes.length > 0 && (
            visible.length === 0 ? (
              <div className="food-empty">该标签下暂无笔记。</div>
            ) : (
              <div className="food-masonry">
                {visible.map(({ n, i }) => (
                  <NoteCard
                    key={`${jobId}-${i}`}
                    note={n}
                    index={i}
                    liked={!!likes[`${jobId}:${i}`]}
                    onLike={toggleLike}
                    onOpen={setSelected}
                  />
                ))}
              </div>
            )
          )}

          {job?.status === 'cancelled' && !notes && (
            <div className="food-empty">任务已取消。</div>
          )}
          {job?.status === 'timeout' && !notes && (
            <div className="food-empty">
              {job.error || '任务超时未返回，可点击「重试」重新生成（后端已自动收口，不会继续占用算力）。'}
            </div>
          )}
        </div>

        {panelOpen && (
          <aside className="food-ai">
            <div className="food-ai-head">
              <span className="food-ai-title"><Icon name="sparkle" size={16} /> 美食 AI</span>
              <button type="button" className="food-ai-close" aria-label="关闭面板" onClick={() => setPanelOpen(false)}>
                <Icon name="close" size={16} />
              </button>
            </div>
            <div className="food-ai-status">
              {running ? (
                <><span className="food-spin" /> AI 正在总结 {notes?.length ?? 0} 篇笔记…</>
              ) : done ? (
                <>AI 总结 {notes?.length ?? 0} 篇笔记生成</>
              ) : job ? (
                <>任务结束</>
              ) : (
                <>等待搜索</>
              )}
            </div>
            <div className="food-ai-summary">
              {parsed.summary || (running ? '正在等待模型响应……' : '提交搜索后，这里会实时展示 AI 攻略摘要。')}
              {running && <span className="food-cursor" />}
            </div>
            <div className="food-ai-foot">
              <button
                className="food-btn food-regen"
                type="button"
                disabled={running || !job}
                onClick={() => job && void runPayload(job.payload)}
              >
                <Icon name="refresh" size={14} /> 重新生成
              </button>
              <p className="food-ai-disclaimer">内容由 AI 基于模型知识生成，价格与营业信息请以实际为准。</p>
            </div>
          </aside>
        )}
      </div>

      {selNote && selected !== null && (
        <div
          className="food-modal-mask"
          onMouseDown={e => { if (e.target === e.currentTarget) setSelected(null); }}
        >
          <div className="food-modal" role="dialog" aria-modal="true">
            <button type="button" className="food-modal-close" aria-label="关闭" onClick={() => setSelected(null)}>
              <Icon name="close" size={18} />
            </button>
            {selNote.cover !== 'text' && COVERS.includes(selNote.cover) && (
              <img className="food-modal-cover" src={`/food/${selNote.cover}.jpg`} alt={selNote.title} />
            )}
            <div className="food-modal-body">
              <h2 className="food-modal-title">{selNote.title}</h2>
              <div className="food-modal-meta">
                <span className="food-price">人均 ¥{selNote.price}</span>
                <Stars rating={selNote.rating} />
              </div>
              <p className="food-modal-text">{selNote.body}</p>
              <div className="food-modal-tags">
                {selNote.tags.map(t => <span key={t} className="food-tag">#{t}</span>)}
              </div>
              <div className="food-modal-foot">
                <span className="food-avatar" style={{ background: AVATAR_COLOR[selNote.cover] || '#5b6ee1' }}>
                  {(selNote.cover || 't').charAt(0).toUpperCase()}
                </span>
                <span className="food-author">AI 美食笔记</span>
                <button
                  type="button"
                  className={`food-like ${selLiked ? 'liked' : ''}`}
                  onClick={() => toggleLike(selected)}
                >
                  <Heart filled={selLiked} />
                  <span>{selLiked ? 1 : 0}</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}