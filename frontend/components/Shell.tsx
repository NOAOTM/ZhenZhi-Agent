'use client';

import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { usePathname } from 'next/navigation';
import { ApiError, AuthUser, fetchHealth, fetchMe, Health, logout, UNAUTHORIZED_EVENT } from '@/lib/api';
import { MODULES, ModuleKey } from '@/lib/modules';
import Sidebar from './Sidebar';
import Header from './Header';
import { Icon } from './Icons';
import { JobsProvider } from './Jobs';
import { HelpPanel } from './Modals';
import ThinkingWindow from './ThinkingWindow';
import AuthScreen from './AuthScreen';

interface AppCtx {
  health: Health | null;
  me: AuthUser;
  signOut: () => void;
  convVersion: number;
  bumpConv: () => void;
  newChatSignal: number;
  bumpNewChat: () => void;
  activeConvId: string | null;
  setActiveConvId: (id: string | null) => void;
  moduleKey: ModuleKey;
  modelOverride: 'auto' | 'fast' | 'big';
  setModelOverride: (v: 'auto' | 'fast' | 'big') => void;
  moduleConv: Record<string, string | null>;
  setModuleConv: (key: string, id: string | null) => void;
}

const Ctx = createContext<AppCtx>({
  health: null, me: { id: '', username: '', role: 'user', status: 'active', created_at: 0 },
  signOut: () => {}, convVersion: 0, bumpConv: () => {}, newChatSignal: 0,
  bumpNewChat: () => {}, activeConvId: null, setActiveConvId: () => {}, moduleKey: 'agent',
  modelOverride: 'auto', setModelOverride: () => {}, moduleConv: {}, setModuleConv: () => {},
});

export const useApp = () => useContext(Ctx);

export function moduleFromPath(pathname: string): ModuleKey {
  if (pathname.startsWith('/figure')) return 'figure';
  if (pathname.startsWith('/polish')) return 'polish';
  if (pathname.startsWith('/translate')) return 'translate';
  return 'agent';
}

export default function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const moduleKey = moduleFromPath(pathname);
  const [me, setMe] = useState<AuthUser | null | undefined>(undefined);
  // 后端暂时问不着（429/重启/断网）时保留「状态未知」，而不是谎报成「未登录」
  const [meErr, setMeErr] = useState<string | null>(null);
  const [meTick, setMeTick] = useState(0);
  const [health, setHealth] = useState<Health | null>(null);
  const [convVersion, setConvVersion] = useState(0);
  const [newChatSignal, setNewChatSignal] = useState(0);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [modelOverride, setModelOverride] = useState<'auto' | 'fast' | 'big'>('auto');
  const [moduleConv, setModuleConvState] = useState<Record<string, string | null>>({});
  const [helpOpen, setHelpOpen] = useState(false);
  const setModuleConv = useCallback((key: string, id: string | null) => {
    setModuleConvState(prev => ({ ...prev, [key]: id }));
  }, []);

  useEffect(() => {
    let alive = true;
    // 只有服务端明确判定「没登录」（401/403）才把用户踢到登录页。
    // 429、后端正在重启、网络抖一下，都不该让一个仍然登录着的人重新输密码。
    const ask = (tries: number) => fetchMe()
      .then(u => { if (alive) { setMe(u); setMeErr(null); } })
      .catch((e: unknown) => {
        if (!alive) return;
        if (e instanceof ApiError && e.kind === 'auth') { setMe(null); return; }
        if (tries > 0) { setTimeout(() => ask(tries - 1), 2500); return; }
        setMeErr(e instanceof ApiError ? `${e.message}（${e.hint}）` : '后端没有响应，暂时无法确认登录状态。');
      });
    ask(2);
    const onUnauthorized = () => setMe(null);
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => { alive = false; window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized); };
  }, [meTick]);

  const signOut = useCallback(() => {
    logout().catch(() => {});
    setMe(null);
  }, []);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      const h = await fetchHealth();
      if (alive) setHealth(h);
    };
    load();
    const t = setInterval(load, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  const bumpConv = useCallback(() => setConvVersion(v => v + 1), []);
  const bumpNewChat = useCallback(() => setNewChatSignal(v => v + 1), []);

  const degraded = health && health.status !== 'ok';
  const reason = health?.llm?.degraded_reason || health?.llm?.error;

  if (me === undefined) {
    if (meErr) {
      return (
        <div style={{ minHeight: '100vh', display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'center', justifyContent: 'center', color: 'var(--color-text-secondary, #666)' }}>
          <div>登录状态暂时无法确认：{meErr}</div>
          <div style={{ fontSize: 12 }}>你并没有被退出登录——这只是后端重启或请求被限流。恢复后点重新校验即可。</div>
          <button className="btn-secondary" type="button" onClick={() => { setMeErr(null); setMeTick(t => t + 1); }}>重新校验</button>
        </div>
      );
    }
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--color-text-secondary, #666)' }}>
        正在校验登录状态……
      </div>
    );
  }
  if (me === null) {
    return <AuthScreen onAuthed={u => setMe(u)} />;
  }

  return (
    <Ctx.Provider value={{
      health, me, signOut, convVersion, bumpConv, newChatSignal, bumpNewChat, activeConvId, setActiveConvId,
      moduleKey, modelOverride, setModelOverride, moduleConv, setModuleConv,
    }}>
      <JobsProvider>
        <div className={`app-shell ${sidebarOpen ? 'sidebar-open' : ''}`} data-module={moduleKey}>
          <Sidebar onNavigate={() => { if (window.innerWidth <= 1280) setSidebarOpen(false); }} />
          <div className="main">
            <Header onToggleSidebar={() => setSidebarOpen(o => !o)} />
            {degraded && (
              <div className="degraded-banner">
                模型服务降级：{reason || '模型暂不可用'}。请求会如实报错、不会编造答案。
                请核对 .env 的 LLM_MODE 与对应服务（Ollama / 兼容 API 密钥）是否可用。
              </div>
            )}
            {health === null && (
              <div className="degraded-banner">
                正在连接后端服务……若长时间无响应，请确认后端已启动（本机 scripts\start.bat，服务器 docker compose up -d）。
              </div>
            )}
            <div className="content">{children}</div>
          </div>
          <button className="support-fab" type="button" title="帮助与自检" onClick={() => setHelpOpen(true)}>
            <Icon name="headset" size={16} /> 在线客服
          </button>
          <ThinkingWindow />
          {helpOpen && <HelpPanel onClose={() => setHelpOpen(false)} />}
        </div>
      </JobsProvider>
    </Ctx.Provider>
  );
}