'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { FileMeta, deleteFile, extractFile, fileDownloadUrl, listFiles, uploadFile, getFrontier, FrontierPaper } from '@/lib/api';
import { Icon } from '../Icons';
import { Modal } from '../Modals';
import './library.css';

const ACCEPT = '.pdf,.txt,.md,.csv,.xlsx,.json,.tex,.png,.jpg,.jpeg,.webp';
const TEXT_EXTS = ['pdf', 'txt', 'md', 'csv', 'xlsx', 'json', 'tex'];

type TypeTab = 'all' | 'pdf' | 'text' | 'data' | 'image';
type SortKey = 'new' | 'old' | 'az';

const TYPE_TABS: { key: TypeTab; label: string; exts: string[] | null; icon: string }[] = [
  { key: 'all', label: '全部文献', exts: null, icon: 'book' },
  { key: 'pdf', label: 'PDF', exts: ['pdf'], icon: 'doc' },
  { key: 'text', label: '文本', exts: ['txt', 'md', 'tex'], icon: 'doc' },
  { key: 'data', label: '数据', exts: ['csv', 'xlsx', 'json'], icon: 'chart' },
  { key: 'image', label: '图片', exts: ['png', 'jpg', 'jpeg', 'webp', 'gif'], icon: 'figure' },
];

const SORT_TABS: { key: SortKey; label: string }[] = [
  { key: 'new', label: '最新上传' },
  { key: 'old', label: '最早上传' },
  { key: 'az', label: '名称 A–Z' },
];

function fmtSize(n: number): string {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;
}

function fmtDate(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString('zh-CN');
}

function typeIcon(ext: string): string {
  if (['csv', 'xlsx', 'json'].includes(ext)) return 'chart';
  if (['png', 'jpg', 'jpeg', 'webp', 'gif'].includes(ext)) return 'figure';
  return 'doc';
}


const FRONTIER_CATS: [string, string][] = [["hep-th","高能理论"],["hep-ph","高能唯象"],["gr-qc","引力与宇宙学"],["quant-ph","量子物理"],["cond-mat","凝聚态理论"],["astro-ph","天体物理"]];
function FrontierPapers() {
  const [cat, setCat] = useState("hep-th");
  const [papers, setPapers] = useState<FrontierPaper[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  useEffect(() => { let live = true; setLoading(true); setErr("");
    getFrontier(cat).then(d => { if (live) { setPapers(d.papers); if (d.errors.length && !d.papers.length) setErr(d.errors[0]); } })
      .catch(e => { if (live) setErr(String(e)); }).finally(() => { if (live) setLoading(false); });
    return () => { live = false; }; }, [cat]);
  return (<section className="jr-frontier">
    <div className="jr-frontier-head"><h2>前沿论文 · 理论物理</h2><span>arXiv / PRL / PRD / Nature / Science 最新发表（免费公开 API）</span></div>
    <div className="jr-frontier-cats">{FRONTIER_CATS.map(([k, label]) => (
      <button key={k} className={cat === k ? "active" : ""} onClick={() => setCat(k)}>{label} {k}</button>))}</div>
    {loading ? <p className="jr-frontier-msg">正在拉取最新论文…</p> : err && !papers.length ? <p className="jr-frontier-msg">拉取失败：{err}</p> : (
    <div className="jr-frontier-list">{papers.map((paper, i) => (
      <article key={i} className="jr-frontier-item">
        <div className="jr-frontier-meta"><span>{paper.source}</span><time>{paper.published}</time></div>
        <a href={paper.url} target="_blank" rel="noreferrer">{paper.title}</a>
        {paper.authors.length > 0 && <p className="jr-frontier-authors">{paper.authors.join(", ")}</p>}
        {paper.summary_zh && <p style={{margin:"6px 0",padding:"8px 10px",background:"#f0f7ff",borderRadius:8,fontSize:13,lineHeight:1.6}}><b>中文一句话摘要：</b>{paper.summary_zh}<span style={{color:"#889",fontSize:11}}>（{paper.summary_label||"基于摘要原文"}）</span></p>}
                {paper.abstract && <p className="jr-frontier-abs">{paper.abstract}</p>}
      </article>))}</div>)}
  </section>);
}

export default function Library() {
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [hint, setHint] = useState<string | null>(null);
  const [info, setInfo] = useState<FileMeta | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [tab, setTab] = useState<TypeTab>('all');
  const [sort, setSort] = useState<SortKey>('new');
  const [query, setQuery] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    listFiles().then(setFiles).catch(e => setError(e?.message || '文献库不可用'));
  }, []);
  useEffect(load, [load]);

  const onUpload = async (fileList: FileList | null) => {
    if (!fileList?.length) return;
    setUploading(true);
    setError(null);
    setHint(null);
    try {
      let lastNotice = '';
      for (const f of Array.from(fileList)) {
        const meta = await uploadFile(f);
        if (meta.notice) lastNotice = meta.notice;
      }
      if (lastNotice) setHint(lastNotice);
      load();
    } catch (e: any) {
      setError(e?.message || '上传失败');
    } finally {
      setUploading(false);
    }
  };

  // 只展示解析信息卡（后端不再返回正文，全站不渲染文档内容）
  const onPreview = async (f: FileMeta) => {
    setBusyId(f.id);
    setError(null);
    try {
      const meta = await extractFile(f.id);
      setInfo(meta);
      setFiles(prev => prev.map(x => (x.id === meta.id ? { ...x, ...meta } : x)));
    } catch (e: any) {
      setError(e?.message || '解析失败');
    } finally {
      setBusyId(null);
    }
  };

  const onDelete = async (f: FileMeta) => {
    if (!window.confirm(`确定删除「${f.name}」？该操作不可恢复。`)) return;
    setError(null);
    try {
      await deleteFile(f.id);
      if (info?.id === f.id) setInfo(null);
      load();
    } catch (e: any) {
      setError(e?.message || '删除失败');
    }
  };

  const pickFiles = () => inputRef.current?.click();

  const shown = useMemo(() => {
    const exts = TYPE_TABS.find(t => t.key === tab)?.exts;
    const q = query.trim().toLowerCase();
    const list = files.filter(f =>
      (!exts || exts.includes(f.ext)) && (!q || f.name.toLowerCase().includes(q)),
    );
    return list.sort((a, b) => {
      if (sort === 'new') return b.created_at - a.created_at;
      if (sort === 'old') return a.created_at - b.created_at;
      return a.name.localeCompare(b.name, 'zh-CN');
    });
  }, [files, tab, sort, query]);

  const totalSize = useMemo(() => files.reduce((s, f) => s + f.size, 0), [files]);
  const latest = useMemo(
    () => (files.length ? Math.max(...files.map(f => f.created_at)) : null),
    [files],
  );
  const typeCounts = useMemo(
    () => TYPE_TABS.filter(t => t.exts).map(t => ({
      ...t,
      count: files.filter(f => t.exts!.includes(f.ext)).length,
    })),
    [files],
  );

  return (
    <div className="journal-root">
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={ACCEPT}
        style={{ display: 'none' }}
        disabled={uploading}
        onChange={e => { void onUpload(e.target.files); e.target.value = ''; }}
      />

      <header className="jr-masthead">
        <div className="jr-brand">
          <span className="jr-logo"><Icon name="logo" size={24} /></span>
          <span className="jr-brand-name">科研 Journals</span>
        </div>
        <nav className="jr-nav" aria-label="文献类型">
          {TYPE_TABS.map(t => (
            <button
              key={t.key}
              type="button"
              className={`jr-nav-tab ${tab === t.key ? 'active' : ''}`}
              onClick={() => setTab(t.key)}
            >
              {t.label}
            </button>
          ))}
        </nav>
        <div className="jr-mast-right">
          <label className="jr-search">
            <Icon name="search" size={14} />
            <input
              type="search"
              placeholder="搜索文献标题…"
              value={query}
              onChange={e => setQuery(e.target.value)}
              aria-label="按文件名搜索"
            />
          </label>
          <button className="jr-btn-primary" type="button" disabled={uploading} onClick={pickFiles}>
            {uploading ? '上传中……' : '上传文献'}
          </button>
        </div>
      </header>

      <section className="jr-hero">
        <h1 className="jr-hero-title">科研文献库 <span>Keyan Journals</span></h1>
        <p className="jr-hero-desc">
          集中管理你的论文、笔记与数据，支持在线预览、下载与 AI 导读，让每一份文献都有迹可循。
        </p>
        <div className="jr-hero-stats">
          <span>{files.length} 篇文献</span>
          <span className="jr-dot" />
          <span>合计 {(totalSize / 1024 / 1024).toFixed(1)} MB</span>
          <span className="jr-dot" />
          <span>{latest ? `最近上传 ${fmtDate(latest)}` : '尚未上传'}</span>
        </div>
      </section>

      <FrontierPapers />
      <div className="jr-subnav">
        <div className="jr-sort-tabs" role="tablist" aria-label="排序方式">
          {SORT_TABS.map(s => (
            <button
              key={s.key}
              type="button"
              role="tab"
              aria-selected={sort === s.key}
              className={`jr-sort-tab ${sort === s.key ? 'active' : ''}`}
              onClick={() => setSort(s.key)}
            >
              {s.label}
            </button>
          ))}
        </div>
        <div className="jr-subnav-right">
          <span className="jr-count">当前 {shown.length} 条结果</span>
          <button className="jr-refresh" type="button" onClick={load}>
            <Icon name="refresh" size={13} /> 刷新
          </button>
        </div>
      </div>

      {error && <div className="jr-error" role="alert">{error}</div>}
      {hint && <div className="chat-notice" style={{ maxWidth: 960, margin: '0 auto var(--space-3)' }}>{hint}</div>}

      <div className="jr-body">
        <main className="jr-main">
          {files.length === 0 && (
            <div className="jr-empty">
              <span className="jr-empty-icon"><Icon name="book" size={30} /></span>
              <h2 className="jr-empty-title">本期暂无文献</h2>
              <p className="jr-empty-desc">上传第一篇开启你的书架</p>
              <button className="jr-btn-primary" type="button" disabled={uploading} onClick={pickFiles}>
                {uploading ? '上传中……' : '上传第一篇文献'}
              </button>
            </div>
          )}
          {files.length > 0 && shown.length === 0 && (
            <div className="jr-empty">
              <h2 className="jr-empty-title">未找到匹配的文献</h2>
              <p className="jr-empty-desc">试试更换类型筛选或搜索关键词</p>
            </div>
          )}
          {shown.map(f => (
            <article key={f.id} className="jr-article">
              <div className={`jr-thumb jr-thumb-${typeIcon(f.ext)}`}>
                <Icon name={typeIcon(f.ext)} size={22} />
                <span className="jr-thumb-ext">{f.ext.toUpperCase()}</span>
              </div>
              <div className="jr-article-body">
                <h3 className="jr-article-title" title={f.name}>{f.name}</h3>
                <p className="jr-article-meta">
                  {f.ext} · {fmtSize(f.size)} · 上传于 {fmtDate(f.created_at)}
                </p>
                <p className="jr-article-abstract">上传文献 · 支持解析详情与 AI 导读</p>
                <div className="jr-article-actions">
                  <a className="jr-link" href={fileDownloadUrl(f.id)} download={f.name}>下载</a>
                  {TEXT_EXTS.includes(f.ext) && (
                    <button
                      className="jr-link"
                      type="button"
                      disabled={busyId === f.id}
                      onClick={() => void onPreview(f)}
                    >
                      {busyId === f.id ? '解析中…' : '解析详情'}
                    </button>
                  )}
                  {['pdf', 'txt', 'md'].includes(f.ext) && (
                    <Link className="jr-link" href="/skill/lit-guide">讲解</Link>
                  )}
                  <button className="jr-link jr-link-danger" type="button" onClick={() => void onDelete(f)}>
                    删除
                  </button>
                </div>
              </div>
            </article>
          ))}
        </main>

        <aside className="jr-aside">
          <section className="jr-card">
            <h2 className="jr-card-title">About this library</h2>
            <ul className="jr-about-list">
              {typeCounts.map(t => (
                <li key={t.key}>
                  <span><Icon name={t.icon} size={14} /> {t.label}</span>
                  <b>{t.count} 篇</b>
                </li>
              ))}
              <li className="jr-about-total">
                <span>总大小</span>
                <b>{fmtSize(totalSize)}</b>
              </li>
            </ul>
            <p className="jr-card-note">≤5GB · PDF 仅支持文字版，扫描件如实报错</p>
          </section>
          <section className="jr-card jr-card-submit">
            <h2 className="jr-card-title">上传你的文献</h2>
            <p className="jr-submit-desc">支持 PDF / TXT / MD / CSV / JSON / TEX / 图片，可多选。</p>
            <button className="jr-btn-submit" type="button" disabled={uploading} onClick={pickFiles}>
              <Icon name="plus" size={14} /> {uploading ? '上传中……' : 'Submit your article'}
            </button>
          </section>
        </aside>
      </div>

      {info && (
        <Modal title={`解析信息 · ${info.name}`} onClose={() => setInfo(null)}>
          <div className="lib-info-card">
            <div className="lib-info-row"><span>文件名</span><b>{info.name}</b></div>
            <div className="lib-info-row"><span>类型</span><b>{(info.ext || '—').toUpperCase()}</b></div>
            <div className="lib-info-row"><span>大小</span><b>{fmtSize(info.size)}</b></div>
            <div className="lib-info-row">
              <span>总页数 / 已解析</span>
              <b>{info.pages ?? '—'} / {info.pages_parsed ?? '—'} 页</b>
            </div>
            <div className="lib-info-row"><span>字符数</span><b>{info.chars != null ? info.chars.toLocaleString() : '—'}</b></div>
            <div className="lib-info-row"><span>分块数</span><b>{info.chunks ?? '—'}</b></div>
            <div className="lib-info-row">
              <span>是否截断</span>
              <b>{info.truncated ? `是（仅解析前 ${info.pages_parsed ?? '—'} 页）` : '否'}</b>
            </div>
            <div className="lib-info-row">
              <span>索引状态</span>
              <b>{info.index_status === 'ok' ? '正常' : info.index_status === 'skipped' ? '无需索引' : info.index_status === 'error' ? '解析失败' : '—'}</b>
            </div>
            {info.notice && <div className="lib-info-notice">{info.notice}</div>}
            {info.index_error && <div className="lib-info-notice is-error">{info.index_error}</div>}
            <div className="lib-info-actions">
              <a className="jr-link" href={fileDownloadUrl(info.id)} download={info.name}>下载</a>
              {['pdf', 'txt', 'md'].includes(info.ext) && (
                <Link className="jr-link" href="/skill/lit-guide">讲解</Link>
              )}
              <button className="jr-link jr-link-danger" type="button" onClick={() => void onDelete(info)}>删除</button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}