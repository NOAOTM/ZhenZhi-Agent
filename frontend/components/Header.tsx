'use client';

import React, { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { MODULES } from '@/lib/modules';
import { fetchProfile, fetchStats, saveProfile } from '@/lib/api';
import { Icon, TextIcon } from './Icons';
import Pop from './Pop';
import { useApp } from './Shell';
import { useJobs } from './Jobs';
import { JobsPanel, UsagePanel } from './Modals';
import AdminPanel from './AdminPanel';

export default function Header({ onToggleSidebar }: { onToggleSidebar: () => void }) {
  const { health, moduleKey, bumpNewChat, setActiveConvId, convVersion, me, signOut } = useApp();
  const { runningCount } = useJobs();
  const router = useRouter();
  const config = MODULES[moduleKey];
  const online = health?.status === 'ok';

  const [tokens, setTokens] = useState<number | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [usageOpen, setUsageOpen] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);
  const [adminOpen, setAdminOpen] = useState(false);
  const [nickname, setNickname] = useState('');
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [saveErr, setSaveErr] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetchStats().then(s => setTokens(s.tokens_est)).catch(() => setTokens(null));
  }, [convVersion]);

  useEffect(() => {
    fetchProfile().then(p => setNickname(p.nickname)).catch(() => setNickname(''));
  }, []);

  const commitName = async () => {
    const name = draft.trim();
    if (!name) { setSaveErr('昵称不能为空'); return; }
    try {
      const p = await saveProfile(name);
      setNickname(p.nickname);
      setEditing(false);
      setSaveErr(null);
    } catch (e: any) {
      setSaveErr(e?.message || '保存失败');
    }
  };

  const tokenLabel = tokens === null ? '用量' : tokens >= 10000 ? `${(tokens / 10000).toFixed(1)}万` : `${tokens}`;

  return (
    <header className="header">
      <div className="header-left">
        <button className="icon-btn" type="button" onClick={onToggleSidebar} aria-label="切换侧栏">
          <Icon name="panel" size={18} />
        </button>
        <div className="header-icon">
          {moduleKey === 'polish' ? <TextIcon text="Aa" /> : <Icon name={config.navIcon} size={18} />}
        </div>
        <div>
          <div className="header-title">{config.headerTitle}</div>
          <div className="header-sub">{config.headerSub}</div>
        </div>
      </div>
      <div className="header-right">
        <button
          className="new-chat-btn"
          type="button"
          onClick={() => { bumpNewChat(); setActiveConvId(null); router.push(config.path); }}
        >
          新的对话 <Icon name="plus" size={14} />
        </button>
        <span className="online">
          <span className={`online-dot ${online ? '' : 'bad'}`} />
          {online ? '工作台在线' : '工作台降级'}
        </span>
        <button className="token-pill" type="button" title="查看真实用量统计" onClick={() => setUsageOpen(true)}>
          <Icon name="sparkle" size={14} /> {tokenLabel} 用量
        </button>
        <button className="icon-btn bell-btn" type="button" title="任务中心" onClick={() => setJobsOpen(true)}>
          <Icon name="bell" size={18} />
          {runningCount > 0 && <span className="bell-badge">{runningCount}</span>}
        </button>
        <Link href="/prefs" className="icon-btn" aria-label="研究偏好">
          <Icon name="gear" size={18} />
        </Link>
        <div className="pop-anchor" ref={menuRef}>
          <button className="avatar" type="button" title="账户菜单" onClick={() => setMenuOpen(o => !o)}>
            {(nickname || '研').slice(0, 1).toUpperCase()}
          </button>
          <Pop anchorRef={menuRef} open={menuOpen} onClose={() => setMenuOpen(false)} width={260}>
            <div className="reason-title">
              <Icon name="prefs" size={16} /> {me.username}{me.role === 'admin' ? '（管理员）' : ''}
            </div>
            {editing ? (
              <div className="nick-edit">
                <input value={draft} onChange={e => setDraft(e.target.value)} maxLength={24}
                       onKeyDown={e => { if (e.key === 'Enter') void commitName(); }} />
                <button className="btn-secondary" type="button" onClick={() => void commitName()}>保存</button>
                <button className="btn-secondary" type="button" onClick={() => { setEditing(false); setSaveErr(null); }}>取消</button>
              </div>
            ) : (
              <button className="reason-opt" type="button" onClick={() => { setDraft(nickname); setEditing(true); }}>
                <div className="reason-label">{nickname || '研究者'}</div>
                <div className="reason-desc">点击修改昵称（保存在后端）</div>
              </button>
            )}
            {saveErr && <div className="chat-error">{saveErr}</div>}
            <button className="reason-opt" type="button" onClick={() => { setMenuOpen(false); setUsageOpen(true); }}>
              <div className="reason-label">用量统计</div>
              <div className="reason-desc">会话 / 消息 / token / 换模指标</div>
            </button>
            <button className="reason-opt" type="button" onClick={() => { setMenuOpen(false); setJobsOpen(true); }}>
              <div className="reason-label">任务中心</div>
              <div className="reason-desc">{runningCount > 0 ? `${runningCount} 个任务运行中` : '查看历史任务与产物'}</div>
            </button>
            <button className="reason-opt" type="button" onClick={() => { setMenuOpen(false); router.push('/skill/library'); }}>
              <div className="reason-label">我的文献库</div>
              <div className="reason-desc">上传 / 管理 / 下载文件</div>
            </button>
            {me.role === 'admin' && (
              <button className="reason-opt" type="button" onClick={() => { setMenuOpen(false); setAdminOpen(true); }}>
                <div className="reason-label">用户管理</div>
                <div className="reason-desc">查看 / 禁用 / 删除注册用户，重置密码</div>
              </button>
            )}
            <button className="reason-opt" type="button" onClick={() => { setMenuOpen(false); signOut(); }}>
              <div className="reason-label">退出登录</div>
              <div className="reason-desc">结束当前会话，返回登录页</div>
            </button>
          </Pop>
        </div>
      </div>
      {usageOpen && <UsagePanel onClose={() => setUsageOpen(false)} />}
      {jobsOpen && <JobsPanel onClose={() => setJobsOpen(false)} />}
      {adminOpen && <AdminPanel onClose={() => setAdminOpen(false)} me={me} />}
    </header>
  );
}