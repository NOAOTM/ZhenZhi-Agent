'use client';

import React, { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { Conversation, deleteConversation, fetchConversations, fetchProfile } from '@/lib/api';
import { MORE_SKILLS, MODULES, ModuleKey } from '@/lib/modules';
import { Icon, TextIcon } from './Icons';
import { useApp } from './Shell';
import { useJobs } from './Jobs';
import { JobsPanel, WorkspacePicker } from './Modals';

const NAV_ACCENTS: Record<ModuleKey, string> = {
  agent: 'var(--color-primary)',
  figure: 'var(--color-figure)',
  polish: 'var(--color-polish)',
  translate: 'var(--color-translate)',
};

export default function Sidebar({ onNavigate }: { onNavigate: () => void }) {
  const pathname = usePathname();
  const router = useRouter();
  const { convVersion, bumpConv, bumpNewChat, activeConvId, setActiveConvId, moduleKey, moduleConv, me } = useApp();
  const { runningCount } = useJobs();
  const config = MODULES[moduleKey];
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [query, setQuery] = useState('');
  const [moreOpen, setMoreOpen] = useState(true);
  const [wsOpen, setWsOpen] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);
  const [nickname, setNickname] = useState('');

  useEffect(() => {
    fetchProfile().then(p => setNickname(p.nickname)).catch(() => setNickname(''));
  }, []);

  useEffect(() => {
    let alive = true;
    fetchConversations(moduleKey)
      .then(list => { if (alive) setConvs(list); })
      .catch(() => { if (alive) setConvs([]); });
    return () => { alive = false; };
  }, [moduleKey, convVersion]);

  const filtered = useMemo(
    () => convs.filter(c => !query || c.title.toLowerCase().includes(query.toLowerCase())),
    [convs, query],
  );

  const navItems: { key: ModuleKey | 'prefs' | 'openui' | 'realfeed'; label: string; icon: React.ReactNode; path: string; accent: string }[] = [
    ...(['agent', 'figure', 'polish', 'translate'] as ModuleKey[]).map(k => ({
      key: k,
      label: MODULES[k].navLabel,
      icon: k === 'polish'
        ? <TextIcon text="Aa" />
        : <Icon name={MODULES[k].navIcon} size={18} />,
      path: MODULES[k].path,
      accent: NAV_ACCENTS[k],
    })),
    { key: 'openui', label: '界面生成', icon: <Icon name="sparkle" size={18} />, path: '/openui', accent: 'var(--color-primary)' },
    { key: 'realfeed', label: '灵感前沿', icon: <Icon name="sparkle" size={18} />, path: '/realfeed', accent: 'var(--color-primary)' },
    { key: 'prefs', label: '研究偏好', icon: <Icon name="prefs" size={18} />, path: '/prefs', accent: 'var(--color-settings)' },
  ];

  const isActive = (path: string) => path === '/' ? pathname === '/' : pathname.startsWith(path);

  return (
    <aside className="sidebar">
      <div className="side-top">
        <Link href="/" className="side-logo" onClick={onNavigate}>
          <Icon name="logo" size={22} /> 科研 Agent
        </Link>
      </div>

      <button
        className="new-task"
        type="button"
        onClick={() => { bumpNewChat(); setActiveConvId(null); router.push(config.path); onNavigate(); }}
      >
        <Icon name="edit" size={16} /> {config.newTaskLabel}
      </button>

      <div className="side-mid">
        <nav className="nav">
          {navItems.map(item => (
            <Link
              key={item.key}
              href={item.key === 'prefs' || item.key === 'openui' ? item.path
                : `${item.path}${moduleConv[item.key] ? `?c=${moduleConv[item.key]}` : ''}`}
              className={`nav-item ${isActive(item.path) ? 'active' : ''}`}
              style={{ '--nav-accent': item.accent } as React.CSSProperties}
              onClick={onNavigate}
            >
              {item.icon} {item.label}
            </Link>
          ))}
        </nav>

        <div>
          <button className="more-toggle" type="button" onClick={() => setMoreOpen(o => !o)}>
            <span className="left"><Icon name="sparkle" size={16} /> 更多技能</span>
            <Icon name="chevron" size={14} className={moreOpen ? 'chev-open' : ''} />
          </button>
          {moreOpen && (
            <div className="more-list">
              {MORE_SKILLS.map(s => (
                <Link
                  key={s.id}
                  href={`/skill/${s.id}`}
                  className={`nav-item ${pathname === `/skill/${s.id}` ? 'active' : ''}`}
                  onClick={onNavigate}
                >
                  <Icon name="sparkle" size={14} /> {s.label}
                </Link>
              ))}
            </div>
          )}
        </div>

        <button className="workspace-card" type="button" title="切换工作区" onClick={() => setWsOpen(true)}>
          <div className="ws-label">当前工作区 <Icon name="chevron" size={12} /></div>
          <div className="ws-name">{config.workspace}</div>
        </button>
      </div>

      <div className="conv-section">
        <div className="conv-head">
          <span>{config.listLabel}</span>
          <span>{convs.length}</span>
        </div>
        <div className="conv-search">
          <Icon name="search" size={14} />
          <input placeholder="搜索对话" value={query} onChange={e => setQuery(e.target.value)} />
        </div>
        {filtered.length === 0 ? (
          <div className="conv-empty">
            <Icon name="bubble" size={24} />
            <div>新的想法，从这里开始</div>
            <div>发送消息后，对话会保存在这里</div>
          </div>
        ) : (
          <div className="conv-list">
            {filtered.map(c => (
              <button
                key={c.id}
                type="button"
                className={`conv-item ${activeConvId === c.id ? 'active' : ''}`}
                onClick={() => { setActiveConvId(c.id); router.push(`${config.path}?c=${c.id}`); onNavigate(); }}
              >
                <span className="title">{c.title}</span>
                <span
                  className="del"
                  role="button"
                  aria-label="删除对话"
                  onClick={async e => {
                    e.stopPropagation();
                    await deleteConversation(c.id).catch(() => {});
                    if (activeConvId === c.id) { setActiveConvId(null); router.push(config.path); }
                    bumpConv();
                  }}
                >
                  <Icon name="trash" size={14} />
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="side-user">
        <div className="avatar">{(nickname || '研').slice(0, 1).toUpperCase()}</div>
        <div className="user-meta">
          <div className="user-name">{nickname || '研究者'}</div>
          <div className="user-sub">{me.role === 'admin' ? '管理员 · 可管理所有用户' : '已登录 · 数据按账户隔离'}</div>
        </div>
        <div className="user-actions">
          <button className="icon-btn" type="button" title="我的文献库" onClick={() => router.push('/skill/library')}>
            <Icon name="box" size={16} />
          </button>
          <button className="icon-btn bell-btn" type="button" title="任务中心" onClick={() => setJobsOpen(true)}>
            <Icon name="bell" size={16} />
            {runningCount > 0 && <span className="bell-badge">{runningCount}</span>}
          </button>
        </div>
      </div>
      {wsOpen && <WorkspacePicker onClose={() => setWsOpen(false)} />}
      {jobsOpen && <JobsPanel onClose={() => setJobsOpen(false)} />}
    </aside>
  );
}