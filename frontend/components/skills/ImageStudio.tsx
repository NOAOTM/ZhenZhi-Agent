'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { ApiError, GeneratedImage, deleteImage, imageUrl, jobBreakMs, listImages } from '@/lib/api';
import { useJobs } from '../Jobs';
import TaskProgressPanel from '../TaskProgressPanel';
import { useApp } from '../Shell';
import { Icon } from '../Icons';

/** 提示词要求的等待文案，逐字保留（纯 CPU 出图确实要 1~2 分钟） */
const LOADING_TEXT = 'AI 正在努力作画中，纯 CPU 运行约需 1~2 分钟，请耐心等待...';
/** 与后端 image_gen.QUEUE_MESSAGE 逐字一致：超时不是任务失败，只是排在别人的 CPU 队列后面 */
const TIMEOUT_TEXT = 'CPU 算力正在排队，请稍后在历史记录中查看';

const PRESETS = [
  '学术期刊封面风格，深蓝渐变背景，抽象分子结构与光线，简洁留白，无文字',
  '实验室场景等距插画，玻璃器皿与数据屏幕，柔和冷色光照，扁平风格',
  '中国水墨风格的山水科研意象，宣纸纹理，淡雅墨色，大面积留白',
];

const isPic = (u: string) => /\.(png|jpe?g|webp)$/i.test(u || '');

function fmtTime(ts: number): string {
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function ImageStudio() {
  const { health } = useApp();
  const { jobs, start, cancel } = useJobs();
  const [prompt, setPrompt] = useState('');
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);
  const [images, setImages] = useState<GeneratedImage[]>([]);

  const imageCfg = health?.config?.image;
  const configured = imageCfg?.configured !== false;   // 拿不到 health 时不抢先禁用，让后端的降级话术说话

  // 任务态挂在 JobsProvider 上：切板块、刷新页面都不会丢掉进度与结果
  const mine = Object.values(jobs)
    .filter(j => j.kind === 'image')
    .sort((a, b) => b.startedAt - a.startedAt);
  const job = mine[0] || null;
  const busy = job?.status === 'running';
  const art = job ? job.artifacts.filter(a => isPic(a.url)).slice(-1)[0] || null : null;
  const timeout = job?.status === 'timeout';

  const loadHistory = useCallback(() => {
    listImages(24).then(setImages).catch(() => setImages([]));
  }, []);

  useEffect(() => { loadHistory(); }, [loadHistory]);
  useEffect(() => { if (job?.status === 'done') loadHistory(); }, [job?.status, loadHistory]);

  // 生成期间本地计时，让用户知道还在跑而不是页面卡死
  useEffect(() => {
    if (!busy) { setElapsed(0); return; }
    const t = setInterval(() => setElapsed(s => s + 1), 1000);
    return () => clearInterval(t);
  }, [busy]);

  const run = async () => {
    const text = prompt.trim();
    if (!text || busy) return;
    setError(null);
    try {
      // 层 3：提交立刻拿 task_id，出图在后台跑，前端不再 await 一条 3 分钟的长连接
      await start('image', { prompt: text });
    } catch (e) {
      setError(e instanceof ApiError ? `${e.message}（${e.hint}）` : '无法提交生图任务，请确认后端已启动。');
    }
  };

  const remove = async (id: string) => {
    try {
      await deleteImage(id);
      setImages(prev => prev.filter(x => x.id !== id));
    } catch {
      setError('删除失败，图片可能已被清理。');
    }
  };

  const breakSec = job ? Math.round(jobBreakMs('image', job.id) / 1000) : 0;

  return (
    <div className="ims-root">
      <div className="ims-head">
        <div>
          <div className="ims-title">AI 文生图</div>
          <div className="ims-sub">
            本地 sd.cpp · CPU 推理，单张约 1~2 分钟，同一时间只跑一个任务
          </div>
        </div>
        <span className={`ims-state ${configured ? '' : 'is-off'}`}>
          <Icon name="figure" size={13} />
          {imageCfg
            ? `${configured ? '服务已接入' : '未接入生图服务'} · ${imageCfg.size} · ${imageCfg.steps} steps`
            : '后端状态未知'}
        </span>
      </div>

      {!configured && (
        <div className="ims-notice">
          后端未配置 <code>IMAGE_BACKEND_URL</code>，暂时无法出图。可在 <code>.env</code> 中填入 sd.cpp
          服务地址（例如 <code>http://sd-cpp:1234</code>）后重启后端。
        </div>
      )}

      <div className="ims-compose">
        <textarea
          className="ims-input"
          value={prompt}
          rows={4}
          maxLength={800}
          placeholder="描述你想生成的画面，中英文均可。可写主体、风格、光线、构图，例如：Nature 期刊封面风格，深蓝渐变，抽象晶格结构，柔和体积光"
          onChange={e => setPrompt(e.target.value)}
          disabled={busy}
        />
        <div className="ims-presets">
          {PRESETS.map((p, i) => (
            <button key={i} className="ims-preset" type="button" disabled={busy}
                    onClick={() => setPrompt(p)} title={p}>
              示例 {i + 1}
            </button>
          ))}
          <span className="ims-count">{prompt.length}/800</span>
        </div>
        <div className="ims-actions">
          <button className="ims-btn is-primary" type="button" disabled={busy || !prompt.trim()} onClick={() => void run()}>
            {busy ? '正在生成…' : '生成图片'}
          </button>
        </div>
      </div>

      {busy && (
        <div className="ims-loading">
          <span className="ims-spin" />
          <div>
            <div className="ims-loading-text">{LOADING_TEXT}</div>
            <div className="ims-loading-sub">
              已等待 {elapsed}s{breakSec ? ` · 超过 ${breakSec}s 会自动结束等待` : ''}
            </div>
          </div>
        </div>
      )}

      {job && job.steps.length > 0 && (
        <TaskProgressPanel
          job={job}
          onCancel={busy ? () => void cancel(job.id) : undefined}
          onRetry={timeout || job.status === 'error' ? () => void run() : undefined}
          artifactNames={job.artifacts.map(a => ({ name: a.name, url: a.url }))}
        />
      )}

      {error && <div className="ims-error">{error}</div>}
      {timeout && <div className="ims-error">{job?.error || TIMEOUT_TEXT}</div>}

      {art && !busy && (
        <div className="ims-result">
          {/* 后端返回的是 /api/images/xxx.png，同源代理下直接可用 */}
          {art.url === brokenUrl ? (
            <div className="ims-error">图片加载失败：服务端该 PNG 可能已被清理，请重新生成。</div>
          ) : (
            <img className="ims-image" src={imageUrl(art.url)} alt="生成的图片"
                 onError={() => setBrokenUrl(art.url)} />
          )}
          <div className="ims-result-foot">
            <span>{timeout ? TIMEOUT_TEXT : '生成成功 · 本地 sd.cpp 出图，原图保存在服务端 data/images'}</span>
            <a className="ims-btn is-primary" href={imageUrl(art.url)} download={art.name}>保存到本地</a>
          </div>
        </div>
      )}

      <div className="ims-hist">
        <div className="ims-hist-head">
          <span>历史记录</span>
          <button className="ims-link" type="button" onClick={loadHistory}>
            <Icon name="refresh" size={13} /> 刷新
          </button>
        </div>
        {!images.length ? (
          <div className="ims-empty">还没有生成记录。历史记录保留在服务端 data/images 目录，删除后不可恢复。</div>
        ) : (
          <div className="ims-grid">
            {images.map(im => (
              <div key={im.id} className="ims-cell">
                <a href={imageUrl(im.url)} target="_blank" rel="noopener noreferrer" title={im.prompt}>
                  <img src={imageUrl(im.url)} alt={im.prompt} loading="lazy" />
                </a>
                <div className="ims-cell-meta">
                  <span className="ims-cell-time">{fmtTime(im.created_at)}</span>
                  <span className="ims-cell-size">{im.size_text || `${(im.size / 1024).toFixed(0)} KB`}</span>
                  <button className="ims-cell-del" type="button" title="删除这张图"
                          onClick={() => void remove(im.id)}>
                    <Icon name="trash" size={13} />
                  </button>
                </div>
                <div className="ims-cell-prompt" title={im.prompt}>{im.prompt}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
