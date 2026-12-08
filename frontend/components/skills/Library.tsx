'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { FileMeta, IMAGE_EXT, deleteFile, extractFile, fileDownloadUrl, isReadableDoc, listFiles, uploadFile } from '@/lib/api';
import { Icon } from '../Icons';
import { Modal } from '../Modals';
import ReadingRoom from './ReadingRoom';
import './library.css';

/** 数据 tab 与后端 storage.TABLE_EXT 对齐，否则上传 XLSX 后在库里「找不到」 */
const DATA_EXTS = ['csv', 'tsv', 'json', 'xlsx', 'xlsm', 'xls'];
const TEXT_EXTS = ['txt', 'md', 'tex', 'log', 'yaml', 'yml', 'xml', 'html'];

/** 站内聚合学术检索。是否允许内嵌由对方决定，所以这一栏必须自带「打不开怎么办」 */
const SCHOLAR_URL = 'https://scholar.chongbuluo.com/';

type TypeTab = 'all' | 'pdf' | 'text' | 'data' | 'image';
type SortKey = 'new' | 'old' | 'az';

const TYPE_TABS: { key: TypeTab; label: string; exts: string[] | null; icon: string }[] = [
  { key: 'all', label: '全部文献', exts: null, icon: 'book' },
  { key: 'pdf', label: 'PDF', exts: ['pdf'], icon: 'doc' },
  { key: 'text', label: '文本', exts: TEXT_EXTS, icon: 'doc' },
  { key: 'data', label: '数据', exts: DATA_EXTS, icon: 'chart' },
  { key: 'image', label: '图片', exts: IMAGE_EXT, icon: 'figure' },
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
  if (DATA_EXTS.includes(ext)) return 'chart';
  if (IMAGE_EXT.includes(ext)) return 'figure';
  return 'doc';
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
  const [reading, setReading] = useState<FileMeta | null>(null);
  const [view, setView] = useState<'lib' | 'scholar'>('lib');
  const [scholarState, setScholarState] = useState<'loading' | 'loaded' | 'blocked'>('loading');
  const inputRef = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    listFiles().then(setFiles).catch(e => setError(e?.message || '文献库不可用'));
  }, []);
  useEffect(load, [load]);

  // 跨域 iframe 的 onLoad 在「被拒绝内嵌」时照样触发，所以只能靠超时给提示——
  // 说「可能」而不是断言「失败了」，因为站方策略我们确实看不见。
  useEffect(() => {
    if (view !== 'scholar') return;
    setScholarState('loading');
    const t = setTimeout(() => setScholarState(s => (s === 'loaded' ? s : 'blocked')), 8000);
    return () => clearTimeout(t);
  }, [view]);

  const onUpload = async (fileList: FileList | null) => {
    if (!fileList?.length) return;
    setUploading(true);
    setError(null);
    setHint(null);
    let ok = 0;
    let lastNotice = '';
    const failed: string[] = [];
    // 任意类型都交给后端判定，单个文件失败不再中断整批：逐条收集可读原因
    try {
      for (const f of Array.from(fileList)) {
        try {
          const meta = await uploadFile(f);
          ok += 1;
          if (meta.notice) lastNotice = meta.notice;
        } catch (e: any) {
          failed.push(`「${f.name}」${e?.message || '上传失败'}`);
        }
      }
      if (failed.length) {
        setError(`成功 ${ok} 个，失败 ${failed.length} 个：${failed.join('；')}`);
      }
      if (ok) {
        // 成功文件的后端 notice 原样展示，缺失时用计数兜底
        setHint(lastNotice || `成功 ${ok} 个，失败 ${failed.length} 个。`);
        load();
      }
    } finally {
      setUploading(false);
    }
  };

  // 解析信息卡：只回元信息。正文走 ReadingRoom（`/api/files/{id}/text`，仅属主可见）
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
      if (reading?.id === f.id) setReading(null);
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
          <div className="jr-view-seg" role="tablist" aria-label="文献库视图">
            <button type="button" role="tab" aria-selected={view === 'lib'}
              className={`jr-view-btn ${view === 'lib' ? 'active' : ''}`}
              onClick={() => setView('lib')}>本库</button>
            <button type="button" role="tab" aria-selected={view === 'scholar'}
              className={`jr-view-btn ${view === 'scholar' ? 'active' : ''}`}
              onClick={() => setView('scholar')}>学术检索</button>
          </div>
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

      {view === 'scholar' ? (
        <div className="jr-scholar">
          <div className="jr-scholar-bar">
            <b>站外学术检索</b>
            <span>聚合多库检索与直达原文链接，检索结果由对方站点实时提供。</span>
            <a className="jr-link" href={SCHOLAR_URL} target="_blank" rel="noreferrer">
              <Icon name="globe" size={13} /> 新窗口打开
            </a>
          </div>
          {scholarState === 'blocked' && (
            <div className="jr-scholar-fallback">
              内嵌区域 8 秒内没有确认加载完成。最可能是对方站点禁止被内嵌
              （X-Frame-Options / CSP 由站方决定，前端看不到失败原因），
              请改用「新窗口打开」，本库文件不受影响。
            </div>
          )}
          <iframe
            className="jr-scholar-frame"
            src={SCHOLAR_URL}
            title="站外学术检索"
            referrerPolicy="no-referrer"
            onLoad={() => setScholarState('loaded')}
          />
        </div>
      ) : (
      <>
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
                <p className="jr-article-abstract">
                  {isReadableDoc(f.ext) ? '上传文献 · 支持沉浸式阅读、解析详情与 AI 导读' : '文件已上传，暂不支持预览'}
                </p>
                <div className="jr-article-actions">
                  {isReadableDoc(f.ext) && (
                    <button
                      className="jr-link jr-link-read"
                      type="button"
                      onClick={() => setReading(f)}
                    >
                      <Icon name="book" size={12} /> 沉浸式阅读
                    </button>
                  )}
                  <a className="jr-link" href={fileDownloadUrl(f.id)} download={f.name}>下载</a>
                  {isReadableDoc(f.ext) && (
                    <button
                      className="jr-link"
                      type="button"
                      disabled={busyId === f.id}
                      onClick={() => void onPreview(f)}
                    >
                      {busyId === f.id ? '解析中…' : '解析详情'}
                    </button>
                  )}
                  {isReadableDoc(f.ext) && (
                    <Link className="jr-link" href="/skill/lit-guide">导读</Link>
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
            <p className="jr-card-note">任意类型均可上传 · 单文件上限见服务端配置（默认 5GB）· PDF 仅支持文字版，扫描件如实报错</p>
          </section>
          <section className="jr-card jr-card-submit">
            <h2 className="jr-card-title">上传你的文献</h2>
            <p className="jr-submit-desc">支持选择任意文件，服务端处理能力以实际上传结果为准。</p>
            <button className="jr-btn-submit" type="button" disabled={uploading} onClick={pickFiles}>
              <Icon name="plus" size={14} /> {uploading ? '上传中……' : 'Submit your article'}
            </button>
          </section>
        </aside>
      </div>
      </>
      )}

      {reading && <ReadingRoom file={reading} onClose={() => setReading(null)} />}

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
            <div className="lib-info-notice">
              {isReadableDoc(info.ext) ? '该文件的正文可被检索引用，可用作对话附件与 AI 导读。' : '文件已上传，暂不支持预览（后端抽不出文本，只能下载原件）。'}
            </div>
            <div className="lib-info-actions">
              {isReadableDoc(info.ext) && (
                <button className="jr-link jr-link-read" type="button"
                  onClick={() => { setReading(info); setInfo(null); }}>
                  <Icon name="book" size={12} /> 沉浸式阅读
                </button>
              )}
              <a className="jr-link" href={fileDownloadUrl(info.id)} download={info.name}>下载</a>
              {isReadableDoc(info.ext) && (
                <Link className="jr-link" href="/skill/lit-guide">导读</Link>
              )}
              <button className="jr-link jr-link-danger" type="button" onClick={() => void onDelete(info)}>删除</button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}