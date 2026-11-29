'use client';

import { useState, type FormEvent } from 'react';
import { login, register, type AuthUser } from '@/lib/api';
import { Icon } from './Icons';
import './auth.css';

type Mode = 'login' | 'register';

const USERNAME_RE = /^[A-Za-z0-9_\-\u4e00-\u9fa5]+$/;

export default function AuthScreen({ onAuthed }: { onAuthed: (u: AuthUser) => void }) {
  const [mode, setMode] = useState<Mode>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [fieldErrs, setFieldErrs] = useState<{ username?: string; password?: string; confirm?: string }>({});
  const [banner, setBanner] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const switchMode = (m: Mode) => {
    if (busy) return;
    setMode(m);
    setFieldErrs({});
    setBanner(null);
    setConfirm('');
  };

  const validate = (): boolean => {
    const errs: { username?: string; password?: string; confirm?: string } = {};
    const name = username.trim();
    if (name.length < 3 || name.length > 24) {
      errs.username = '用户名长度需为 3-24 个字符';
    } else if (!USERNAME_RE.test(name)) {
      errs.username = '用户名只能包含字母、数字、下划线、横杠或中文';
    }
    if (password.length < 8) {
      errs.password = '密码至少需要 8 位';
    }
    if (mode === 'register' && confirm !== password) {
      errs.confirm = '两次输入的密码不一致';
    }
    setFieldErrs(errs);
    return Object.keys(errs).length === 0;
  };

  const onSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (busy) return;
    setBanner(null);
    if (!validate()) return;
    setBusy(true);
    try {
      const name = username.trim();
      const user = mode === 'login' ? await login(name, password) : await register(name, password);
      onAuthed(user);
    } catch (err) {
      setBanner(err instanceof Error ? err.message : '请求失败，请稍后重试');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-screen">
      <div className="auth-card">
        <div className="auth-brand">
          <span className="auth-brand-icon"><Icon name="logo" size={26} /></span>
          <h1 className="auth-brand-title">科研助手 Keyan</h1>
          <p className="auth-brand-sub">对话 · 文献 · 图表 · 翻译，一站式科研工作台</p>
        </div>

        <div className="auth-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => switchMode('login')}
          >
            登录
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
            onClick={() => switchMode('register')}
          >
            注册
          </button>
        </div>

        {banner && <div className="auth-banner" role="alert">{banner}</div>}

        <form className="auth-form" onSubmit={onSubmit} noValidate>
          <label className="auth-field">
            <span className="auth-label">用户名</span>
            <input
              className={`auth-input ${fieldErrs.username ? 'invalid' : ''}`}
              type="text"
              value={username}
              onChange={e => setUsername(e.target.value)}
              placeholder="3-24 位字母、数字、下划线、横杠或中文"
              autoComplete="username"
              autoFocus
              disabled={busy}
            />
            {fieldErrs.username && <span className="auth-field-err">{fieldErrs.username}</span>}
          </label>

          <label className="auth-field">
            <span className="auth-label">密码</span>
            <input
              className={`auth-input ${fieldErrs.password ? 'invalid' : ''}`}
              type="password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              placeholder="至少 8 位"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              disabled={busy}
            />
            {fieldErrs.password && <span className="auth-field-err">{fieldErrs.password}</span>}
          </label>

          {mode === 'register' && (
            <label className="auth-field">
              <span className="auth-label">确认密码</span>
              <input
                className={`auth-input ${fieldErrs.confirm ? 'invalid' : ''}`}
                type="password"
                value={confirm}
                onChange={e => setConfirm(e.target.value)}
                placeholder="再次输入密码"
                autoComplete="new-password"
                disabled={busy}
              />
              {fieldErrs.confirm && <span className="auth-field-err">{fieldErrs.confirm}</span>}
            </label>
          )}

          <button className="auth-submit" type="submit" disabled={busy}>
            {busy
              ? (mode === 'login' ? '登录中……' : '注册中……')
              : (mode === 'login' ? '登录' : '注册')}
          </button>
        </form>

        <p className="auth-note">
          管理员账号由部署者在服务器 .env 预置；普通用户注册后即可使用全部科研功能。
        </p>
      </div>
    </div>
  );
}