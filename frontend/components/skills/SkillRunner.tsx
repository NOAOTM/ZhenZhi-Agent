'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { FileMeta, JobKind, artifactUrl, isReadableDoc, listFiles, uploadFile } from '@/lib/api';
import { useJobs } from '../Jobs';
import { useApp } from '../Shell';
import ReasoningDropdown from '../ReasoningDropdown';
import TaskProgressPanel from '../TaskProgressPanel';
import { Icon } from '../Icons';

type SkillKind = 'lit-guide' | 'knowledge-front' | 'food';

const CFG: Record<SkillKind, {
  title: string; desc: string; mode: 'doc' | 'topic';
  topicLabel: string; topicPh: string; extraPh: string;
}> = {
  'lit-guide': {
    title: '文献导读', mode: 'doc',
    desc: '上传文字版 PDF / TXT / MD，或直接粘贴全文，生成七节结构化导读。导读仅依据原文，不引入外部知识。',
    topicLabel: '文献全文', topicPh: '粘贴文献全文（至少 40 字）……', extraPh: '',
  },
  'knowledge-front': {
    title: '知识前沿', mode: 'topic',
    desc: '输入研究方向，梳理该领域的知识脉络与前沿要点。内容来自模型知识，非实时检索，重要结论请核对原始文献。',
    topicLabel: '研究方向', topicPh: '例如：钙钛矿太阳能电池的界面钝化策略', extraPh: '补充要求（可选）：侧重近三年的方法演进……',
  },
  food: {
    title: '美食推荐', mode: 'topic',
    desc: '告诉它你的口味、预算或场景，给出可操作的美食推荐。推荐基于模型知识，营业信息请以实际为准。',
    topicLabel: '口味 / 场景', topicPh: '例如：学校附近，人均 30 元，想吃辣', extraPh: '补充要求（可选）：不要香菜……',
  },
};

export default function SkillRunner({ kind }: { kind: SkillKind }) {
  const cfg = CFG[kind];
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const { modelOverride } = useApp();
  const [topic, setTopic] = useState('');
  const [extra, setExtra] = useState('');
  const [paste, setPaste] = useState('');
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [fileId, setFileId] = useState<string | null>(null);
  const [level, setLevel] = useState('deep');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  // 组会 PPT 是独立任务（kind=ppt），和导读共用同一个任务引擎与进度组件
  const [pptId, setPptId] = useState<string | null>(null);
  const [pptError, setPptError] = useState<string | null>(null);

  useEffect(() => {
    if (cfg.mode !== 'doc') return;
    // 候选列表按「正文抽得出来」筛，不再只看 pdf/txt/md；上传本身不设类型门槛
    listFiles().then(fs => setFiles(fs.filter(f => isReadableDoc(f.ext)))).catch(() => {});
    void restoreLatest('ppt' as JobKind);
  }, [cfg.mode, restoreLatest]);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === kind);
    const running = mine.filter(j => j.status === 'running');
    if (running.length) setJobId(running[running.length - 1].id);
    else if (mine.length) setJobId(mine[mine.length - 1].id);
    else void restoreLatest(kind as JobKind);
  }, [jobs, jobId, kind, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';

  useEffect(() => {
    if (cfg.mode !== 'doc') return;
    if (pptId && jobs[pptId]) return;
    const mine = Object.values(jobs).filter(j => j.kind === 'ppt');
    const live = mine.filter(j => j.status === 'running');
    const pick = live[live.length - 1] || mine[mine.length - 1];
    if (pick) setPptId(pick.id);
  }, [jobs, pptId, cfg.mode]);

  const makePpt = useCallback(async () => {
    setPptError(null);
    if (!fileId && paste.trim().length < 40) {
      setPptError('请先选择文献库中的文件，或粘贴不少于 40 字的文献全文，再生成组会 PPT。');
      return;
    }
    const override = modelOverride === 'auto' ? null : modelOverride;
    const payload = fileId
      ? { file_id: fileId, level, model_override: override }
      : { text: paste, level, model_override: override };
    try {
      setPptId(await start('ppt' as JobKind, payload));
    } catch (e: any) {
      setPptError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [fileId, paste, level, modelOverride, start]);

  const pptJob = pptId ? jobs[pptId] : undefined;
  const pptRunning = pptJob?.status === 'running';

  const submit = useCallback(async () => {
    setError(null);
    const override = modelOverride === 'auto' ? null : modelOverride;
    let payload: Record<string, unknown>;
    if (cfg.mode === 'doc') {
      if (!fileId && paste.trim().length < 40) {
        setError('请选择文献库文件，或粘贴至少 40 字的文献全文。');
        return;
      }
      payload = fileId ? { file_id: fileId, level, model_override: override } : { text: paste, level, model_override: override };
    } else {
      if (!topic.trim()) { setError(`请先填写「${cfg.topicLabel}」。`); return; }
      payload = { topic, extra, level, model_override: override };
    }
    try {
      const id = await start(kind as JobKind, payload);
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [cfg, fileId, paste, topic, extra, level, modelOverride, kind, start]);

  const onUpload = async (file: File) => {
    setUploading(true);
    setError(null);
    setUploadNotice(null);
    try {
      const meta = await uploadFile(file);
      setFiles(prev => [meta, ...prev]);
      setFileId(meta.id);
      if (meta.notice) setUploadNotice(meta.notice);
    } catch (e: any) {
      setError(e?.message || '上传失败');
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="sparkle" size={20} /></span>
        <div>
          <h1 className="skill-head-title">{cfg.title}</h1>
          <p className="skill-head-desc">{cfg.desc}</p>
        </div>
      </div>

      <div className="skill-card">
        {cfg.mode === 'doc' ? (
          <>
            <div className="skill-field-label">从文献库选择（PDF / TXT / MD）</div>
            <div className="skill-files">
              {files.length === 0 && <div className="skill-empty">文献库暂无可用文档，可上传或粘贴全文。</div>}
              {files.map(f => (
                <button
                  key={f.id}
                  type="button"
                  className={`skill-file-row ${fileId === f.id ? 'selected' : ''}`}
                  onClick={() => setFileId(fileId === f.id ? null : f.id)}
                >
                  <Icon name="doc" size={15} />
                  <span className="picker-name">{f.name}</span>
                  <span className="picker-meta">
                    {(f.size / 1024).toFixed(1)} KB
                    {f.pages ? ` · 共 ${f.pages} 页` : ''}
                    {f.chunks ? ` · ${f.chunks} 块` : ''}
                  </span>
                  {fileId === f.id && <Icon name="check" size={14} />}
                </button>
              ))}
            </div>
            <label className="btn-secondary skill-upload">
              <Icon name="plus" size={14} /> {uploading ? '上传中……' : '上传新文献'}
              <input
                type="file"
                style={{ display: 'none' }}
                disabled={uploading}
                onChange={e => { const f = e.target.files?.[0]; if (f) void onUpload(f); e.target.value = ''; }}
              />
            </label>
            {/* 类型能不能解析由后端判定，前端不预告支持范围 */}
            <div className="chat-notice">支持选择任意文件，服务端处理能力以实际上传结果为准。</div>
            {uploadNotice && <div className="chat-notice">{uploadNotice}</div>}
            <div className="skill-field-label">或粘贴全文{fileId ? '（已选择文件时以文件为准）' : ''}</div>
            <textarea
              className="skill-textarea"
              rows={6}
              placeholder={cfg.topicPh}
              value={paste}
              onChange={e => setPaste(e.target.value)}
            />
          </>
        ) : (
          <>
            <div className="skill-field-label">{cfg.topicLabel}</div>
            <input
              className="skill-input"
              placeholder={cfg.topicPh}
              value={topic}
              onChange={e => setTopic(e.target.value)}
            />
            <div className="skill-field-label">补充要求（可选）</div>
            <textarea
              className="skill-textarea"
              rows={3}
              placeholder={cfg.extraPh}
              value={extra}
              onChange={e => setExtra(e.target.value)}
            />
          </>
        )}
        <div className="skill-toolbar">
          <ReasoningDropdown level={level} onChange={setLevel} />
          <span className="skill-toolbar-hint">模型：{modelOverride === 'auto' ? '自动调度' : modelOverride === 'fast' ? 'qwen3:4b' : 'deepseek-r1:7b'}</span>
          <button className="send-btn skill-run" type="button" disabled={running} onClick={() => void submit()}>
            <Icon name="send" size={14} /> {running ? '任务运行中……' : '开始生成'}
          </button>
        </div>
      </div>

      {error && <div className="chat-error">{error}</div>}

      {job && (
        <div className="skill-card">
          <div className="skill-out-head">
            <span className={`job-badge ${job.status}`}>
              {job.status === 'running' ? '运行中' : job.status === 'done' ? '已完成' : job.status === 'error' ? '失败' : '已取消'}
            </span>
            {job.model && <span className="msg-meta">{job.model}</span>}
            <span className="toolbar-spacer" />
            {running && (
              <button className="btn-secondary" type="button" onClick={() => void cancel(job.id)}>取消任务</button>
            )}
            {job.status === 'error' && (
              <button className="btn-secondary" type="button" onClick={() => void submit()}>重试</button>
            )}
          </div>
          {running && <div className="chat-notice">任务在后台运行，切换板块不会中断；可在右上角任务中心查看。</div>}
          {(running || job.steps.length > 0) && (
            <TaskProgressPanel
              job={job}
              onCancel={running ? () => void cancel(job.id) : undefined}
              artifactNames={job.artifacts.map(a => ({ name: a.name, url: a.url }))}
            />
          )}
          {job.error && <div className="chat-error">{job.error}</div>}
          {job.reasoning && (
            <details className="reasoning-box">
              <summary><Icon name="agent" size={14} /> 推理过程</summary>
              <div className="reasoning-content">{job.reasoning}</div>
            </details>
          )}
          <div className="skill-output">
            {job.content || (running ? '正在等待模型响应……' : job.status === 'cancelled' ? '任务已取消。' : '')}
            {running && <span className="streaming-cursor" />}
          </div>
          {job.artifacts.filter(a => /\.(png|jpe?g|webp)$/i.test(a.url)).map(a => (
            <figure key={`img-${a.url}`} className="blog-md-fig">
              <img src={artifactUrl(a.url)} alt={a.name} loading="lazy" />
              <figcaption>
                <span>{a.name}</span>
                <a href={artifactUrl(a.url)} download={a.name}>保存到本地</a>
              </figcaption>
            </figure>
          ))}
          {job.artifacts.map(a => (
            <a key={a.url} className="btn-secondary" href={artifactUrl(a.url)} download={a.name}>
              <Icon name="doc" size={14} /> 下载 {a.name}
            </a>
          ))}
        </div>
      )}

      {cfg.mode === 'doc' && (
        <div className="skill-card">
          <div className="skill-out-head">
            <span className="skill-field-label">组会汇报 PPT</span>
            <span className="toolbar-spacer" />
            <button className="send-btn skill-run" type="button" disabled={pptRunning} onClick={() => void makePpt()}>
              <Icon name="doc" size={14} /> {pptRunning ? 'PPT 生成中……' : '一键生成组会PPT'}
            </button>
          </div>
          <div className="chat-notice">
            服务端先按小节从这篇文献检索原文证据，再编排 10~15 页（封面、自动目录、分节页、备注讲稿），
            产出可在 PowerPoint / WPS 里逐框编辑的 .pptx。节选没覆盖的小节会写「原文未提及」，不会替论文编结论。
          </div>
          {pptError && <div className="chat-error">{pptError}</div>}
          {pptJob && (
            <>
              <div className="skill-out-head">
                <span className={`job-badge ${pptJob.status}`}>
                  {pptJob.status === 'running' ? '运行中' : pptJob.status === 'done' ? '已完成' : pptJob.status === 'error' ? '失败' : '已取消'}
                </span>
                {pptJob.model && <span className="msg-meta">{pptJob.model}</span>}
                <span className="toolbar-spacer" />
                {pptRunning && (
                  <button className="btn-secondary" type="button" onClick={() => void cancel(pptJob.id)}>取消任务</button>
                )}
                {pptJob.status === 'error' && (
                  <button className="btn-secondary" type="button" onClick={() => void makePpt()}>重试</button>
                )}
              </div>
              {(pptRunning || pptJob.steps.length > 0) && (
                <TaskProgressPanel
                  job={pptJob}
                  onCancel={pptRunning ? () => void cancel(pptJob.id) : undefined}
                  artifactNames={pptJob.artifacts.map(a => ({ name: a.title || a.name, url: a.url }))}
                />
              )}
              {pptJob.error && <div className="chat-error">{pptJob.error}</div>}
              {pptJob.content && <div className="skill-output">{pptJob.content}</div>}
              {pptJob.artifacts.map(a => (
                <a key={`dl-${a.url}`} className="btn-secondary" href={artifactUrl(a.url)} download={a.title || a.name}>
                  <Icon name="doc" size={14} /> 下载 {a.title || a.name}
                </a>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  );
}