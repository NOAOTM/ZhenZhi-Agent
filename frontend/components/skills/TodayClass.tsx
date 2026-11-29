'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { ScheduleItem, addSchedule, deleteSchedule, fetchSchedule, updateSchedule } from '@/lib/api';
import { Icon } from '../Icons';

const DAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

const toMin = (t: string): number => {
  const [h, m] = t.split(':').map(Number);
  return (h || 0) * 60 + (m || 0);
};
const fromMin = (n: number): string =>
  `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`;

interface FormState {
  title: string; weekday: number; start: string; end: string; weeks: string; location: string;
}
const EMPTY: FormState = { title: '', weekday: 1, start: '08:00', end: '09:40', weeks: '', location: '' };

export default function TodayClass() {
  const [items, setItems] = useState<ScheduleItem[]>([]);
  const [form, setForm] = useState<FormState>(EMPTY);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    fetchSchedule()
      .then(setItems)
      .catch(e => setError(e?.message || '课程表不可用'))
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  const today = ((new Date().getDay() + 6) % 7) + 1;

  const submit = async () => {
    setError(null);
    if (!form.title.trim()) { setError('请填写课程名称。'); return; }
    const start_min = toMin(form.start);
    const end_min = toMin(form.end);
    if (end_min <= start_min) { setError('结束时间必须晚于开始时间。'); return; }
    const item: ScheduleItem = {
      title: form.title.trim(), weekday: form.weekday, start_min, end_min,
      weeks: form.weeks.trim(), location: form.location.trim(),
    };
    try {
      if (editingId) await updateSchedule(editingId, item);
      else await addSchedule(item);
      setForm(EMPTY);
      setEditingId(null);
      load();
    } catch (e: any) {
      setError(e?.message || '保存失败');
    }
  };

  const onEdit = (it: ScheduleItem) => {
    setEditingId(it.id || null);
    setForm({
      title: it.title, weekday: it.weekday,
      start: fromMin(it.start_min), end: fromMin(it.end_min),
      weeks: it.weeks || '', location: it.location || '',
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const onDelete = async (it: ScheduleItem) => {
    if (!it.id || !window.confirm(`删除课程「${it.title}」？`)) return;
    try {
      await deleteSchedule(it.id);
      if (editingId === it.id) { setEditingId(null); setForm(EMPTY); }
      load();
    } catch (e: any) {
      setError(e?.message || '删除失败');
    }
  };

  const set = (patch: Partial<FormState>) => setForm(f => ({ ...f, ...patch }));

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="grid" size={20} /></span>
        <div>
          <h1 className="skill-head-title">今日课程</h1>
          <p className="skill-head-desc">维护你的每周课程表，数据保存在后端数据库；今天的列会高亮显示。</p>
        </div>
      </div>

      <div className="skill-card">
        <div className="skill-field-label">{editingId ? '编辑课程' : '添加课程'}</div>
        <div className="sched-form">
          <label className="skill-field">
            <span className="skill-field-label">课程名称</span>
            <input className="skill-input" value={form.title} placeholder="例如：高等数学" onChange={e => set({ title: e.target.value })} />
          </label>
          <label className="skill-field">
            <span className="skill-field-label">星期</span>
            <select className="skill-input" value={form.weekday} onChange={e => set({ weekday: Number(e.target.value) })}>
              {DAYS.map((d, i) => <option key={d} value={i + 1}>{d}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">开始</span>
            <input className="skill-input" type="time" value={form.start} onChange={e => set({ start: e.target.value })} />
          </label>
          <label className="skill-field">
            <span className="skill-field-label">结束</span>
            <input className="skill-input" type="time" value={form.end} onChange={e => set({ end: e.target.value })} />
          </label>
          <label className="skill-field">
            <span className="skill-field-label">周次（可选）</span>
            <input className="skill-input" value={form.weeks} placeholder="1-16 周" onChange={e => set({ weeks: e.target.value })} />
          </label>
          <label className="skill-field">
            <span className="skill-field-label">地点（可选）</span>
            <input className="skill-input" value={form.location} placeholder="教三-201" onChange={e => set({ location: e.target.value })} />
          </label>
        </div>
        <div className="skill-toolbar">
          <button className="send-btn skill-run" type="button" onClick={() => void submit()}>
            <Icon name="check" size={14} /> {editingId ? '保存修改' : '添加课程'}
          </button>
          {editingId && (
            <button className="btn-secondary" type="button" onClick={() => { setEditingId(null); setForm(EMPTY); }}>取消编辑</button>
          )}
        </div>
        {error && <div className="chat-error">{error}</div>}
      </div>

      {loading && <div className="modal-loading">读取课程表……</div>}
      <div className="sched-grid">
        {DAYS.map((d, i) => {
          const day = i + 1;
          const list = items.filter(it => it.weekday === day).sort((a, b) => a.start_min - b.start_min);
          return (
            <div key={d} className={`sched-col ${day === today ? 'today' : ''}`}>
              <div className="sched-col-head">{d}{day === today ? ' · 今天' : ''}</div>
              {list.length === 0 && <div className="sched-empty">无课程</div>}
              {list.map(it => (
                <div key={it.id} className="sched-item">
                  <div className="sched-item-title">{it.title}</div>
                  <div className="sched-item-meta">{fromMin(it.start_min)}–{fromMin(it.end_min)}</div>
                  {(it.weeks || it.location) && (
                    <div className="sched-item-meta">{[it.weeks, it.location].filter(Boolean).join(' · ')}</div>
                  )}
                  <div className="sched-item-actions">
                    <button className="btn-secondary" type="button" onClick={() => onEdit(it)}>编辑</button>
                    <button className="btn-secondary is-danger" type="button" onClick={() => void onDelete(it)}>删除</button>
                  </div>
                </div>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}