'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  FileMeta, artifactUrl, fetchHealth, isTableFile, jobStatusLabel, listFiles, tableInfo, uploadFile,
} from '@/lib/api';
import { useJobs } from '../Jobs';
import TaskProgressPanel from '../TaskProgressPanel';
import { Icon } from '../Icons';

// 与后端 jobs._surface_rows 的同一条口径：这条链路只走 scipy+matplotlib，绝不碰 sd-cpp。
const LOADING_TEXT = '正在插值平滑并渲染 3D 曲面…';
const MAX_GRID = 200;
const MIN_GRID = 8;

const METHODS = [
  { id: 'cubic', label: 'cubic · 三次样条（最平滑，点少时可能降级）' },
  { id: 'linear', label: 'linear · 三角线性（凸包内精确，边界外才填充）' },
  { id: 'nearest', label: 'nearest · 最近邻（保底，绝不出现空洞）' },
];

// 线框那张是自查工具：插值留没留台阶，看网格就看得出来。
// gallery（默认）= 同一份插值结果一次出三张独立 PNG，可各自下载；triptych = 三格合成一张对照图。
const VIEW_MODES = [
  { id: 'single', label: '单视图 · 平滑曲面' },
  { id: 'triptych', label: '三视图 · 合成一张' },
  { id: 'gallery', label: '组图 · 三张独立图' },
] as const;

type ViewMode = typeof VIEW_MODES[number]['id'];

const EXPORT_FMT = [
  { id: 'svg', label: 'SVG' },
  { id: 'pdf', label: 'PDF' },
] as const;

const CMAPS = ['viridis', 'plasma', 'inferno', 'magma', 'cividis', 'turbo', 'RdYlBu', 'seismic', 'coolwarm'];

const SAMPLE = [
  'x,y,z',
  '0.0,0.0,-0.098', '0.0,0.6,-0.12', '0.0,1.2,-0.22', '0.0,1.8,-0.491', '0.0,2.4,-0.706', '0.0,3.0,-0.755',
  '0.6,0.0,1.295', '0.6,0.6,1.017', '0.6,1.2,0.211', '0.6,1.8,-0.544', '0.6,2.4,-1.053', '0.6,3.0,-1.478',
  '1.2,0.0,2.28', '1.2,0.6,1.793', '1.2,1.2,0.78', '1.2,1.8,-0.373', '1.2,2.4,-1.151', '1.2,3.0,-1.954',
  '1.8,0.0,2.41', '1.8,0.6,1.926', '1.8,1.2,1.063', '1.8,1.8,-0.117', '1.8,2.4,-1.2', '1.8,3.0,-1.77',
  '2.4,0.0,2.198', '2.4,0.6,1.869', '2.4,1.2,1.188', '2.4,1.8,0.251', '2.4,2.4,-0.68', '2.4,3.0,-0.938',
  '3.0,0.0,1.34', '3.0,0.6,1.246', '3.0,1.2,0.874', '3.0,1.8,0.692', '3.0,2.4,0.35', '3.0,3.0,0.216',
].join('\n');

/** 只做列名识别，真正的解析与清洗在后端（同一套规则，避免前后端两张表）。 */
function sniffCols(text: string): string[] {
  const line = (text || '').replace(/\r\n?/g, '\n').split('\n').find(l => l.trim());
  if (!line) return [];
  let delim = ',';
  for (const c of ['\t', ';', '|']) {
    if (line.split(c).length - 1 > line.split(delim).length - 1) delim = c;
  }
  const cells = line.split(delim).map(s => s.trim().replace(/^"|"$/g, ''));
  const allNum = cells.length >= 3 && cells.every(c => c !== '' && Number.isFinite(Number(c)));
  if (allNum) return cells.map((_, i) => `列${i + 1}`);
  return cells.filter(Boolean);
}

export default function Surface3D() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const [source, setSource] = useState<'paste' | 'file'>('paste');
  const [text, setText] = useState('');
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [fileId, setFileId] = useState<string | null>(null);
  const [cols, setCols] = useState<string[]>([]);
  const [xCol, setXCol] = useState('');
  const [yCol, setYCol] = useState('');
  const [zCol, setZCol] = useState('');
  const [method, setMethod] = useState('cubic');
  const [grid, setGrid] = useState('120');
  const [cmap, setCmap] = useState('viridis');
  const [title, setTitle] = useState('');
  const [elev, setElev] = useState('28');
  const [azim, setAzim] = useState('-60');
  const [views, setViews] = useState<ViewMode>('gallery');
  const [fmts, setFmts] = useState<Array<'svg' | 'pdf'>>([]);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [engineError, setEngineError] = useState<string | null>(null);

  useEffect(() => {
    fetchHealth().then(h => {
      const s = h?.config?.surface3d;
      if (s && !s.available) setEngineError(s.error || '渲染依赖不可用');
    }).catch(() => {});
  }, []);

  const loadFiles = useCallback(() => {
    listFiles().then(fs => setFiles(fs.filter(f => isTableFile(f.ext)))).catch(() => {});
  }, []);
  useEffect(loadFiles, [loadFiles]);

  // 列名只影响下拉框与轴标签，识别失败也能渲染：留空由后端自动挑三列数值
  const applyColNames = useCallback((c: string[]) => {
    setCols(c);
    setXCol(p => p || c[0] || '');
    setYCol(p => p || c[1] || '');
    setZCol(p => p || c[2] || '');
  }, []);

  const applyCols = useCallback((t: string) => applyColNames(sniffCols(t)), [applyColNames]);

  const loadFileCols = useCallback(async (fid: string) => {
    try {
      // 列名走后端解析：XLSX 是 zip+xml，浏览器 readAsText 只会拿到乱码表头
      const info = await tableInfo(fid);
      applyColNames(info.columns);
    } catch (e: any) {
      // 后端 detail 已是中文原因，照抄展示；选列失败不阻断渲染（后端会自己挑数值列）
      setError(e?.message || '无法读取该文件的表头，可留空由后端自动选列');
    }
  }, [applyColNames]);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === 'surface3d');
    const running = mine.filter(j => j.status === 'running');
    const j = running.length ? running[running.length - 1] : mine[mine.length - 1];
    if (j) setJobId(j.id);
    else void restoreLatest('surface3d');
  }, [jobs, jobId, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';
  // 组图模式下后端会 emit 三张 png，画廊按数组渲染；单视图/三联图本来就只有一张，同一段代码够用
  const pngs = (job?.artifacts || []).filter(a => a.kind === 'png');
  // 每张图的标题优先用后端 emit 的中文名（平滑曲面/等高线投影/线框），拿不到才退回请求里的视图口径
  const pngTitle = views === 'triptych' ? '三视图合成' : '平滑曲面';
  const vectors = (job?.artifacts || []).filter(a => a.kind === 'svg' || a.kind === 'pdf');
  // 后端在渲染同一次任务里另存了一段本机可运行的绘图脚本；生成失败时它只是缺席，不影响图片
  const code = (job?.artifacts || []).find(a => a.kind === 'code');

  const submit = useCallback(async () => {
    setError(null);
    if (source === 'paste' && !text.trim()) { setError('请先粘贴 (x,y,z) 表格，或点「填入示例数据」。'); return; }
    if (source === 'file' && !fileId) { setError('请先选择或上传一个数据文件（CSV / XLSX / TSV / JSON）。'); return; }
    if (zCol && zCol === xCol) { setError('Z 轴不能和 X 轴选同一列。'); return; }
    const g = Math.min(MAX_GRID, Math.max(MIN_GRID, Math.round(Number(grid) || MIN_GRID)));
    const payload: Record<string, unknown> = {
      method, grid_resolution: g, cmap, title, views, exports: fmts,
      xlabel: xCol || 'X', ylabel: yCol || 'Y', zlabel: zCol || 'Z',
      view_elev: Number.isFinite(Number(elev)) ? Number(elev) : 28,
      view_azim: Number.isFinite(Number(azim)) ? Number(azim) : -60,
    };
    if (source === 'file') {
      payload.file_id = fileId;
    } else {
      payload.text = text;
    }
    if (cols.length) {
      payload.x_col = xCol;
      payload.y_col = yCol;
      payload.z_col = zCol;
    }
    try {
      const id = await start('surface3d', payload);
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认后端已启动。');
    }
  }, [source, text, fileId, cols, xCol, yCol, zCol, method, grid, cmap, title, elev, azim,
      views, fmts, start]);

  const onUpload = async (file: File) => {
    setUploading(true);
    setError(null);
    setNotice(null);
    try {
      const meta = await uploadFile(file);
      setFiles(prev => [meta, ...prev]);
      setFileId(meta.id);
      // 后端对不能解析的类型会给「已上传，暂不支持预览」这类实话，原样贴出来
      if (meta.notice) setNotice(meta.notice);
      void loadFileCols(meta.id);
    } catch (e: any) {
      setError(e?.message || '上传失败');
    } finally {
      setUploading(false);
    }
  };

  const pickSource = (s: 'paste' | 'file') => {
    setSource(s);
    setError(null);
    if (s === 'file' && fileId) void loadFileCols(fileId);
    else if (s === 'paste') applyCols(text);
  };

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="grid" size={20} /></span>
        <div>
          <h1 className="skill-head-title">3D 平滑曲面</h1>
          <p className="skill-head-desc">
            给一组真实 (x,y,z) 采样点，后端用 scipy 插值平滑 + matplotlib 渲染科研级 3D 曲面。
            这条链路与「AI 文生图」完全分开：扩散模型画不准坐标刻度，数据图必须由数值渲染。
          </p>
        </div>
      </div>

      {engineError && (
        <div className="ims-notice">
          服务端 3D 渲染依赖不可用：<code>{engineError}</code>
          。需在 backend 镜像里安装 scipy / numpy / matplotlib（<code>pip install -r backend/requirements.txt</code>）后重启后端。
        </div>
      )}

      <div className="skill-card">
        <div className="skill-field-label">数据来源</div>
        <div className="ims-presets">
          <button className="ims-preset" type="button" disabled={running} onClick={() => pickSource('paste')}>
            {source === 'paste' ? '✓ ' : ''}粘贴表格
          </button>
          <button className="ims-preset" type="button" disabled={running} onClick={() => pickSource('file')}>
            {source === 'file' ? '✓ ' : ''}表格文件
          </button>
          <button className="ims-preset" type="button" disabled={running}
                  onClick={() => { setSource('paste'); setText(SAMPLE); setCols([]); setXCol(''); setYCol(''); setZCol(''); applyCols(SAMPLE); setError(null); }}>
            填入示例数据
          </button>
        </div>

        {source === 'paste' ? (
          <>
            <textarea
              className="ims-input"
              rows={8}
              value={text}
              placeholder={'首行为表头（x,y,z），之后每行一个采样点。逗号、制表符、分号、竖线分隔都能识别；没有表头直接粘贴数值也行。'}
              onChange={e => { setText(e.target.value); setCols([]); setXCol(''); setYCol(''); setZCol(''); }}
              onBlur={() => text.trim() && applyCols(text)}
              disabled={running}
            />
            <span className="ims-count">{text.split(/\r?\n/).filter(l => l.trim()).length} 行</span>
          </>
        ) : (
          <>
            <div className="skill-files">
              {files.length === 0 && <div className="skill-empty">暂无可解析为表格的文件，请上传。</div>}
              {files.map(f => (
                <button key={f.id} type="button"
                        className={`skill-file-row ${fileId === f.id ? 'selected' : ''}`}
                        disabled={running}
                        onClick={() => { setFileId(fileId === f.id ? null : f.id); setError(null); if (fileId !== f.id) void loadFileCols(f.id); }}>
                  <Icon name="doc" size={15} />
                  <span className="picker-name">{f.name}</span>
                  <span className="picker-meta">{(f.size / 1024).toFixed(1)} KB</span>
                  {fileId === f.id && <Icon name="check" size={14} />}
                </button>
              ))}
            </div>
            <label className="btn-secondary skill-upload">
              <Icon name="plus" size={14} /> {uploading ? '上传中……' : '上传数据文件'}
              {/* 不设 accept：任何文件都能选，能否解析成 (x,y,z) 由后端如实反馈 */}
              <input type="file" style={{ display: 'none' }} disabled={uploading}
                     onChange={e => { const f = e.target.files?.[0]; if (f) void onUpload(f); e.target.value = ''; }} />
            </label>
            <div className="ims-notice">支持选择任意文件，服务端处理能力以实际上传结果为准。</div>
            {notice && <div className="ims-notice">{notice}</div>}
          </>
        )}

        <div className="chart-controls">
          <label className="skill-field">
            <span className="skill-field-label">X 轴列</span>
            <select className="skill-input" value={xCol} onChange={e => setXCol(e.target.value)} disabled={running}>
              <option value="">自动</option>
              {cols.map(c => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">Y 轴列</span>
            <select className="skill-input" value={yCol} onChange={e => setYCol(e.target.value)} disabled={running}>
              <option value="">自动</option>
              {cols.map(c => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">Z 轴列（须为数值）</span>
            <select className="skill-input" value={zCol} onChange={e => setZCol(e.target.value)} disabled={running}>
              <option value="">自动</option>
              {cols.map(c => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">插值方法</span>
            <select className="skill-input" value={method} onChange={e => setMethod(e.target.value)} disabled={running}>
              {METHODS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">网格边长（{MIN_GRID}~{MAX_GRID}）</span>
            <input className="skill-input" type="number" min={MIN_GRID} max={MAX_GRID} value={grid}
                   onChange={e => setGrid(e.target.value)} disabled={running} />
          </label>
          <label className="skill-field">
            <span className="skill-field-label">色标 cmap</span>
            <select className="skill-input" value={cmap} onChange={e => setCmap(e.target.value)} disabled={running}>
              {CMAPS.map(c => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">视角 俯仰 / 方位</span>
            <div style={{ display: 'flex', gap: 'var(--space-2)' }}>
              <input className="skill-input" type="number" min={-90} max={90} value={elev}
                     onChange={e => setElev(e.target.value)} disabled={running} />
              <input className="skill-input" type="number" min={-360} max={360} value={azim}
                     onChange={e => setAzim(e.target.value)} disabled={running} />
            </div>
          </label>
          <label className="skill-field">
            <span className="skill-field-label">图标题（可选）</span>
            <input className="skill-input" value={title} maxLength={80} placeholder="例如：温度-浓度响应面"
                   onChange={e => setTitle(e.target.value)} disabled={running} />
          </label>
        </div>

        <div className="skill-field-label">视图与矢量导出</div>
        <div className="ims-presets">
          {VIEW_MODES.map(v => (
            <button key={v.id} className="ims-preset" type="button" disabled={running}
                    onClick={() => setViews(v.id)}>
              {views === v.id ? '✓ ' : ''}{v.label}
            </button>
          ))}
          {EXPORT_FMT.map(f => (
            <button key={f.id} className="ims-preset" type="button" disabled={running}
                    onClick={() => setFmts(prev => prev.includes(f.id)
                      ? prev.filter(x => x !== f.id)
                      : [...prev, f.id])}>
              {fmts.includes(f.id) ? '✓ ' : ''}导出 {f.label}
            </button>
          ))}
        </div>
        {views === 'triptych' && (
          <div className="ims-notice">
            三视图仍是同一次渲染、同一份数值，只是并排出三格：① 平滑着色曲面 ② 等高线投影 ③ 插值网格线框，
            两个引擎的格子含义一致。CPU 软渲染下耗时约为单视图的 2~3 倍。
          </div>
        )}
        {views === 'gallery' && (
          <div className="ims-notice">
            一次任务、一次插值，输出「平滑曲面 / 等高线投影 / 线框」<b>三张独立 PNG</b>（不是拼在一张图里），
            每张各有一个下载按钮，也都会进「AI 文生图」板块的历史记录。三张图数值完全同源，差别只在画法。
            CPU 软渲染下耗时约为单视图的 2~3 倍。
          </div>
        )}
        {fmts.length > 0 && (
          <div className="ims-notice">
            矢量件与 PNG 同名同目录，产出后在结果区各给一个下载按钮；单张导出失败只在说明里如实标注，
            不会把已经画好的 PNG 判成失败。
          </div>
        )}
        {fmts.length > 0 && (
          <div className="ims-notice">
            矢量程度取决于服务端引擎：matplotlib 的 SVG/PDF 是真实矢量路径；pyvista 的
            <code>save_graphic</code> 只把坐标轴和色条画成矢量，曲面本体会被栅格化后包进文件（实测）。
            要投稿用的可编辑矢量图，请把 <code>SURFACE3D_ENGINE</code> 设为 matplotlib。
          </div>
        )}

        <div className="skill-toolbar">
          <span className="skill-toolbar-hint">
            至少 4 个不共线的采样点；坐标先归一化再剖分，cubic 补不满的格子才逐格交给
            RBF（仅凸包内）、linear、nearest，各档实际格数与每档失败原因都在产物说明里如实回写
            （不会整张图偷偷换方法，也不会给共线点加扰动来伪造二维结构）。
          </span>
          <button className="send-btn skill-run" type="button" disabled={running} onClick={() => void submit()}>
            <Icon name="send" size={14} /> {running ? '渲染中……' : '生成 3D 曲面'}
          </button>
        </div>
      </div>

      {error && <div className="chat-error">{error}</div>}

      {job && (
        <div className="skill-card">
          <div className="skill-out-head">
            <span className={`job-badge ${job.status}`}>{jobStatusLabel(job.status)}</span>
            <span className="toolbar-spacer" />
            {running && (
              <button className="btn-secondary" type="button" onClick={() => void cancel(job.id)}>取消任务</button>
            )}
            {(job.status === 'error' || job.status === 'timeout') && (
              <button className="btn-secondary" type="button" onClick={() => void submit()}>重试</button>
            )}
          </div>
          {job.steps.length > 0 && (
            <TaskProgressPanel
              job={job}
              onCancel={running ? () => void cancel(job.id) : undefined}
              onRetry={job.status === 'error' || job.status === 'timeout' ? () => void submit() : undefined}
              artifactNames={job.artifacts.map(a => ({ name: a.name, url: a.url }))}
            />
          )}
          {job.error && <div className="chat-error">{job.error}</div>}
          {running && !pngs.length && <div className="chat-notice">{LOADING_TEXT}</div>}
          {pngs.length > 0 && !running && (
            <>
              <div className="s3d-gallery">
                {pngs.map(a => (
                  <figure key={a.url} className="s3d-cell">
                    <figcaption className="s3d-cell-title">
                      {a.title || pngTitle}
                    </figcaption>
                    <img
                      className="chart-img"
                      src={artifactUrl(a.url)}
                      alt={a.title || '3D 平滑曲面'}
                      onError={() => setError('图片加载失败：服务端的 PNG 可能已被清理，请重新生成。')}
                    />
                    <a className="btn-secondary" href={artifactUrl(a.url)} download={a.name}>
                      <Icon name="doc" size={14} /> 下载此图
                    </a>
                  </figure>
                ))}
              </div>
              <div className="ims-result-foot">
                <span>
                  {pngs.length > 1
                    ? `${pngs.length} 张图来自同一次插值 · 真实数值渲染，原图保存在服务端 /data/images（300 DPI）`
                    : '已用真实数值渲染 · 原图保存在服务端 /data/images（300 DPI）'}
                </span>
                {vectors.map(a => (
                  <a key={a.url} className="btn-secondary" href={artifactUrl(a.url)} download={a.name}>
                    <Icon name="doc" size={14} /> 下载 {a.kind.toUpperCase()}
                  </a>
                ))}
                {code && (
                  <a className="btn-secondary" href={artifactUrl(code.url)} download={code.name}>
                    <Icon name="doc" size={14} /> 📥 下载本地绘图脚本 (.py)
                  </a>
                )}
              </div>
              {code && (
                <p className="chat-notice">
                  下载后请将原数据文件放在同一目录下，安装依赖后可直接运行。支持本地 Origin 驱动。
                </p>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
