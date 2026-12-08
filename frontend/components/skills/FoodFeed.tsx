'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ApiError, FoodComment, FoodPost, FoodRankItem, FoodRankKind, GeneratedImage,
  addFoodComment, artifactUrl, createFoodPost, deleteFoodComment, deleteFoodPost,
  imageUrl, jobStatusLabel, listFoodComments, listFoodPosts, listFoodRankings,
  listImages, setFoodReaction,
} from '@/lib/api';
import { useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import { Icon } from '../Icons';
import FileAttach from './FileAttach';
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
const EXAMPLES = [
  '河北大学本部 人均30 想吃辣',
  '保定市区 人均50 聚餐 不吃辣',
  '学校附近 人均15 早餐 出餐快',
];
const AVATAR_COLOR: Record<string, string> = {
  noodles: '#e8a33d', roast: '#c0392b', hotpot: '#e74c3c', dumplings: '#7f8fa6',
  snacks: '#d4a017', rice: '#a0522d', dessert: '#e91e63', bbq: '#b03a2e', text: '#5b6ee1',
};
const RANK_TABS: { key: FoodRankKind; label: string }[] = [
  { key: 'likes', label: '点赞榜' },
  { key: 'favorites', label: '收藏榜' },
  { key: 'comments', label: '评论榜' },
];
const PIC_RE = /\.(png|jpe?g|webp)$/i;

function errText(e: unknown, fallback: string): string {
  return e instanceof ApiError ? `${e.message}（${e.hint}）` : fallback;
}

function splitTags(raw: string): string[] {
  return String(raw || '').split(/[,，\s]+/).map(t => t.replace(/^#/, '').trim()).filter(Boolean);
}

/** 封面可能是 /food/noodles.jpg、/api/images/xxx.png，或空（纯文字卡） */
function coverKey(cover: string): string {
  const m = /^\/food\/([a-z0-9_-]+)\.jpe?g$/i.exec(cover || '');
  return m ? m[1] : 'text';
}

function fmtAgo(ts: number): string {
  const sec = Date.now() / 1000 - (Number(ts) || 0);
  if (sec < 3600) return `${Math.max(1, Math.round(sec / 60))} 分钟前`;
  if (sec < 86400) return `${Math.round(sec / 3600)} 小时前`;
  if (sec < 86400 * 7) return `${Math.round(sec / 86400)} 天前`;
  const d = new Date((Number(ts) || 0) * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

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

function Star({ filled }: { filled: boolean }) {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill={filled ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 2l3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1L12 2z" />
    </svg>
  );
}

function Stars({ rating }: { rating: number }) {
  return (
    <span className="food-stars" aria-label={`评分 ${rating} / 5`}>
      {[1, 2, 3, 4, 5].map(i => <Star key={i} filled={i <= rating} />)}
    </span>
  );
}

function Avatar({ cover, label }: { cover: string; label: string }) {
  const key = coverKey(cover);
  const letter = (label || key || '我').trim().charAt(0).toUpperCase();
  return <span className="food-avatar" style={{ background: AVATAR_COLOR[key] || '#5b6ee1' }}>{letter}</span>;
}

/* ────────────────────────── 我的瀑布流卡片 ────────────────────────── */

function PostCard({ post, onOpen, onLike }: {
  post: FoodPost; onOpen: (id: string) => void; onLike: (p: FoodPost) => void;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  const isText = !post.cover || imgFailed;
  return (
    <article className={`food-card ${isText ? 'text-card' : ''}`} onClick={() => onOpen(post.id)}>
      {!isText && (
        <img
          className="food-cover"
          src={imageUrl(post.cover)}
          alt={post.title}
          loading="lazy"
          onError={() => setImgFailed(true)}
        />
      )}
      {isText && <p className="food-card-excerpt">{post.body || post.title}</p>}
      <div className="food-card-body">
        <h3 className="food-card-title">
          {post.source === 'ai' && <span className="food-src-badge">AI</span>}
          {post.title}
        </h3>
        <div className="food-card-foot">
          <Avatar cover={post.cover} label={post.author || '我'} />
          <span className="food-author">{post.author || '我'} · {fmtAgo(post.created_at)}</span>
          <button
            type="button"
            className={`food-like ${post.i_liked ? 'liked' : ''}`}
            onClick={e => { e.stopPropagation(); onLike(post); }}
            aria-label={post.i_liked ? `取消点赞，当前 ${post.like_count}` : `点赞，当前 ${post.like_count}`}
          >
            <Heart filled={post.i_liked} />
            <span>{post.like_count}</span>
          </button>
        </div>
      </div>
    </article>
  );
}

/* ────────────────────────── AI 推荐卡片 ────────────────────────── */

function NoteCard({ note, index, saved, onOpen, onSave }: {
  note: FoodNote; index: number; saved: boolean;
  onOpen: (i: number) => void; onSave: (i: number) => void;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  const hasPic = note.cover !== 'text' && COVERS.includes(note.cover) && !imgFailed;
  return (
    <article className={`food-card ${hasPic ? '' : 'text-card'}`} onClick={() => onOpen(index)}>
      {hasPic ? (
        <img className="food-cover" src={`/food/${note.cover}.jpg`} alt={note.title}
             loading="lazy" onError={() => setImgFailed(true)} />
      ) : (
        <p className="food-card-excerpt">{note.body || note.title}</p>
      )}
      <div className="food-card-body">
        <h3 className="food-card-title"><span className="food-src-badge">AI</span>{note.title}</h3>
        <div className="food-card-foot">
          <span className="food-price">人均 ¥{note.price}</span>
          <Stars rating={note.rating} />
          <span className="food-foot-spacer" />
          <button
            type="button"
            className={`food-save ${saved ? 'saved' : ''}`}
            onClick={e => { e.stopPropagation(); if (!saved) onSave(index); }}
            disabled={saved}
            aria-label={saved ? '已收录到我的瀑布流' : '存进我的瀑布流'}
          >
            <Icon name={saved ? 'check' : 'plus'} size={14} />
            {saved ? '已收录' : '存进瀑布流'}
          </button>
        </div>
      </div>
    </article>
  );
}

/* ────────────────────────── 排行榜 ────────────────────────── */

function RankPanel({ rankTick, onPick }: { rankTick: number; onPick: (id: string) => void }) {
  const [kind, setKind] = useState<FoodRankKind>('likes');
  const [rows, setRows] = useState<FoodRankItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setError(null);
    listFoodRankings(kind)
      .then(list => { if (alive) setRows(list); })
      .catch(e => { if (alive) { setRows([]); setError(errText(e, '排行榜读取失败，请确认后端已启动。')); } });
    return () => { alive = false; };
  }, [kind, rankTick]);

  return (
    <section className="food-panel">
      <div className="food-panel-head">
        <span className="food-panel-title"><Icon name="chart" size={15} /> 真实互动排行</span>
      </div>
      <div className="food-seg">
        {RANK_TABS.map(t => (
          <button key={t.key} type="button" className={`food-seg-btn ${kind === t.key ? 'active' : ''}`}
                  onClick={() => setKind(t.key)}>{t.label}</button>
        ))}
      </div>
      {error && <div className="food-panel-note">{error}</div>}
      {!error && rows && rows.length === 0 && (
        <div className="food-panel-note">还没有可排名的笔记：点赞、收藏或评论之后，这里就会出现真实名次。</div>
      )}
      {rows && rows.length > 0 && (
        <ol className="food-rank">
          {rows.map(r => (
            <li key={r.id}>
              <button type="button" className="food-rank-row" onClick={() => onPick(r.id)}>
                <span className={`food-rank-no ${r.rank <= 3 ? 'top' : ''}`}>{r.rank}</span>
                <span className="food-rank-title">{r.title}</span>
                <span className="food-rank-count">{r.count}</span>
              </button>
            </li>
          ))}
        </ol>
      )}
      <p className="food-panel-foot">名次只数数据库里的真实反应，与模型自报的「人气」无关。</p>
    </section>
  );
}

/* ────────────────────────── 发布 / 编辑封面 ────────────────────────── */

function Composer({ onClose, onCreated }: {
  onClose: () => void;
  onCreated: (p: FoodPost) => void;
}) {
  const { health } = useApp();
  const { jobs, start, cancel } = useJobs();
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [tags, setTags] = useState('');
  const [cover, setCover] = useState('');
  const [tab, setTab] = useState<'local' | 'mine' | 'gen'>('local');
  const [mine, setMine] = useState<GeneratedImage[]>([]);
  const [genPrompt, setGenPrompt] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const imageCfg = health?.config?.image;
  const configured = imageCfg?.configured !== false;

  // 出图任务挂在全局 jobs 上：关掉弹窗也继续跑，重新打开能看到进度与结果
  const imgJob = useMemo(() => Object.values(jobs)
    .filter(j => j.kind === 'image')
    .sort((a, b) => b.startedAt - a.startedAt)[0] || null, [jobs]);
  const genBusy = imgJob?.status === 'running';
  const genArt = imgJob
    ? imgJob.artifacts.filter(a => PIC_RE.test(a.url)).slice(-1)[0] || null
    : null;

  useEffect(() => {
    if (tab !== 'mine') return;
    listImages(24).then(setMine).catch(() => setMine([]));
  }, [tab]);

  const publish = useCallback(async () => {
    if (!title.trim()) { setError('标题不能为空。'); return; }
    setBusy(true);
    setError(null);
    try {
      const p = await createFoodPost({
        title: title.trim(), body: body.trim(), cover, tags: tags.trim(), source: 'user',
      });
      onCreated(p);
    } catch (e) {
      setError(errText(e, '发布失败，请确认后端已启动。'));
    } finally {
      setBusy(false);
    }
  }, [title, body, tags, cover, onCreated]);

  const runGen = useCallback(async () => {
    const text = genPrompt.trim();
    if (!text || genBusy) return;
    setError(null);
    try {
      await start('image', { prompt: text, negative_prompt: '文字, 水印, lowres' });
    } catch (e) {
      setError(errText(e, '无法提交生图任务，请确认后端已启动。'));
    }
  }, [genPrompt, genBusy, start]);

  return (
    <div className="food-modal-mask" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="food-modal" role="dialog" aria-modal="true" aria-label="发布美食笔记">
        <button type="button" className="food-modal-close" aria-label="关闭" onClick={onClose}>
          <Icon name="close" size={18} />
        </button>
        <div className="food-modal-body">
          <h2 className="food-modal-title">发布笔记</h2>
          {cover && (
            <img className="food-cover-preview" src={imageUrl(cover)} alt="封面预览"
                 onError={() => setCover('')} />
          )}
          <label className="food-field">
            <span className="food-label">标题（必填）</span>
            <input className="food-input" value={title} maxLength={120}
                   placeholder="例如：保定东风路 12 元一碗的牛肉板面"
                   onChange={e => setTitle(e.target.value)} />
          </label>
          <label className="food-field">
            <span className="food-label">正文</span>
            <textarea className="food-textarea" value={body} rows={5} maxLength={8000}
                      placeholder="位置、人均、排队情况、推荐菜……写清楚别人才能照着去"
                      onChange={e => setBody(e.target.value)} />
          </label>
          <label className="food-field">
            <span className="food-label">标签（逗号或空格分隔，最多 8 个）</span>
            <input className="food-input" value={tags} maxLength={200}
                   placeholder="河北大学, 人均20, 辣"
                   onChange={e => setTags(e.target.value)} />
          </label>

          <div className="food-field">
            <span className="food-label">封面</span>
            <div className="food-seg">
              <button type="button" className={`food-seg-btn ${tab === 'local' ? 'active' : ''}`}
                      onClick={() => setTab('local')}>本地素材</button>
              <button type="button" className={`food-seg-btn ${tab === 'mine' ? 'active' : ''}`}
                      onClick={() => setTab('mine')}>我的生图</button>
              <button type="button" className={`food-seg-btn ${tab === 'gen' ? 'active' : ''}`}
                      onClick={() => setTab('gen')}>AI 生图</button>
              {cover && (
                <button type="button" className="food-seg-btn food-clear" onClick={() => setCover('')}>
                  <Icon name="close" size={12} /> 清除封面
                </button>
              )}
            </div>
            {tab === 'local' && (
              <div className="food-cover-grid">
                {COVERS.map(c => {
                  const path = `/food/${c}.jpg`;
                  return (
                    <button key={c} type="button"
                            className={`food-cover-cell ${cover === path ? 'active' : ''}`}
                            onClick={() => setCover(path)} title={c}>
                      <img src={path} alt={c} loading="lazy" />
                    </button>
                  );
                })}
              </div>
            )}
            {tab === 'mine' && (
              mine.length === 0
                ? <div className="food-panel-note">还没有生成记录，去「AI 生图」建一张或先用本地素材。</div>
                : (
                  <div className="food-cover-grid">
                    {mine.map(im => (
                      <button key={im.id} type="button"
                              className={`food-cover-cell ${cover === im.url ? 'active' : ''}`}
                              onClick={() => setCover(im.url)} title={im.prompt}>
                        <img src={imageUrl(im.url)} alt={im.prompt} loading="lazy" />
                      </button>
                    ))}
                  </div>
                )
            )}
            {tab === 'gen' && (
              <div className="food-gen">
                {!configured && (
                  <div className="food-panel-note">
                    后端未配置 <code>IMAGE_BACKEND_URL</code>，本地 sd.cpp 没接入，暂时无法生图。
                  </div>
                )}
                <textarea className="food-textarea" rows={2} value={genPrompt} maxLength={800}
                          placeholder="描述封面画面，例如：俯拍一碗红油牛肉面，木质桌面，暖光，写实美食摄影"
                          onChange={e => setGenPrompt(e.target.value)} disabled={genBusy} />
                <div className="food-gen-actions">
                  <button className="food-btn is-primary" type="button"
                          disabled={genBusy || !genPrompt.trim() || !configured}
                          onClick={() => void runGen()}>
                    <Icon name="figure" size={14} /> {genBusy ? '正在生成…' : '生成封面'}
                  </button>
                  {genBusy && imgJob && (
                    <button className="food-btn" type="button" onClick={() => void cancel(imgJob.id)}>取消</button>
                  )}
                  <span className="food-gen-tip">纯 CPU 出图约 1~2 分钟，可以关掉弹窗，任务在后台继续。</span>
                </div>
                {imgJob && (imgJob.status === 'error' || imgJob.status === 'timeout') && (
                  <div className="food-panel-note">{imgJob.error || '生图未成功，换一段提示词再试。'}</div>
                )}
                {genArt && !genBusy && (
                  <div className="food-gen-result">
                    <img className="food-cover-preview" src={imageUrl(genArt.url)} alt="生成的封面" />
                    <button className="food-btn is-primary" type="button"
                            onClick={() => { setCover(genArt.url); setTab('mine'); }}>用这张做封面</button>
                  </div>
                )}
              </div>
            )}
          </div>

          {error && <div className="food-error">{error}</div>}
          <div className="food-modal-actions">
            <button className="food-btn" type="button" onClick={onClose}>取消</button>
            <button className="food-btn is-primary" type="button" disabled={busy}
                    onClick={() => void publish()}>
              {busy ? '发布中…' : '发布'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/* ────────────────────────── 笔记详情 + 评论区 ────────────────────────── */

function PostDetail({ post, onClose, onReact, onCounts, onDeleted }: {
  post: FoodPost;
  onClose: () => void;
  onReact: (p: FoodPost, kind: 'like' | 'fav') => void;
  onCounts: (id: string, n: number) => void;
  onDeleted: (id: string) => void;
}) {
  const [comments, setComments] = useState<FoodComment[] | null>(null);
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    listFoodComments(post.id)
      .then(list => { if (alive) setComments(list); })
      .catch(e => { if (alive) { setComments([]); setError(errText(e, '评论加载失败。')); } });
    return () => { alive = false; };
  }, [post.id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const send = useCallback(async () => {
    const content = text.trim();
    if (!content || busy) return;
    setBusy(true);
    setError(null);
    try {
      const c = await addFoodComment(post.id, content);
      setComments(prev => [...(prev || []), c]);
      onCounts(post.id, (post.comment_count + 1));
      setText('');
    } catch (e) {
      setError(errText(e, '评论发送失败。'));
    } finally {
      setBusy(false);
    }
  }, [text, busy, post.id, post.comment_count, onCounts]);

  const removeComment = useCallback(async (cid: string) => {
    try {
      await deleteFoodComment(cid);
      // 计数按「删完之后还剩几条」写回，不拿 post.comment_count 做减法：连续删两条时会算重
      const left = (comments || []).filter(c => c.id !== cid).length;
      setComments(prev => (prev || []).filter(c => c.id !== cid));
      onCounts(post.id, left);
    } catch (e) {
      setError(errText(e, '删除评论失败。'));
    }
  }, [post.id, comments, onCounts]);

  const drop = useCallback(async () => {
    if (!window.confirm(`删除笔记「${post.title}」？点赞与评论会一并删除，不可恢复。`)) return;
    setBusy(true);
    try {
      await deleteFoodPost(post.id);
      onDeleted(post.id);
      onClose();
    } catch (e) {
      setError(errText(e, '删除失败。'));
      setBusy(false);
    }
  }, [post, onDeleted, onClose]);

  const tags = splitTags(post.tags);
  const showCover = !!post.cover && !imgFailed;

  return (
    <div className="food-modal-mask" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="food-modal" role="dialog" aria-modal="true" aria-label={post.title}>
        <button type="button" className="food-modal-close" aria-label="关闭" onClick={onClose}>
          <Icon name="close" size={18} />
        </button>
        {showCover && (
          <img className="food-modal-cover" src={imageUrl(post.cover)} alt={post.title}
               onError={() => setImgFailed(true)} />
        )}
        <div className="food-modal-body">
          <h2 className="food-modal-title">
            {post.source === 'ai' && <span className="food-src-badge">AI</span>}
            {post.title}
          </h2>
          <div className="food-modal-meta">
            <Avatar cover={post.cover} label={post.author || '我'} />
            <span className="food-author">{post.author || '我'}</span>
            <span className="food-time">{fmtAgo(post.created_at)}</span>
            <span className="food-foot-spacer" />
            <span className="food-count"><Heart filled={post.i_liked} />{post.like_count}</span>
            <span className="food-count"><Star filled={post.i_faved} />{post.fav_count}</span>
          </div>
          <p className="food-modal-text">{post.body || '（这条笔记没有正文）'}</p>
          {tags.length > 0 && (
            <div className="food-modal-tags">{tags.map(t => <span key={t} className="food-tag">#{t}</span>)}</div>
          )}

          <div className="food-detail-actions">
            <button type="button" className={`food-act ${post.i_liked ? 'active' : ''}`}
                    onClick={() => onReact(post, 'like')}>
              <Heart filled={post.i_liked} /> {post.i_liked ? '已点赞' : '点赞'} {post.like_count}
            </button>
            <button type="button" className={`food-act ${post.i_faved ? 'active' : ''}`}
                    onClick={() => onReact(post, 'fav')}>
              <Star filled={post.i_faved} /> {post.i_faved ? '已收藏' : '收藏'} {post.fav_count}
            </button>
            {post.job_id && <span className="food-from-job">来自任务 {post.job_id}</span>}
            <span className="food-foot-spacer" />
            <button type="button" className="food-act is-danger" onClick={() => void drop()} disabled={busy}>
              <Icon name="trash" size={14} /> 删除笔记
            </button>
          </div>

          <div className="food-cmt-head">
            <span className="food-panel-title"><Icon name="bubble" size={15} /> 评论 {post.comment_count}</span>
          </div>
          {comments === null && <div className="food-panel-note">正在读取评论……</div>}
          {comments && comments.length === 0 && <div className="food-panel-note">还没有评论，占个楼。</div>}
          {comments?.map(c => (
            <div key={c.id} className="food-cmt">
              <div className="food-cmt-meta">
                <span className="food-author">{c.author || '我'}</span>
                <span className="food-time">{fmtAgo(c.created_at)}</span>
                <span className="food-foot-spacer" />
                <button type="button" className="food-cmt-del" onClick={() => void removeComment(c.id)}
                        aria-label="删除评论" title="删除这条评论">
                  <Icon name="trash" size={13} />
                </button>
              </div>
              <p className="food-cmt-text">{c.content}</p>
            </div>
          ))}
          <form className="food-cmt-form" onSubmit={e => { e.preventDefault(); void send(); }}>
            <input className="food-input" value={text} maxLength={2000}
                   placeholder="说点什么……" aria-label="评论内容"
                   onChange={e => setText(e.target.value)} />
            <button className="food-btn is-primary" type="submit" disabled={busy || !text.trim()}>发送</button>
          </form>
          {error && <div className="food-error">{error}</div>}
        </div>
      </div>
    </div>
  );
}

/* ────────────────────────── 主组件 ────────────────────────── */

export default function FoodFeed() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();
  const [tab, setTab] = useState<'feed' | 'ai'>('feed');
  const [kw, setKw] = useState('');
  const [q, setQ] = useState('');
  const [level, setLevel] = useState('deep');
  const [jobId, setJobId] = useState<string | null>(null);
  const [activeTag, setActiveTag] = useState('综合');
  const [rail, setRail] = useState<'rank' | 'ai' | 'none'>('rank');
  const [posts, setPosts] = useState<FoodPost[] | null>(null);
  const [feedUniverse, setFeedUniverse] = useState<FoodPost[] | null>(null);
  const [feedErr, setFeedErr] = useState<string | null>(null);
  const [rankTick, setRankTick] = useState(0);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [composerOpen, setComposerOpen] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  // AI 推荐的依据附件：只传 id，服务端抽片段，正文不出后端
  const [fileIds, setFileIds] = useState<string[]>([]);

  /* — 瀑布流：数据全部来自 /api/food/posts — */
  const loadFeed = useCallback(() => {
    setFeedErr(null);
    const tag = activeTag === '综合' ? '' : activeTag;
    // 一次请求拿「当前筛选结果」，一次请求拿「标签全集」：标签 chips 不能因为选中某个标签就缩成一个
    Promise.all([
      listFoodPosts({ q, tag, limit: 60 }),
      tag ? listFoodPosts({ q, limit: 100 }) : Promise.resolve(null),
    ])
      .then(([list, universe]) => {
        setPosts(list);
        if (universe) setFeedUniverse(universe);
      })
      .catch(e => { setPosts([]); setFeedErr(errText(e, '笔记列表读取失败，请确认后端已启动。')); });
  }, [q, activeTag]);

  useEffect(() => { loadFeed(); }, [loadFeed]);

  const patchPost = useCallback((id: string, next: Partial<FoodPost>) => {
    setPosts(prev => (prev || []).map(p => (p.id === id ? { ...p, ...next } : p)));
  }, []);

  const react = useCallback(async (p: FoodPost, kind: 'like' | 'fav') => {
    const on = kind === 'like' ? !p.i_liked : !p.i_faved;
    setFeedErr(null);
    try {
      const c = await setFoodReaction(p.id, kind, on);
      patchPost(p.id, kind === 'like'
        ? { i_liked: on, like_count: c.like_count }
        : { i_faved: on, fav_count: c.fav_count });
      setRankTick(t => t + 1);
    } catch (e) {
      setFeedErr(errText(e, '操作失败：点赞/收藏没有写进数据库。'));
    }
  }, [patchPost]);

  /** 新笔记同时进「当前筛选结果」和「标签全集」，否则选中某标签时它会凭空消失 */
  const absorb = useCallback((p: FoodPost) => {
    setPosts(prev => [p, ...(prev || [])]);
    setFeedUniverse(prev => (prev ? [p, ...prev] : prev));
    setRankTick(t => t + 1);
  }, []);

  const created = useCallback((p: FoodPost) => {
    absorb(p);
    setComposerOpen(false);
    setTab('feed');
  }, [absorb]);

  /* — AI 推荐：任务态仍挂在 jobs 上，切板块/刷新都不丢 — */
  useEffect(() => {
    if (tab !== 'ai' || jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === 'food');
    const running = mine.filter(j => j.status === 'running');
    if (running.length) setJobId(running[running.length - 1].id);
    else if (mine.length) setJobId(mine[mine.length - 1].id);
    else void restoreLatest('food');
  }, [tab, jobs, jobId, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';
  const done = job?.status === 'done';
  const parsed = useMemo(() => parseFood(job?.content ?? '', done), [job?.content, done]);
  const notes = parsed.notes;

  const aiTags = useMemo(() => {
    const set = new Set<string>();
    (notes ?? []).forEach(n => n.tags.forEach(t => set.add(t)));
    return Array.from(set);
  }, [notes]);

  const feedTags = useMemo(() => {
    const set = new Set<string>();
    (feedUniverse ?? posts ?? []).forEach(p => splitTags(p.tags).forEach(t => set.add(t)));
    return Array.from(set).slice(0, 12);
  }, [feedUniverse, posts]);

  const visible = useMemo(() => {
    const all = (notes ?? []).map((n, i) => ({ n, i }));
    return activeTag === '综合' ? all : all.filter(x => x.n.tags.includes(activeTag));
  }, [notes, activeTag]);

  const savedKeys = useMemo(() => {
    const set = new Set<string>();
    (feedUniverse ?? posts ?? []).forEach(p => { if (p.source === 'ai' && p.job_id) set.add(`${p.job_id}|${p.title}`); });
    return set;
  }, [feedUniverse, posts]);

  const runPayload = useCallback(async (payload: Record<string, unknown>) => {
    setError(null);
    setSelected(null);
    setActiveTag('综合');
    setRail('ai');
    try {
      setJobId(await start('food', payload));
    } catch (e) {
      setError(e instanceof ApiError ? `${e.message}（${e.hint}）`
        : '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [start]);

  const runTopic = useCallback((text: string) => {
    const override = modelOverride === 'auto' ? null : modelOverride;
    return runPayload({ topic: text, extra: '', level, file_ids: fileIds, model_override: override });
  }, [modelOverride, level, fileIds, runPayload]);

  const submit = useCallback(() => {
    const text = kw.trim();
    if (!text) { setError('请先输入内容：搜索自己的笔记，或描述地点/预算/口味让 AI 推荐。'); return; }
    if (tab === 'feed') { setQ(text); setActiveTag('综合'); return; }
    void runTopic(text);
  }, [kw, tab, runTopic]);

  const saveNote = useCallback(async (index: number) => {
    const n = notes?.[index];
    if (!n) return;
    setError(null);
    try {
      const p = await createFoodPost({
        title: n.title, body: n.body,
        cover: COVERS.includes(n.cover) ? `/food/${n.cover}.jpg` : '',
        tags: n.tags.join(','), source: 'ai', job_id: jobId || '',
      });
      absorb(p);
    } catch (e) {
      setError(errText(e, '收录失败，这条笔记还在模型输出里，没有进数据库。'));
    }
  }, [notes, jobId, absorb]);

  const detail = detailId ? (posts || []).find(p => p.id === detailId) || null : null;

  useEffect(() => {
    if (selected === null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setSelected(null); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selected]);

  const chips = tab === 'feed' ? feedTags : aiTags;
  const selNote = selected !== null && notes ? notes[selected] : null;
  const showSkeletons = running && !notes;

  return (
    <div className="food-root">
      <div className="food-top">
        <form className="food-search" onSubmit={e => { e.preventDefault(); submit(); }}>
          <Icon name="search" size={16} className="food-search-icon" />
          <input
            className="food-search-input"
            placeholder={tab === 'feed' ? '搜索我的笔记：标题 / 正文 / 店名' : '问 AI：地点 · 预算 · 口味，例如「河北大学 人均30 想吃辣」'}
            value={kw}
            onChange={e => setKw(e.target.value)}
          />
          <button className="food-search-btn" type="submit" aria-label={tab === 'feed' ? '搜索' : '让 AI 推荐'} disabled={running}>
            <Icon name={tab === 'feed' ? 'search' : 'sparkle'} size={16} />
          </button>
        </form>
        <button className="food-btn is-primary" type="button" onClick={() => setComposerOpen(true)}>
          <Icon name="plus" size={14} /> 发布笔记
        </button>
      </div>

      <div className="food-chips">
        <div className="food-chips-left">
          <div className="food-seg">
            <button type="button" className={`food-seg-btn ${tab === 'feed' ? 'active' : ''}`}
                    onClick={() => { setTab('feed'); setActiveTag('综合'); }}>
              <Icon name="grid" size={13} /> 我的瀑布流
            </button>
            <button type="button" className={`food-seg-btn ${tab === 'ai' ? 'active' : ''}`}
                    onClick={() => { setTab('ai'); setActiveTag('综合'); }}>
              <Icon name="sparkle" size={13} /> AI 推荐
            </button>
          </div>
          <button
            type="button"
            className={`food-chip ${activeTag === '综合' ? 'active' : ''}`}
            onClick={() => setActiveTag('综合')}
          >综合</button>
          {chips.map(t => (
            <button key={t} type="button" className={`food-chip ${activeTag === t ? 'active' : ''}`}
                    onClick={() => setActiveTag(t)}>
              #{t}
            </button>
          ))}
        </div>
        <div className="food-chips-right">
          {tab === 'ai' && <ReasoningDropdown level={level} onChange={setLevel} />}
          <button type="button" className={`food-chip ${rail === 'rank' ? 'active' : ''}`}
                  onClick={() => setRail(r => (r === 'rank' ? 'none' : 'rank'))}>
            <Icon name="chart" size={14} /> 排行榜
          </button>
          <button type="button" className={`food-chip ${rail === 'ai' ? 'active' : ''}`}
                  onClick={() => setRail(r => (r === 'ai' ? 'none' : 'ai'))}>
            <Icon name="sparkle" size={14} /> AI 总结
          </button>
        </div>
      </div>

      {(error || feedErr) && <div className="food-error">{error || feedErr}</div>}

      {tab === 'ai' && (
        <div className="food-attach">
          <FileAttach fileIds={fileIds} onChange={setFileIds} />
        </div>
      )}

      {tab === 'ai' && job && (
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

      {tab === 'ai' && job?.error && <div className="food-error">{job.error}</div>}

      {tab === 'ai' && done && parsed.parseError && (
        <div className="food-error">
          <div>模型返回格式异常，无法解析笔记列表。</div>
          <details className="food-raw">
            <summary>查看原始返回</summary>
            <pre>{job?.content}</pre>
          </details>
        </div>
      )}

      <div className={`food-body ${rail !== 'none' ? 'with-rail' : ''}`}>
        <div className="food-main">
          {tab === 'feed' && posts === null && (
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

          {tab === 'feed' && posts !== null && posts.length === 0 && (q || activeTag !== '综合') && (
            <div className="food-empty">
              <div>
                没有匹配{q ? `「${q}」` : ''}{activeTag !== '综合' ? ` #${activeTag}` : ''}的笔记。
              </div>
              <button className="food-btn" type="button" style={{ marginTop: 12 }}
                      onClick={() => { setKw(''); setQ(''); setActiveTag('综合'); }}>
                <Icon name="refresh" size={14} /> 清除筛选
              </button>
            </div>
          )}

          {tab === 'feed' && posts !== null && posts.length === 0 && !q && activeTag === '综合' && (
            <div className="food-guide">
              <span className="food-guide-icon"><Icon name="sparkle" size={22} /></span>
              <h2 className="food-guide-title">瀑布流还是空的</h2>
              <p className="food-guide-desc">
                自己写一条，或让 AI 推荐附近好吃的再「存进瀑布流」。点赞、收藏、评论都会落库，
                换设备登录同一个账号也还在。
              </p>
              <div className="food-guide-examples">
                <button type="button" className="food-example" onClick={() => setComposerOpen(true)}>
                  发布第一条评论笔记
                </button>
                <button type="button" className="food-example" onClick={() => { setTab('ai'); setRail('ai'); }}>
                  让 AI 推荐美食
                </button>
              </div>
            </div>
          )}

          {/* 标签过滤已在服务端完成，这里只需要处理「筛选后为空」 */}
          {tab === 'feed' && posts !== null && posts.length > 0 && (
            <div className="food-masonry">
              {posts.map(p => (
                <PostCard key={p.id} post={p} onLike={p2 => void react(p2, 'like')} onOpen={setDetailId} />
              ))}
            </div>
          )}

          {tab === 'ai' && !job && (
            <div className="food-guide">
              <span className="food-guide-icon"><Icon name="sparkle" size={22} /></span>
              <h2 className="food-guide-title">发现附近的好味道</h2>
              <p className="food-guide-desc">输入地点、预算或口味，AI 为你生成一屏美食笔记。推荐基于模型知识，营业信息请以实际为准。</p>
              <div className="food-guide-examples">
                {EXAMPLES.map(p => (
                  <button key={p} type="button" className="food-example"
                          onClick={() => { setKw(p); void runTopic(p); }}>{p}</button>
                ))}
              </div>
            </div>
          )}

          {tab === 'ai' && showSkeletons && (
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

          {tab === 'ai' && notes && notes.length === 0 && !running && (
            <div className="food-empty">本次没有生成笔记，换个说法再试试。</div>
          )}

          {tab === 'ai' && notes && notes.length > 0 && (
            visible.length === 0 ? (
              <div className="food-empty">该标签下暂无笔记。</div>
            ) : (
              <div className="food-masonry">
                {visible.map(({ n, i }) => (
                  <NoteCard
                    key={`${jobId}-${i}`}
                    note={n}
                    index={i}
                    saved={!!jobId && savedKeys.has(`${jobId}|${n.title}`)}
                    onOpen={setSelected}
                    onSave={idx => void saveNote(idx)}
                  />
                ))}
              </div>
            )
          )}

          {tab === 'ai' && job?.status === 'cancelled' && !notes && (
            <div className="food-empty">任务已取消。</div>
          )}
          {tab === 'ai' && job?.status === 'timeout' && !notes && (
            <div className="food-empty">
              {job.error || '任务超时未返回，可点击「重试」重新生成（后端已自动收口，不会继续占用算力）。'}
            </div>
          )}
        </div>

        {rail !== 'none' && (
          <aside className="food-rail">
            {rail === 'rank' && (
              <RankPanel rankTick={rankTick} onPick={id => { setDetailId(id); }} />
            )}
            {rail === 'ai' && (
              <section className="food-panel">
                <div className="food-panel-head">
                  <span className="food-panel-title"><Icon name="sparkle" size={15} /> 美食 AI</span>
                  <button type="button" className="food-ai-close" aria-label="关闭面板" onClick={() => setRail('none')}>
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
                  {parsed.summary || (running ? '正在等待模型响应……' : '在「AI 推荐」里提交搜索后，这里会实时展示 AI 攻略摘要。')}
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
                  <p className="food-ai-disclaimer">
                    {((job?.payload?.file_ids as string[] | undefined)?.length ?? 0) > 0
                      ? `本轮依据 ${((job!.payload.file_ids as string[]) || []).length} 个附件中抽出的片段生成，其余内容仍来自模型知识；价格与营业信息请以实际为准。`
                      : '内容由 AI 基于模型知识生成，价格与营业信息请以实际为准。'}
                  </p>
                </div>
              </section>
            )}
          </aside>
        )}
      </div>

      {composerOpen && <Composer onClose={() => setComposerOpen(false)} onCreated={created} />}

      {detail && (
        <PostDetail
          post={detail}
          onClose={() => setDetailId(null)}
          onReact={(p, kind) => void react(p, kind)}
          onCounts={(id, n) => { patchPost(id, { comment_count: n }); setRankTick(t => t + 1); }}
          onDeleted={id => {
            setPosts(prev => (prev || []).filter(p => p.id !== id));
            setFeedUniverse(prev => (prev ? prev.filter(p => p.id !== id) : prev));
            setRankTick(t => t + 1);
            setDetailId(null);
          }}
        />
      )}

      {selNote && (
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
              <h2 className="food-modal-title"><span className="food-src-badge">AI</span>{selNote.title}</h2>
              <div className="food-modal-meta">
                <span className="food-price">人均 ¥{selNote.price}</span>
                <Stars rating={selNote.rating} />
              </div>
              <p className="food-modal-text">{selNote.body}</p>
              <div className="food-modal-tags">
                {selNote.tags.map(t => <span key={t} className="food-tag">#{t}</span>)}
              </div>
              <div className="food-modal-foot">
                <span className="food-author">AI 美食笔记 · 未入库，点赞与排行只统计你自己的笔记</span>
                <span className="food-foot-spacer" />
                <button
                  type="button"
                  className="food-btn is-primary"
                  disabled={!!jobId && savedKeys.has(`${jobId}|${selNote.title}`)}
                  onClick={() => { void saveNote(selected!); setSelected(null); }}
                >
                  <Icon name="plus" size={14} />
                  {jobId && savedKeys.has(`${jobId}|${selNote.title}`) ? '已收录' : '存进瀑布流'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
