'use client';

import { Fragment, useEffect, useState, type FormEvent } from 'react';
import {
  deleteUser, fetchUsers, patchUser,
  type AdminUser, type AuthUser,
} from '@/lib/api';
import { Icon } from './Icons';
import { Modal } from './Modals';
import './admin.css';

const errMsg = (e: unknown): string =>
  e instanceof Error ? e.message : '操作失败，请稍后重试';

export default function AdminPanel({ onClose, me }: { onClose: () => void; me: AuthUser }) {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [resetId, setResetId] = useState<string | null>(null);
  const [resetPwd, setResetPwd] = useState('');
  const [resetConfirm, setResetConfirm] = useState('');
  const [resetErr, setResetErr] = useState<string | null>(null);

  const load = async () => {
    try {
      setUsers(await fetchUsers());
    } catch (e) {
      setErr(errMsg(e));
    }
  };

  useEffect(() => {
    setErr(null);
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refresh = async () => {
    setErr(null);
    await load();
  };

  /** 执行一次行操作，成功后重新拉取列表；失败展示真实错误。 */
  const act = async (id: string, fn: () => Promise<unknown>): Promise<boolean> => {
    setErr(null);
    setBusyId(id);
    try {
      await fn();
      await load();
      return true;
    } catch (e) {
      setErr(errMsg(e));
      return false;
    } finally {
      setBusyId(null);
    }
  };

  const toggleReset = (id: string) => {
    setResetId(prev => (prev === id ? null : id));
    setResetPwd('');
    setResetConfirm('');
    setResetErr(null);
  };

  const submitReset = async (e: FormEvent<HTMLFormElement>, u: AdminUser) => {
    e.preventDefault();
    if (busyId) return;
    if (resetPwd.length < 8) {
      setResetErr('新密码至少需要 8 位');
      return;
    }
    if (resetConfirm !== resetPwd) {
      setResetErr('两次输入的密码不一致');
      return;
    }
    setResetErr(null);
    const ok = await act(u.id, () => patchUser(u.id, { password: resetPwd }));
    if (ok) {
      setResetId(null);
      setResetPwd('');
      setResetConfirm('');
    }
  };

  const removeUser = (u: AdminUser) => {
    if (busyId) return;
    if (!window.confirm(`确定删除用户「${u.username}」？其对话、文献与任务将一并删除，不可恢复。`)) return;
    void act(u.id, () => deleteUser(u.id));
  };

  const disabledCount = users ? users.filter(u => u.status === 'disabled').length : 0;

  return (
    <Modal title="用户管理" onClose={onClose} wide>
      <div className="adm-wrap">
        {err && <div className="adm-banner" role="alert">{err}</div>}

        <div className="adm-top">
          <div className="adm-stats">
            <div className="adm-stat">
              <b>{users ? users.length : '—'}</b>
              <span>总用户数</span>
            </div>
            <div className="adm-stat">
              <b>{users ? disabledCount : '—'}</b>
              <span>禁用数</span>
            </div>
          </div>
          <button className="adm-btn" type="button" onClick={() => void refresh()} disabled={busyId !== null}>
            <Icon name="refresh" size={13} /> 刷新
          </button>
        </div>

        {users === null && !err && <div className="adm-loading">读取中……</div>}
        {users !== null && users.length === 0 && (
          <div className="adm-empty">暂无用户。普通用户可在登录页注册后出现在这里。</div>
        )}

        {users !== null && users.length > 0 && (
          <div className="adm-table-wrap">
            <table className="adm-table">
              <thead>
                <tr>
                  <th>用户名</th>
                  <th>角色</th>
                  <th>状态</th>
                  <th>注册时间</th>
                  <th className="adm-num">对话数</th>
                  <th className="adm-num">文献数</th>
                  <th className="adm-num">任务数</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map(u => {
                  const isMe = u.id === me.id;
                  const rowBusy = busyId === u.id;
                  return (
                    <Fragment key={u.id}>
                      <tr className={isMe ? 'adm-me' : undefined}>
                        <td className="adm-name">
                          {u.username}
                          {isMe && <span className="adm-badge me">当前账号</span>}
                        </td>
                        <td>
                          <span className={`adm-badge ${u.role === 'admin' ? 'admin' : 'user'}`}>
                            {u.role === 'admin' ? '管理员' : '普通用户'}
                          </span>
                        </td>
                        <td>
                          <span className={`adm-badge ${u.status === 'active' ? 'active' : 'disabled'}`}>
                            {u.status === 'active' ? '正常' : '已禁用'}
                          </span>
                        </td>
                        <td className="adm-date">{new Date(u.created_at * 1000).toLocaleDateString('zh-CN')}</td>
                        <td className="adm-num">{u.convs}</td>
                        <td className="adm-num">{u.files}</td>
                        <td className="adm-num">{u.jobs}</td>
                        <td>
                          {!isMe && (
                            <div className="adm-actions">
                              <button
                                className="adm-btn"
                                type="button"
                                disabled={busyId !== null}
                                onClick={() => void act(u.id, () =>
                                  patchUser(u.id, { status: u.status === 'active' ? 'disabled' : 'active' }))}
                              >
                                {rowBusy ? '处理中……' : u.status === 'active' ? '禁用' : '启用'}
                              </button>
                              <button
                                className="adm-btn"
                                type="button"
                                disabled={busyId !== null}
                                onClick={() => void act(u.id, () =>
                                  patchUser(u.id, { role: u.role === 'admin' ? 'user' : 'admin' }))}
                              >
                                {u.role === 'admin' ? '改为普通用户' : '设为管理员'}
                              </button>
                              <button
                                className={`adm-btn ${resetId === u.id ? 'on' : ''}`}
                                type="button"
                                disabled={busyId !== null}
                                onClick={() => toggleReset(u.id)}
                              >
                                重置密码
                              </button>
                              <button
                                className="adm-btn danger"
                                type="button"
                                disabled={busyId !== null}
                                onClick={() => removeUser(u)}
                              >
                                <Icon name="trash" size={12} /> 删除
                              </button>
                            </div>
                          )}
                        </td>
                      </tr>
                      {resetId === u.id && !isMe && (
                        <tr className="adm-reset-row">
                          <td colSpan={8}>
                            <form className="adm-reset-form" onSubmit={e => void submitReset(e, u)}>
                              <span className="adm-reset-label">为「{u.username}」重置密码：</span>
                              <input
                                className={`adm-input ${resetErr ? 'invalid' : ''}`}
                                type="password"
                                value={resetPwd}
                                onChange={e => setResetPwd(e.target.value)}
                                placeholder="新密码（至少 8 位）"
                                autoComplete="new-password"
                                disabled={busyId !== null}
                              />
                              <input
                                className={`adm-input ${resetErr ? 'invalid' : ''}`}
                                type="password"
                                value={resetConfirm}
                                onChange={e => setResetConfirm(e.target.value)}
                                placeholder="确认新密码"
                                autoComplete="new-password"
                                disabled={busyId !== null}
                              />
                              <button className="adm-btn primary" type="submit" disabled={busyId !== null}>
                                {rowBusy ? '提交中……' : '确认重置'}
                              </button>
                              <button className="adm-btn" type="button" onClick={() => toggleReset(u.id)} disabled={busyId !== null}>
                                取消
                              </button>
                              {resetErr && <span className="adm-reset-err">{resetErr}</span>}
                            </form>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Modal>
  );
}