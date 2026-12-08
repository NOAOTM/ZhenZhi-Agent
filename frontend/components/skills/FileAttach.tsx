'use client';

/**
 * 三个「主题型」板块共用的依据附件选择器（知识前沿 / 美食 / 灵感）。
 *
 * 只做一件事：把选中的 file_id 交给后端，由 /api/jobs 那条通道抽相关片段。
 * 前端从不读文件正文——能抽出什么正文由服务端解析结果说了算，所以这里
 * 只按 isReadableDoc 置灰，不对「到底能不能解析」下结论。
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FileMeta, isReadableDoc, listFiles, uploadFile } from '@/lib/api';
import { Icon } from '../Icons';
import './fileAttach.css';

export const MAX_ATTACH = 5;

export default function FileAttach({ fileIds, onChange, compact = false }: {
  fileIds: string[];
  onChange: (ids: string[]) => void;
  compact?: boolean;
}) {
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [open, setOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    listFiles()
      .then(fs => setFiles(prev => (prev.length ? mergeById(fs, prev) : fs)))
      .catch(() => setNotice('文献库读取失败，仍可上传新文件。'));
  }, []);

  const toggle = useCallback((id: string) => {
    onChange(fileIds.includes(id)
      ? fileIds.filter(x => x !== id)
      : fileIds.length >= MAX_ATTACH ? fileIds : [...fileIds, id]);
  }, [fileIds, onChange]);

  const onUpload = useCallback(async (list: FileList | null) => {
    const picked = Array.from(list || []).slice(0, MAX_ATTACH);
    if (!picked.length) return;
    setUploading(true);
    setNotice(null);
    const added: FileMeta[] = [];
    const failed: string[] = [];
    for (const f of picked) {
      try {
        added.push(await uploadFile(f));
      } catch (e) {
        failed.push(`「${f.name}」${e instanceof Error ? e.message : '上传失败'}`);
      }
    }
    if (added.length) {
      setFiles(prev => mergeById(added, prev));
      // 抽得出正文的才自动勾上：勾一个解析不出文本的文件只会白烧一次任务
      onChange(Array.from(new Set([
        ...fileIds,
        ...added.filter(m => isReadableDoc(m.ext)).map(m => m.id),
      ])).slice(0, MAX_ATTACH));
      const auto = added.filter(m => isReadableDoc(m.ext)).length;
      setNotice(`已上传 ${added.length} 个，其中 ${auto} 个已勾为本次依据。`);
      setOpen(true);
    }
    if (failed.length) setNotice(failed.join('；'));
    setUploading(false);
    if (inputRef.current) inputRef.current.value = '';
  }, [fileIds, onChange]);

  const attached = fileIds.map(id => files.find(f => f.id === id)?.name).filter(Boolean) as string[];

  return (
    <div className="fa-root">
      <input
        ref={inputRef} type="file" multiple style={{ display: 'none' }} disabled={uploading}
        onChange={e => void onUpload(e.target.files)}
      />
      <div className="fa-head">
        <button className="fa-btn" type="button" onClick={() => setOpen(o => !o)}
          aria-expanded={open}>
          <Icon name="clip" size={13} /> 依据附件（{fileIds.length}/{MAX_ATTACH}）
          <Icon name="chevron" size={12} className={open ? 'fa-up' : ''} />
        </button>
        {!compact && !fileIds.length && (
          <span className="fa-hint">不挂附件时，内容仅来自模型知识。</span>
        )}
      </div>
      {open && (
        <div className="fa-panel">
          <div className="fa-panel-head">
            <span>勾选文献库文件，模型只允许引用其中抽出的片段</span>
            <button className="fa-btn fa-btn-mini" type="button" disabled={uploading}
              onClick={() => inputRef.current?.click()}>
              <Icon name="plus" size={12} /> {uploading ? '上传中…' : '上传新文件'}
            </button>
          </div>
          {files.length === 0 && <p className="fa-empty">文献库是空的，点「上传新文件」直接传 PDF / Excel / CSV / Word。</p>}
          <ul className="fa-list">
            {files.map(f => {
              const ok = isReadableDoc(f.ext);
              return (
                <li key={f.id}>
                  <label className={ok ? '' : 'is-dim'} title={ok ? f.name : '该类型抽不出正文，不能作依据'}>
                    <input type="checkbox" disabled={!ok} checked={fileIds.includes(f.id)}
                      onChange={() => toggle(f.id)} />
                    <Icon name={ok ? 'doc' : 'box'} size={13} />
                    <span className="fa-name">{f.name}</span>
                    <em>{ok ? f.ext.toUpperCase() : '不可检索'}</em>
                  </label>
                </li>
              );
            })}
          </ul>
          <p className="fa-note">任意类型都能上传；能否抽出正文以后端解析结果为准（扫描件会如实报错）。</p>
        </div>
      )}
      {attached.length > 0 && (
        <div className="fa-attached">
          {attached.map(n => <span key={n} className="fa-chip">{n}</span>)}
          <button className="fa-btn fa-btn-mini" type="button"
            onClick={() => { onChange([]); setNotice('已清除全部依据附件。'); }}>清除</button>
        </div>
      )}
      {notice && <div className="fa-notice">{notice}</div>}
    </div>
  );
}

/** 新上传的排前面，按 id 去重，避免重复键与「上传后找不到自己」 */
function mergeById(added: FileMeta[], prev: FileMeta[]): FileMeta[] {
  const seen = new Set(added.map(a => a.id));
  return [...added, ...prev.filter(f => !seen.has(f.id))];
}
