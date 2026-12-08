'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArxivCat, ArxivItem, ArxivRankItem, ArxivRankKind, ArxivSource, JobKind, artifactUrl,
  fetchArxivCite, fetchArxivItem, fetchArxivOverview, jobStatusLabel, listArxivCats,
  listArxivItems, listArxivRanking, refreshArxivCitations, syncArxiv, trackArxiv,
} from '@/lib/api';
import { JobRuntime, useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import { Icon } from '../Icons';
import BlogMarkdown from './blogMarkdown';
import FileAttach from './FileAttach';
import './blog.css';

/* ── 知识前沿：期刊门户 ───────────────────────────────────────────────────────
   本期目次/网络首发/过刊/榜单全部来自后端 arXiv 接口与站内真实点击，
   AI 专栏仍走原来的 jobs 通道（唯一变化是追踪模式只提交条目编号）。
   这样「数据」和「模型解读」分得很清楚：目次不会因模型瞎编而变脏，
   解读也不会因为前端能改请求体而塞进假论文。
   ─────────────────────────────────────────────────────────────────────────── */

interface BlogPost {
  title: string;
  tags: string[];
  summary: string;
  body: string;
}

type Tab = 'issue' | 'first' | 'archive' | 'rank' | 'ai';

const KIND: JobKind = 'knowledge-front';
const DISCLAIMER = '目次与引用信息来自 arXiv 官方接口与 OpenAlex；AI 专栏内容由模型依据这些条目撰写，重要结论请核对原始文献。';
const FIRST_DAYS = 7;
const MAX_TRACK = 8;

// 后端没起来时也要能把页面画出来，栏目清单和后端 CATEGORIES 保持一致
const FALLBACK_CATS: ArxivCat[] = [
  { key: 'cond-mat.mes-hall', label: '介观与量子输运' },
  { key: 'cond-mat.mtrl-sci', label: '功能材料' },
  { key: 'quant-ph', label: '量子物理' },
  { key: 'physics.optics', label: '光学与光子学' },
  { key: 'physics.chem-ph', label: '化学物理' },
  { key: 'physics.app-ph', label: '应用物理' },
  { key: 'cs.LG', label: '机器学习' },
  { key: 'cs.CV', label: '计算机视觉' },
];

const TABS: { key: Tab; label: string }[] = [
  { key: 'issue', label: '本期目次' },
  { key: 'first', label: '网络首发' },
  { key: 'archive', label: '过刊浏览' },
  { key: 'rank', label: '排行' },
  { key: 'ai', label: 'AI 专栏' },
];

const SOURCE_TEXT: Record<string, string> = {
  live: '实时抓取',
  recent: '库内结果（刚抓过）',
  // 刷新页面后展示的是库里上次抓到的目次，说「未抓取」会让人以为 40 条是假数据
  db: '库内快照',
  cache: '接口未响应，展示库内快照',
  none: '未抓取',
};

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
      try { posts = normalizePosts(JSON.parse(raw)); } catch { /* 保留原始输出给用户看 */ }
    }
  } else if (status === 'done' && content.trim()) {
    try { posts = normalizePosts(JSON.parse(content)); } catch { /* 同上 */ }
  }
  if (posts && idx < 0) intro = '';
  return { intro, posts };
}

const errText = (e: unknown, fallback: string) =>
  (e instanceof Error && e.message ? e.message : fallback);

const utcDay = (ts: number) => (ts > 0 ? new Date(ts * 1000).toISOString().slice(0, 10) : '—');

const utcMonth = (ts: number) => (ts > 0 ? new Date(ts * 1000).toISOString().slice(0, 7) : '');

function ago(ts: number) {
  if (!ts) return '尚未抓取';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return '刚刚';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}

const citeText = (n: number) => (n < 0 ? '未查' : `${n}`);

const splitTags = (s: string) => (s || '').split(',').map(t => t.trim()).filter(Boolean);

const wordCount = (body: string) => body.replace(/\s+/g, '').length;

// 栏目表是静态的，模块级缓存一次即可：每次进页面都重问一遍，只是在挤占限流额度
let catsPromise: Promise<ArxivCat[]> | null = null;
const loadCats = () => {
  if (!catsPromise) {
    catsPromise = listArxivCats()
      .then(r => (r.categories?.length ? r.categories : FALLBACK_CATS))
      .catch(() => {
        catsPromise = null; // 后端当时没起来，下次进来再问
        return FALLBACK_CATS;
      });
  }
  return catsPromise;
};

export default function KnowledgeBlog() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();

  // arXiv 侧
  const [cats, setCats] = useState<ArxivCat[]>(FALLBACK_CATS);
  const [cat, setCat] = useState(FALLBACK_CATS[0].key);
  const [tab, setTab] = useState<Tab>('issue');
  const [items, setItems] = useState<ArxivItem[]>([]);
  const [months, setMonths] = useState<{ month: string; count: number }[]>([]);
  const [monthSel, setMonthSel] = useState('');
  const [overview, setOverview] = useState({ count: 0, newest: 0, fetched_at: 0 });
  const [source, setSource] = useState<ArxivSource>('');
  const [q, setQ] = useState('');
  const [rankKind, setRankKind] = useState<ArxivRankKind>('pdf');
  const [rankRows, setRankRows] = useState<ArxivRankItem[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [citing, setCiting] = useState(false);
  const [rankTick, setRankTick] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [netErr, setNetErr] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  const [readId, setReadId] = useState<string | null>(null);
  // 榜单的行只有 id+标题+计数，点开时补取整条存这里，否则阅读页摘要一片空白
  const [extraDocs, setExtraDocs] = useState<Record<string, ArxivItem>>({});
  const [cite, setCite] = useState<{ id: string; text: string } | null>(null);
  const [copied, setCopied] = useState(false);

  // AI 专栏（原有 jobs 通道，字段与状态机一律不动）
  const [jobId, setJobId] = useState<string | null>(null);
  const [topicOpen, setTopicOpen] = useState(false);
  const [trackOpen, setTrackOpen] = useState(false);
  const [topic, setTopic] = useState('');
  const [extra, setExtra] = useState('');
  // 主题解读的依据附件（文献库 file_id）：正文不进前端，服务端自己抽片段
  const [fileIds, setFileIds] = useState<string[]>([]);
  const [trackNote, setTrackNote] = useState('');
  const [level, setLevel] = useState('deep');
  const [formError, setFormError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [aiReading, setAiReading] = useState<number | null>(null);

  const autoSynced = useRef<Set<string>>(new Set());
  const catLabel = useMemo(() => cats.find(c => c.key === cat)?.label || cat, [cats, cat]);
  const modelOf = useCallback(() => (modelOverride === 'auto' ? null : modelOverride), [modelOverride]);

  useEffect(() => {
    loadCats().then(list => { if (list.length) setCats(list); });
  }, []);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === KIND);
    const running = mine.filter(j => j.status === 'running');
    if (running.length) setJobId(running[running.length - 1].id);
    else if (mine.length) setJobId(mine[mine.length - 1].id);
    else void restoreLatest(KIND);
  }, [jobs, jobId, restoreLatest]);

  useEffect(() => {
    if (!topicOpen && !trackOpen) return;
    const onKey = (e: KeyboardEvent) => { setTopicOpen(false); setTrackOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [topicOpen, trackOpen]);

  const reloadList = useCallback((targetCat = cat, targetTab = tab, targetQ = q, targetMonth = monthSel) => {
    return listArxivItems({
      cat: targetCat,
      q: targetQ,
      month: targetTab === 'archive' ? targetMonth : '',
      days: targetTab === 'first' ? FIRST_DAYS : 0,
      limit: 40,
    });
  }, [cat, tab, q, monthSel]);

  const syncNow = useCallback(async (days: number) => {
    setSyncing(true);
    setNotice(null);
    setNetErr(null);
    try {
      const res = await syncArxiv(cat, { days, max_results: 40, force: true });
      setSource(res.source);
      if (res.items) setItems(res.items);
      if (res.overview) setOverview(res.overview);
      if (res.months) setMonths(res.months);
      if (!res.ok) setNotice(res.error || 'arXiv 未返回可用条目，下方展示的是库内已有目次。');
      return res;
    } catch (e) {
      setNetErr(errText(e, '抓取失败，请确认后端已启动。'));
      return null;
    } finally {
      setSyncing(false);
    }
  }, [cat]);

  // 切栏目/切页签/搜索：先读库（秒开），库里空的栏目自动抓一次
  useEffect(() => {
    if (tab === 'ai') return;
    let alive = true;
    if (tab === 'rank') {
      setListLoading(true);
      setNetErr(null);
      listArxivRanking(rankKind, cat, 10)
        .then(r => { if (alive) setRankRows(r.rows || []); })
        .catch(e => { if (alive) { setRankRows([]); setNetErr(errText(e, '榜单读取失败，请确认后端已启动。')); } })
        .finally(() => { if (alive) setListLoading(false); });
      return () => { alive = false; };
    }
    setListLoading(true);
    setNetErr(null);
    const timer = setTimeout(() => {
      reloadList()
        .then(list => {
          if (!alive) return;
          setItems(list);
          const key = `${cat}:${tab}:${q}:${monthSel}`;
          if (!list.length && !q && !autoSynced.current.has(key)) {
            autoSynced.current.add(key);
            void syncNow(tab === 'first' ? FIRST_DAYS : 0);
          }
        })
        .catch(e => { if (alive) setNetErr(errText(e, '目次读取失败，请确认后端已启动。')); })
        .finally(() => { if (alive) setListLoading(false); });
    }, q ? 260 : 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [cat, tab, q, monthSel, rankKind, reloadList, syncNow, reloadTick]);

  // 刊头的条数/最新投稿/期号都问后端要：列表接口有 40 条上限，前端数出来的不是全库
  const loadOverview = useCallback((targetCat = cat) => {
    fetchArxivOverview(targetCat)
      .then(r => {
        setOverview(r.overview);
        setMonths(r.months || []);
        setMonthSel(prev => (r.months?.some(m => m.month === prev) ? prev : (r.months?.[0]?.month || '')));
        setSource(prev => (!prev && r.overview?.count ? 'db' : prev));
      })
      .catch(() => { /* 后端没起来就保留上一次的值，页面不崩 */ });
  }, [cat]);

  useEffect(() => { loadOverview(); }, [loadOverview, reloadTick]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';
  const content = job?.content || '';
  const status = job?.status;
  const { intro, posts } = useMemo(() => parseContent(content, status), [content, status]);
  const formatError = status === 'done' && !posts;

  const aiVisible = useMemo(() => {
    if (!posts) return [];
    const kw = q.trim().toLowerCase();
    return posts
      .map((p, i) => ({ p, i }))
      .filter(({ p }) => !kw || p.title.toLowerCase().includes(kw) || p.summary.toLowerCase().includes(kw));
  }, [posts, q]);

  const shown = useMemo(() => {
    if (tab === 'archive' && monthSel) return items.filter(it => utcMonth(it.published) === monthSel);
    return items;
  }, [items, tab, monthSel]);

  const reading = useMemo(() => {
    if (!readId) return null;
    return shown.find(it => it.id === readId) || extraDocs[readId] || null;
  }, [shown, readId, extraDocs]);

  const stats = useMemo(() => {
    const cited = items.filter(i => i.citations >= 0);
    return {
      total: overview.count,
      listed: shown.length,
      cited: cited.length,
      reads: items.reduce((s, i) => s + i.read_count, 0),
      pdfs: items.reduce((s, i) => s + i.pdf_count, 0),
    };
  }, [items, shown.length, overview.count]);

  /* ── 交互：全部指向真实接口，点了就一定有反馈 ─────────────────────────── */

  /** 点击计数以服务端返回的「多少人做过」为准，前端不做 +1，免得连点虚增 */
  const bump = useCallback((id: string, kind: 'view' | 'pdf', count: number) => {
    const patch = (x: ArxivItem): ArxivItem => (x.id !== id ? x : kind === 'view'
      ? { ...x, read_count: count, i_read: true }
      : { ...x, pdf_count: count, i_pdfed: true });
    setItems(prev => prev.map(patch));
    setExtraDocs(prev => (prev[id] ? { ...prev, [id]: patch(prev[id]) } : prev));
  }, []);

  const openReader = useCallback((it: ArxivItem) => {
    setReadId(it.id);
    setCite(null);
    setCopied(false);
    trackArxiv(it.id, 'view')
      .then(res => { if (res.ok) bump(it.id, 'view', res.count ?? 0); })
      .catch(() => { /* 记不上点击不影响阅读 */ });
  }, [bump]);

  const openReaderById = useCallback((id: string) => {
    const hit = items.find(i => i.id === id);
    if (hit) { openReader(hit); return; }
    setNetErr(null);
    fetchArxivItem(id)
      .then(full => {
        setExtraDocs(prev => ({ ...prev, [id]: full }));
        openReader(full);
      })
      .catch(e => setNetErr(errText(e, '该条目尚未入库，请先抓取本期目次。')));
  }, [items, openReader]);

  const openPdf = useCallback((it: ArxivItem) => {
    window.open(it.pdf || `https://arxiv.org/pdf/${it.id}`, '_blank', 'noopener,noreferrer');
    trackArxiv(it.id, 'pdf')
      .then(res => {
        if (!res.ok) return;
        bump(it.id, 'pdf', res.count ?? 0);
        setRankTick(t => t + 1);
      })
      .catch(() => { /* 同上 */ });
  }, [bump]);

  const loadCite = useCallback(async (it: ArxivItem) => {
    if (cite?.id === it.id) { setCite(null); return; }
    setNetErr(null);
    try {
      const r = await fetchArxivCite(it.id);
      setCite({ id: r.id, text: r.cite });
      setCopied(false);
    } catch (e) {
      setNetErr(errText(e, '引用条目获取失败，请先抓取本期目次。'));
    }
  }, [cite]);

  const copyCite = useCallback(async () => {
    if (!cite) return;
    try {
      await navigator.clipboard.writeText(cite.text);
      setCopied(true);
    } catch {
      setCopied(false);
      setNotice('浏览器拒绝了剪贴板访问，请手动选中引用文本复制。');
    }
  }, [cite]);

  const toggleSel = useCallback((id: string) => {
    setSelected(prev => {
      if (prev.includes(id)) return prev.filter(x => x !== id);
      if (prev.length >= MAX_TRACK) return prev;
      return [...prev, id];
    });
  }, []);

  const refreshCits = useCallback(async () => {
    setCiting(true);
    setNetErr(null);
    try {
      const res = await refreshArxivCitations(cat);
      const list = await reloadList();
      setItems(list);
      setRankTick(t => t + 1);
      setNotice(res.ok
        ? `被引数已按 OpenAlex 更新：本次查询 ${res.asked} 篇，命中 ${res.found ?? 0} 篇，写入 ${res.updated} 篇。新投稿尚未被引用属正常情况。`
        : res.error || '被引数刷新失败，稍后再试。');
    } catch (e) {
      setNetErr(errText(e, '被引数刷新失败，请确认后端已启动。'));
    } finally {
      setCiting(false);
    }
  }, [cat, reloadList]);

  // 点击榜单后刷新排行（下载榜会被 openPdf 改动）
  useEffect(() => {
    if (tab !== 'rank' || !rankTick) return;
    listArxivRanking(rankKind, cat, 10).then(r => setRankRows(r.rows || [])).catch(() => { /* 保留上一次 */ });
  }, [rankTick, tab, rankKind, cat]);

  const launch = useCallback(async (payload: Record<string, unknown>) => {
    setActionError(null);
    setFormError(null);
    try {
      const id = await start(KIND, payload);
      setJobId(id);
      setTab('ai');
      setAiReading(null);
      setTopicOpen(false);
      setTrackOpen(false);
    } catch (e) {
      setActionError(errText(e, '无法连接后端服务，请确认后端已启动。'));
      setFormError(errText(e, '无法连接后端服务，请确认后端已启动。'));
    }
  }, [start]);

  const submitTopic = useCallback(() => {
    if (!topic.trim()) { setFormError('请先填写「研究方向」，例如：钙钛矿太阳能电池的界面钝化策略。'); return; }
    void launch({ topic: topic.trim(), extra, level, file_ids: fileIds, model_override: modelOf() });
  }, [topic, extra, level, fileIds, modelOf, launch]);

  const submitTrack = useCallback(() => {
    if (!selected.length) { setFormError(`请先在本期目次里勾选要追踪的条目（1–${MAX_TRACK} 篇）。`); return; }
    void launch({ track: { cat, ids: selected }, topic: trackNote.trim(), level, model_override: modelOf() });
  }, [selected, cat, trackNote, level, modelOf, launch]);

  const retry = useCallback(() => {
    if (!job) return;
    const p = job.payload || {};
    if (p.track && (p.track as any).ids) {
      void launch({ track: p.track, topic: p.topic ?? '', level: p.level ?? level, model_override: p.model_override ?? modelOf() });
      return;
    }
    // 重试沿用上一次任务真正提交过的依据附件，而不是当前勾选框的状态
    void launch({
      topic: p.topic ?? topic, extra: p.extra ?? extra, level: p.level ?? level,
      file_ids: Array.isArray(p.file_ids) ? p.file_ids : fileIds,
      model_override: p.model_override ?? modelOf(),
    });
  }, [job, topic, extra, level, fileIds, modelOf, launch]);

  const pickedItems = useMemo(
    () => selected
      .map(id => items.find(i => i.id === id) || extraDocs[id])
      .filter((i): i is ArxivItem => !!i),
    [selected, items, extraDocs],
  );

  const readPos = reading ? shown.findIndex(v => v.id === reading.id) : -1;
  const prevItem = readPos > 0 ? shown[readPos - 1] : null;
  const nextItem = readPos >= 0 && readPos < shown.length - 1 ? shown[readPos + 1] : null;
  const aiReadingPost = aiReading !== null && posts ? posts[aiReading] : null;
  const aiPos = aiReadingPost ? aiVisible.findIndex(v => v.i === aiReading) : -1;
  const aiPrev = aiPos > 0 ? aiVisible[aiPos - 1] : null;
  const aiNext = aiPos >= 0 && aiPos < aiVisible.length - 1 ? aiVisible[aiPos + 1] : null;

  return (
    <div className="blog-root blog-portal">
      <header className="blog-mast">
        <div className="blog-mast-mark">FD</div>
        <div className="blog-mast-text">
          <h1 className="blog-mast-name">知识前沿 · 学科速览</h1>
          <div className="blog-mast-en">FRONTIERS DIGEST · 基于 arXiv 官方接口的实时目次</div>
          <div className="blog-mast-vol">
            {utcMonth(overview.newest) || new Date().toISOString().slice(0, 7)} 卷 · {catLabel}
            {' · '}库内 {overview.count} 篇 · 最新投稿 {utcDay(overview.newest)} · 上次抓取 {ago(overview.fetched_at)}
          </div>
        </div>
        <div className="blog-mast-right">
          <span className={`blog-src ${source || 'none'}`}>{SOURCE_TEXT[source || 'none']}</span>
          {q && <span className="blog-src-note">搜索：{q}</span>}
        </div>
      </header>

      <nav className="blog-nav">
        <div className="blog-tabs">
          {TABS.map(t => (
            <button
              key={t.key}
              type="button"
              className={`blog-tab ${tab === t.key ? 'active' : ''}`}
              onClick={() => { setTab(t.key); setReadId(null); setFormError(null); }}
            >
              {t.label}
              {t.key === 'ai' && running && <span className="blog-tab-dot" />}
            </button>
          ))}
        </div>
        <div className="blog-nav-right">
          <div className="blog-search">
            <Icon name="search" size={14} />
            <input
              type="text"
              placeholder={tab === 'ai' ? '搜索 AI 专栏' : '搜索标题/摘要/作者'}
              value={q}
              onChange={e => { setQ(e.target.value); setReadId(null); setAiReading(null); }}
            />
            {q && (
              <button className="blog-clear" type="button" aria-label="清空搜索" onClick={() => setQ('')}>
                <Icon name="close" size={12} />
              </button>
            )}
          </div>
          {tab !== 'ai' && (
            <>
              <button
                className="blog-btn"
                type="button"
                disabled={syncing || citing}
                onClick={() => void refreshCits()}
              >
                <Icon name="chart" size={13} /> {citing ? '查询被引中……' : '刷新被引'}
              </button>
              <button
                className="blog-btn"
                type="button"
                disabled={syncing}
                onClick={() => void syncNow(tab === 'first' ? FIRST_DAYS : 0)}
              >
                <Icon name="refresh" size={13} /> {syncing ? '抓取中……' : '抓取最新'}
              </button>
              <button
                className="blog-new-btn"
                type="button"
                disabled={selected.length === 0}
                onClick={() => { setFormError(null); setTrackOpen(true); }}
              >
                <Icon name="agent" size={14} /> AI 追踪{selected.length ? `（${selected.length}）` : ''}
              </button>
              <button className="blog-btn" type="button" onClick={() => { setFormError(null); setTopicOpen(true); }}>
                <Icon name="edit" size={13} /> 主题解读
              </button>
            </>
          )}
          {tab === 'ai' && (
            <button className="blog-new-btn" type="button" onClick={() => { setFormError(null); setTopicOpen(true); }}>
              <Icon name="plus" size={14} /> 新随笔
            </button>
          )}
        </div>
      </nav>

      <div className="blog-body">
        <main className="blog-main">
          {netErr && <div className="blog-error">{netErr}</div>}
          {notice && <div className="blog-notice">{notice}</div>}
          {source === 'cache' && !notice && (
            <div className="blog-notice">arXiv 接口本次没有响应，下面是 {ago(overview.fetched_at)} 抓到的快照，条目仍可正常阅读。</div>
          )}

          {tab === 'ai' ? (
            <AiColumn
              job={job}
              running={running}
              posts={posts}
              visible={aiVisible}
              intro={intro}
              content={content}
              formatError={formatError}
              actionError={actionError}
              reading={aiReadingPost}
              prev={aiPrev}
              next={aiNext}
              onOpen={setAiReading}
              onBack={() => setAiReading(null)}
              onCancel={id => void cancel(id)}
              onRetry={retry}
              onEmpty={() => { setFormError(null); setTopicOpen(true); }}
            />
          ) : tab === 'rank' && !reading ? (
            <section className="blog-panel">
              <div className="blog-panel-head">
                <span className="blog-panel-title"><Icon name="chart" size={14} /> 排行</span>
                <div className="blog-seg">
                  {([['pdf', '下载排行'], ['reads', '阅读排行'], ['citations', '被引排行']] as [ArxivRankKind, string][]).map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      className={`blog-seg-btn ${rankKind === k ? 'active' : ''}`}
                      onClick={() => setRankKind(k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <p className="blog-panel-note">
                下载/阅读榜只数本站真实点击（同一账户同一篇只算一次），被引榜来自 OpenAlex，与模型自报的「热度」无关。
              </p>
              {listLoading ? <Skeleton rows={4} /> : rankRows.length === 0 ? (
                <div className="blog-card blog-empty">
                  {netErr ? <>榜单没有加载出来：{netErr}
                    <button className="blog-btn" type="button" style={{ marginLeft: 10 }}
                      onClick={() => setReloadTick(t => t + 1)}>重新加载</button></>
                  : rankKind === 'citations'
                    ? '还没有查到被引数据。点上方「刷新被引」按 OpenAlex 回填一批。'
                    : rankKind === 'pdf'
                      ? '还没有下载记录。在目次里点「PDF」就会计入本站下载榜。'
                      : '还没有阅读记录。点开任意条目的「HTML」在线阅读即计入。'}
                </div>
              ) : (
                <ol className="blog-rank">
                  {rankRows.map(r => (
                    <li key={r.id} className="blog-rank-row">
                      <span className={`blog-rank-no ${r.rank <= 3 ? 'top' : ''}`}>{r.rank}</span>
                      <button className="blog-rank-title" type="button" onClick={() => openReaderById(r.id)}>
                        {r.title}
                      </button>
                      <span className="blog-rank-count">
                        {rankKind === 'citations' ? `${r.count} 次引用` : `${r.count} ${rankKind === 'pdf' ? '次下载' : '人读过'}`}
                      </span>
                    </li>
                  ))}
                </ol>
              )}
            </section>
          ) : reading ? (
            <article className="blog-card blog-article">
              <button className="blog-back" type="button" onClick={() => setReadId(null)}>
                <Icon name="arrow" size={13} className="blog-back-icon" /> 返回{TAB_LABEL[tab]}
              </button>
              <div className="blog-meta">
                <span className="blog-column-badge">{catLabel}</span>
                <span className="blog-arxiv-id">arXiv:{reading.id}</span>
                <span className="blog-meta-item">投稿 {utcDay(reading.published)}</span>
                {reading.updated && reading.updated !== reading.published && (
                  <span className="blog-meta-item">更新 {utcDay(reading.updated)}</span>
                )}
                <span className="blog-meta-item">被引 {citeText(reading.citations)}</span>
                <span className="blog-meta-item">{reading.read_count} 人读过</span>
                <span className="blog-meta-item">{reading.pdf_count} 次下载</span>
              </div>
              <h1 className="blog-article-title">{reading.title}</h1>
              {reading.authors && <p className="blog-authors">{reading.authors}</p>}
              <div className="blog-actions">
                <button className="blog-btn" type="button" disabled onClick={() => { /* 站内阅读视图已展开 */ }}>
                  <Icon name="eye" size={13} /> HTML 阅读中
                </button>
                <button className="blog-btn" type="button" onClick={() => openPdf(reading)}>
                  <Icon name="doc" size={13} /> {reading.i_pdfed ? '已下载过 · 再看 PDF' : '下载 PDF'}
                </button>
                <a className="blog-btn" href={reading.link || `https://arxiv.org/abs/${reading.id}`} target="_blank" rel="noopener noreferrer">
                  <Icon name="arrow-up-right" size={13} /> arXiv 原文页
                </a>
                <button className="blog-btn" type="button" onClick={() => void loadCite(reading)}>
                  <Icon name="quote" size={13} /> {cite?.id === reading.id ? '收起引用' : '引用本文'}
                </button>
                <button
                  className={`blog-btn ${selected.includes(reading.id) ? 'is-on' : ''}`}
                  type="button"
                  onClick={() => toggleSel(reading.id)}
                >
                  <Icon name="check" size={13} /> {selected.includes(reading.id) ? '已选入追踪' : '加入 AI 追踪'}
                </button>
              </div>
              {cite?.id === reading.id && (
                <div className="blog-cite">
                  <div className="blog-cite-head">
                    <span>GB/T 7714 引用条目</span>
                    <button className="blog-btn" type="button" onClick={() => void copyCite()}>
                      <Icon name="clip" size={12} /> {copied ? '已复制' : '复制'}
                    </button>
                  </div>
                  <p className="blog-cite-text">{cite.text}</p>
                </div>
              )}
              <h2 className="blog-h2">摘要</h2>
              <p className="blog-abstract">{reading.abstract || '接口未返回摘要，请通过 arXiv 原文页查看。'}</p>
              {splitTags(reading.tags).length > 0 && (
                <>
                  <h2 className="blog-h2">学科分类</h2>
                  <div className="blog-article-tags">
                    {splitTags(reading.tags).map(t => <span key={t} className="blog-tag">{t}</span>)}
                  </div>
                </>
              )}
              <div className="blog-pager">
                {prevItem ? (
                  <button className="blog-pager-link" type="button" onClick={() => openReader(prevItem)}>
                    上一篇：{prevItem.title}
                  </button>
                ) : <span className="blog-pager-none">没有上一篇了</span>}
                {nextItem ? (
                  <button className="blog-pager-link" type="button" onClick={() => openReader(nextItem)}>
                    下一篇：{nextItem.title}
                  </button>
                ) : <span className="blog-pager-none">没有下一篇了</span>}
              </div>
              <div className="blog-disclaimer">{DISCLAIMER}</div>
            </article>
          ) : (
            <>
              <div className="blog-listbar">
                <span className="blog-listbar-title">
                  {TAB_LABEL[tab]}
                  {tab === 'first' && ` · 近 ${FIRST_DAYS} 天投稿`}
                  {tab === 'archive' && monthSel && ` · ${monthSel}`}
                </span>
                <span className="blog-listbar-sub">
                  {syncing ? '正在抓取 arXiv 最新投稿……' : `共 ${shown.length} 条 · 已选 ${selected.length}/${MAX_TRACK}`}
                </span>
                {selected.length > 0 && (
                  <button className="blog-btn" type="button" onClick={() => setSelected([])}>清除选择</button>
                )}
              </div>

              {listLoading && <Skeleton rows={4} />}

              {!listLoading && shown.length === 0 && (
                <div className="blog-card blog-empty">
                  {netErr ? (
                    <>
                      目次没有加载出来：{netErr}
                      <button className="blog-btn" type="button" style={{ marginLeft: 10 }}
                        onClick={() => setReloadTick(t => t + 1)}>重新加载</button>
                    </>
                  ) : q ? (
                    <>没有匹配「{q}」的条目。库里只存抓过的栏目，先「抓取最新」再搜，或清空搜索词。</>
                  ) : (
                    <>该栏目库里还没有条目。点击右上角「抓取最新」从 arXiv 拉一批；若接口不通，页面会说明并保留旧快照。</>
                  )}
                </div>
              )}

              {!listLoading && shown.map(it => (
                <article className="blog-card blog-item" key={it.id}>
                  <label className="blog-chk" title={`选入 AI 追踪（最多 ${MAX_TRACK} 篇）`}>
                    <input
                      type="checkbox"
                      checked={selected.includes(it.id)}
                      disabled={!selected.includes(it.id) && selected.length >= MAX_TRACK}
                      onChange={() => toggleSel(it.id)}
                    />
                  </label>
                  <div className="blog-item-main">
                    <button className="blog-post-title" type="button" onClick={() => openReader(it)}>
                      {it.title}
                    </button>
                    <div className="blog-meta">
                      <span className="blog-arxiv-id">arXiv:{it.id}</span>
                      <span className="blog-meta-item">{utcDay(it.published)}</span>
                      {it.authors && <span className="blog-meta-item blog-authors-line">{it.authors}</span>}
                    </div>
                    {it.abstract && <p className="blog-post-summary">{it.abstract}</p>}
                    <div className="blog-meta blog-item-foot">
                      <span className={`blog-cite-badge ${it.citations < 0 ? 'todo' : ''}`}>
                        被引 {citeText(it.citations)}
                      </span>
                      <span className="blog-meta-item">{it.read_count} 人读过</span>
                      <span className="blog-meta-item">{it.pdf_count} 次下载</span>
                      <span className="blog-status-spacer" />
                      <button className="blog-btn" type="button" onClick={() => openReader(it)}>
                        <Icon name="eye" size={12} /> {it.i_read ? '继续阅读' : 'HTML 阅读'}
                      </button>
                      <button className="blog-btn" type="button" onClick={() => openPdf(it)}>
                        <Icon name="doc" size={12} /> PDF
                      </button>
                      <button className="blog-btn" type="button" onClick={() => void loadCite(it)}>
                        <Icon name="quote" size={12} /> 引用本文
                      </button>
                    </div>
                    {cite?.id === it.id && (
                      <div className="blog-cite">
                        <div className="blog-cite-head">
                          <span>GB/T 7714 引用条目</span>
                          <button className="blog-btn" type="button" onClick={() => void copyCite()}>
                            <Icon name="clip" size={12} /> {copied ? '已复制' : '复制'}
                          </button>
                        </div>
                        <p className="blog-cite-text">{cite.text}</p>
                      </div>
                    )}
                  </div>
                </article>
              ))}
            </>
          )}
        </main>

        <aside className="blog-side">
          <div className="blog-card blog-cover-card">
            <div className="blog-cover">
              <div className="blog-cover-top">
                <span className="blog-cover-mark">FD</span>
                <span className="blog-cover-vol">{utcMonth(overview.newest) || new Date().toISOString().slice(0, 7)}</span>
              </div>
              <div className="blog-cover-title">知识前沿</div>
              <div className="blog-cover-en">FRONTIERS DIGEST</div>
              <div className="blog-cover-cat">{catLabel}</div>
              <div className="blog-cover-foot">本期收录 {overview.count} 篇 · 源：arXiv.org</div>
            </div>
            <button className="blog-new-btn blog-cover-btn" type="button" onClick={() => { setFormError(null); setTopicOpen(true); }}>
              <Icon name="edit" size={14} /> 向 AI 投稿（主题解读）
            </button>
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="grid" size={14} /> 栏目</div>
            <div className="blog-catcloud">
              {cats.map(c => (
                <button
                  key={c.key}
                  type="button"
                  className={`blog-tag ${cat === c.key ? 'active' : ''}`}
                  onClick={() => { setCat(c.key); setSource(''); setSelected([]); setReadId(null); setMonthSel(''); }}
                >
                  {c.label}
                </button>
              ))}
            </div>
            <p className="blog-side-text blog-side-faint">当前栏目：{cat}</p>
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="bell" size={14} /> 卷首语</div>
            <p className="blog-side-text">{intro || DISCLAIMER}</p>
            {intro && <p className="blog-side-text blog-side-faint">{DISCLAIMER}</p>}
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="book" size={14} /> 过刊浏览</div>
            {months.length === 0 ? (
              <p className="blog-side-text blog-side-faint">库里还没有历史期号，抓取一次即按期归档。</p>
            ) : (
              <div className="blog-months">
                {months.map(m => (
                  <button
                    key={m.month}
                    type="button"
                    className={`blog-month ${monthSel === m.month && tab === 'archive' ? 'active' : ''}`}
                    onClick={() => { setTab('archive'); setMonthSel(m.month); setReadId(null); }}
                  >
                    <span>{m.month}</span>
                    <b>{m.count} 篇</b>
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="blog-card blog-side-card">
            <div className="blog-side-title"><Icon name="chart" size={14} /> 本期速览</div>
            <div className="blog-stats">
              <div className="blog-stat-row"><span>库内条目</span><b>{stats.total} 篇</b></div>
              <div className="blog-stat-row"><span>当前列表</span><b>{stats.listed} 篇</b></div>
              <div className="blog-stat-row"><span>已查被引</span><b>{stats.cited} 篇</b></div>
              <div className="blog-stat-row"><span>站内阅读</span><b>{stats.reads} 次</b></div>
              <div className="blog-stat-row"><span>PDF 下载</span><b>{stats.pdfs} 次</b></div>
              <div className="blog-stat-row"><span>AI 随笔</span><b>{posts?.length || 0} 篇</b></div>
            </div>
          </div>
        </aside>
      </div>

      {topicOpen && (
        <Modal title="主题解读" onClose={() => setTopicOpen(false)}>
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
          <div className="blog-field-label">依据附件（可选）</div>
          <FileAttach fileIds={fileIds} onChange={setFileIds} compact />
          <div className="blog-modal-toolbar">
            <ReasoningDropdown level={level} onChange={setLevel} />
            <span className="blog-model-hint">模型：{modelHint(modelOverride)}</span>
          </div>
          <div className="blog-notice">
            主题模式默认按模型自身知识撰写专栏；勾了依据附件则只引用服务端抽出的片段。
            要依据本周真实投稿写作，请在目次里勾选条目后用「AI 追踪」。
          </div>
          {formError && <div className="blog-error">{formError}</div>}
          <div className="blog-modal-foot">
            <button className="blog-btn" type="button" onClick={() => setTopicOpen(false)}>取消</button>
            <button className="blog-new-btn" type="button" disabled={running} onClick={submitTopic}>
              <Icon name="send" size={14} /> {running ? '已有任务运行中……' : '开始生成'}
            </button>
          </div>
        </Modal>
      )}

      {trackOpen && (
        <Modal title="AI 实时追踪" onClose={() => setTrackOpen(false)}>
          <div className="blog-field-label">已选条目（{selected.length}/{MAX_TRACK}，摘要由服务端从库里取）</div>
          <ul className="blog-sel">
            {pickedItems.map(it => (
              <li key={it.id}>
                <span className="blog-sel-id">arXiv:{it.id}</span>
                <span className="blog-sel-title">{it.title}</span>
                <button className="blog-sel-x" type="button" aria-label="移除" onClick={() => toggleSel(it.id)}>
                  <Icon name="close" size={12} />
                </button>
              </li>
            ))}
          </ul>
          <div className="blog-field-label">补充要求（可选）</div>
          <textarea
            className="blog-textarea"
            rows={3}
            placeholder="例如：按流派对比这几篇的方法路线，并指出各自未解决的问题……"
            value={trackNote}
            onChange={e => setTrackNote(e.target.value)}
          />
          <div className="blog-modal-toolbar">
            <ReasoningDropdown level={level} onChange={setLevel} />
            <span className="blog-model-hint">模型：{modelHint(modelOverride)}</span>
          </div>
          <div className="blog-notice">
            提示词里只出现这些条目的真实标题与摘要，模型不得引用素材之外的论文。
          </div>
          {formError && <div className="blog-error">{formError}</div>}
          <div className="blog-modal-foot">
            <button className="blog-btn" type="button" onClick={() => setTrackOpen(false)}>取消</button>
            <button className="blog-new-btn" type="button" disabled={running || !selected.length} onClick={submitTrack}>
              <Icon name="send" size={14} /> {running ? '已有任务运行中……' : '开始解读'}
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

/* ── 子组件 ────────────────────────────────────────────────────────────────── */

const TAB_LABEL: Record<string, string> = {
  issue: '本期目次', first: '网络首发', archive: '过刊浏览', rank: '排行', ai: 'AI 专栏',
};

const modelHint = (m: string) =>
  m === 'auto' ? '自动调度' : m === 'fast' ? 'qwen3:4b' : 'deepseek-r1:7b';

function Skeleton({ rows }: { rows: number }) {
  return (
    <>
      {Array.from({ length: rows }).map((_, i) => (
        <div className="blog-card blog-skeleton" key={i}>
          <div className="blog-sk-line w60" />
          <div className="blog-sk-line w100" />
          <div className="blog-sk-line w80" />
          <div className="blog-sk-line w40" />
        </div>
      ))}
    </>
  );
}

function Modal({ title, children, onClose }: {
  title: string; children: React.ReactNode; onClose: () => void;
}) {
  return (
    <div className="blog-modal-mask" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="blog-modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="blog-modal-head">
          <span className="blog-modal-title"><Icon name="agent" size={16} /> {title}</span>
          <button className="blog-modal-close" type="button" aria-label="关闭" onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

interface AiColumnProps {
  job: JobRuntime | undefined;
  running: boolean;
  posts: BlogPost[] | null;
  visible: { p: BlogPost; i: number }[];
  intro: string;
  content: string;
  formatError: boolean;
  actionError: string | null;
  reading: BlogPost | null;
  prev: { p: BlogPost; i: number } | null;
  next: { p: BlogPost; i: number } | null;
  onOpen: (i: number) => void;
  onBack: () => void;
  onCancel: (id: string) => void;
  onRetry: () => void;
  onEmpty: () => void;
}

function AiColumn(props: AiColumnProps) {
  const { job, running, posts, visible, intro, content, formatError, actionError,
    reading, prev, next, onOpen, onBack, onCancel, onRetry, onEmpty } = props;
  return (
    <>
      {job && (
        <div className="blog-statusbar">
          <span className={`blog-badge ${job.status}`}>{jobStatusLabel(job.status)}</span>
          {job.model && <span className="blog-status-model">{job.model}</span>}
          {(job.payload as any)?.track?.ids?.length > 0 && (
            <span className="blog-column-badge">依据 {(job.payload as any).track.ids.length} 篇 arXiv 条目</span>
          )}
          <span className="blog-status-spacer" />
          {running && <button className="blog-btn" type="button" onClick={() => onCancel(job.id)}>取消任务</button>}
          {(job.status === 'error' || job.status === 'cancelled' || job.status === 'timeout') && (
            <button className="blog-btn" type="button" onClick={onRetry}>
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
          <Skeleton rows={3} />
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
          <button className="blog-back" type="button" onClick={onBack}>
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
              {reading.tags.map(t => <span key={t} className="blog-tag">{t}</span>)}
            </div>
          )}
          <div className="blog-pager">
            {prev ? (
              <button className="blog-pager-link" type="button" onClick={() => onOpen(prev.i)}>上一篇：{prev.p.title}</button>
            ) : <span className="blog-pager-none">没有上一篇了</span>}
            {next ? (
              <button className="blog-pager-link" type="button" onClick={() => onOpen(next.i)}>下一篇：{next.p.title}</button>
            ) : <span className="blog-pager-none">没有下一篇了</span>}
          </div>
          <div className="blog-disclaimer">{DISCLAIMER}</div>
        </article>
      )}

      {!reading && posts && (
        <>
          {visible.length === 0 && (
            <div className="blog-card blog-empty">没有匹配的文章，试试换个搜索词。</div>
          )}
          {visible.map(({ p, i }) => (
            <div className="blog-card blog-post" key={i}>
              <button className="blog-post-title" type="button" onClick={() => onOpen(i)}>{p.title}</button>
              {p.summary && <p className="blog-post-summary">{p.summary}</p>}
              <div className="blog-meta">
                <span className="blog-column-badge">AI 前沿专栏</span>
                {p.tags.map(t => <span key={t} className="blog-tag">{t}</span>)}
                <span className="blog-meta-item">{wordCount(p.body)} 字</span>
              </div>
            </div>
          ))}
        </>
      )}

      {!job && (
        <div className="blog-card blog-empty">
          <p>专栏还没有随笔。可以输入研究方向让模型自由发挥，或在本期目次里勾选真实条目让 AI 依据它们解读。</p>
          <button className="blog-new-btn" type="button" onClick={onEmpty}>
            <Icon name="plus" size={14} /> 写第一篇随笔
          </button>
        </div>
      )}
    </>
  );
}
