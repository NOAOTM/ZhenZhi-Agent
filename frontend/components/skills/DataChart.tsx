'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { FileMeta, artifactUrl, fileDownloadUrl, listFiles, uploadFile } from '@/lib/api';
import { useJobs } from '../Jobs';
import { Icon } from '../Icons';
import Rotatable3D, { Point3D } from './Rotatable3D';
import EChartsPreview from './EChartsPreview';

const CHART_TYPES = [
  { id: 'line', label: '折线图' },
  { id: 'bar', label: '柱状图' },
  { id: 'scatter', label: '散点图' },
  { id: 'pie', label: '饼图' },
  { id: 'scatter3d', label: '3D 散点（可旋转）' },
  { id: 'bar3d', label: '3D 柱状图' },
  { id: 'line3d', label: '3D 线图/轨迹' },
  { id: 'contour3d', label: '3D 等高线图' },
  { id: 'surface3d', label: '3D 曲面地形图' },
];

function parseHeader(line: string): string[] {
  const out: string[] = [];
  let cur = '';
  let q = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (q) {
      if (ch === '"') {
        if (line[i + 1] === '"') { cur += '"'; i++; } else q = false;
      } else cur += ch;
    } else if (ch === '"') q = true;
    else if (ch === ',') { out.push(cur.trim()); cur = ''; }
    else cur += ch;
  }
  out.push(cur.trim());
  return out;
}

function parseCsv(text: string): Record<string, string>[] {
  const lines = text.split(/\r?\n/).filter(l => l.trim());
  if (lines.length < 2) return [];
  const header = parseHeader(lines[0]);
  return lines.slice(1, 2001).map(line => {
    const cells = parseHeader(line);
    const row: Record<string, string> = {};
    header.forEach((h, i) => { row[h] = cells[i] ?? ''; });
    return row;
  });
}

export default function DataChart() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [fileId, setFileId] = useState<string | null>(null);
  const [cols, setCols] = useState<string[]>([]);
  const [rows, setRows] = useState<Record<string, string>[]>([]);
  const [zCol, setZCol] = useState('');
  const [xCol, setXCol] = useState('');
  const [yCol, setYCol] = useState('');
  const [chartType, setChartType] = useState('line');
  const [title, setTitle] = useState('');
  const [formula, setFormula] = useState('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);

  const loadFiles = useCallback(() => {
    listFiles().then(fs => setFiles(fs.filter(f => ['csv','xlsx'].includes(f.ext)))).catch(() => {});
  }, []);
  useEffect(loadFiles, [loadFiles]);

  const loadCols = useCallback(async (fid: string) => {
    try {
      const r = await fetch(`/api/files/${fid}/table`, { cache: 'no-store' });
      if (!r.ok) throw new Error(`读取文件失败 (${r.status})`);
      const data = await r.json();
      const header = (data.columns || []).filter(Boolean);
      setRows(data.rows || []);
      if (!header.length) throw new Error('表头为空，无法识别列');
      setCols(header);
      setXCol(header[0]);
      setYCol(header[1] || header[0]);
      setZCol(header[2] || header[1] || header[0]);
    } catch (e: any) {
      setError(e?.message || '无法解析数据列');
      setCols([]);
    }
  }, []);

  useEffect(() => {
    if (jobId) return;
    const mine = Object.values(jobs).filter(j => j.kind === 'chart');
    const running = mine.filter(j => j.status === 'running');
    const j = running.length ? running[running.length - 1] : mine[mine.length - 1];
    if (j) {
      setJobId(j.id);
      const fid = j.payload.file_id as string | undefined;
      if (fid) { setFileId(fid); void loadCols(fid); }
    } else {
      void restoreLatest('chart');
    }
  }, [jobs, jobId, loadCols, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';

  const pick = (fid: string | null) => {
    setFileId(fid);
    setError(null);
    if (fid) void loadCols(fid);
    else setCols([]);
  };

  const onUpload = async (file: File) => {
    setUploading(true);
    setError(null);
    setUploadNotice(null);
    try {
      const meta = await uploadFile(file);
      setFiles(prev => [meta, ...prev]);
      pick(meta.id);
      if (meta.notice) setUploadNotice(meta.notice);
    } catch (e: any) {
      setError(e?.message || '上传失败');
    } finally {
      setUploading(false);
    }
  };

  const submit = useCallback(async () => {
    setError(null);
    if (!fileId && !formula.trim()) { setError('请先上传 CSV/XLSX/XLSX，或输入公式。'); return; }
    if (fileId && !cols.length && !formula.trim()) { setError('尚未识别到数据列，请重新选择文件。'); return; }
    try {
      const id = await start('chart', {
        file_id: fileId, x_col: xCol, y_col: yCol, z_col: zCol, chart_type: chartType, title, formula,
      });
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [fileId, cols, xCol, yCol, zCol, chartType, title, formula, start]);

  const png = job?.artifacts.find(a => a.kind === 'png');
  const points3d: Point3D[] = ['scatter3d','surface3d','bar3d','line3d','contour3d'].includes(chartType)
    ? rows.map(r => ({ x: Number(r[xCol]), y: Number(r[yCol]), z: Number(r[zCol]) }))
        .filter(pt => Number.isFinite(pt.x) && Number.isFinite(pt.y) && Number.isFinite(pt.z))
    : [];

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="chart" size={20} /></span>
        <div>
          <h1 className="skill-head-title">数据图表</h1>
          <p className="skill-head-desc">上传 CSV/XLSX/XLSX 或输入公式（如 sin(x)/x），选择列与图表类型，后端 matplotlib 渲染出版级 PNG；3D 散点还可在页面里拖拽旋转查看。</p>
        </div>
      </div>

      <div className="skill-card">
        <div className="skill-field-label">CSV/XLSX 数据文件</div>
        <div className="skill-files">
          {files.length === 0 && <div className="skill-empty">暂无 CSV/XLSX 文件，请上传。</div>}
          {files.map(f => (
            <button
              key={f.id}
              type="button"
              className={`skill-file-row ${fileId === f.id ? 'selected' : ''}`}
              onClick={() => pick(fileId === f.id ? null : f.id)}
            >
              <Icon name="doc" size={15} />
              <span className="picker-name">{f.name}</span>
              <span className="picker-meta">{(f.size / 1024).toFixed(1)} KB</span>
              {fileId === f.id && <Icon name="check" size={14} />}
            </button>
          ))}
        </div>
        <label className="btn-secondary skill-upload">
          <Icon name="plus" size={14} /> {uploading ? '上传中……' : '上传 CSV/XLSX'}
          <input
            type="file"
            accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            style={{ display: 'none' }}
            disabled={uploading}
            onChange={e => { const f = e.target.files?.[0]; if (f) void onUpload(f); e.target.value = ''; }}
          />
        </label>
        {uploadNotice && <div className="chat-notice">{uploadNotice}</div>}

        <label className="skill-field"><span className="skill-field-label">公式绘图（可选，y=f(x)）</span><input className="skill-input" value={formula} placeholder="例如 sin(x) / x" onChange={e => setFormula(e.target.value)} /></label>
        {cols.length > 0 && (
          <div className="chart-controls">
            <label className="skill-field">
              <span className="skill-field-label">X 轴 / 分类列</span>
              <select className="skill-input" value={xCol} onChange={e => setXCol(e.target.value)}>
                {cols.map(c => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">Y 轴 / 数值列</span>
              <select className="skill-input" value={yCol} onChange={e => setYCol(e.target.value)}>
                {cols.map(c => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">图表类型</span>
              <select className="skill-input" value={chartType} onChange={e => setChartType(e.target.value)}>
                {CHART_TYPES.map(t => <option key={t.id} value={t.id}>{t.label}</option>)}
              </select>
            </label>
            {(['scatter3d','surface3d','bar3d','line3d','contour3d'].includes(chartType) || chartType === 'surface3d') && (
              <label className="skill-field">
                <span className="skill-field-label">Z 轴 / 数值列</span>
                <select className="skill-input" value={zCol} onChange={e => setZCol(e.target.value)}>
                  {cols.map(c => <option key={c} value={c}>{c}</option>)}
                </select>
              </label>
            )}
            <label className="skill-field">
              <span className="skill-field-label">标题（可选）</span>
              <input className="skill-input" value={title} placeholder="默认使用文件名" onChange={e => setTitle(e.target.value)} />
            </label>
          </div>
        )}

        <div className="skill-toolbar">
          <span className="skill-toolbar-hint">Y 列必须为数值；饼图以 X 列为标签。</span>
          <button className="send-btn skill-run" type="button" disabled={running || (!fileId && !formula.trim())} onClick={() => void submit()}>
            <Icon name="send" size={14} /> {running ? '渲染中……' : '生成图表'}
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
            <span className="toolbar-spacer" />
            {running && <button className="btn-secondary" type="button" onClick={() => void cancel(job.id)}>取消任务</button>}
            {job.status === 'error' && <button className="btn-secondary" type="button" onClick={() => void submit()}>重试</button>}
          </div>
          {job.error && <div className="chat-error">{job.error}</div>}
          <EChartsPreview rows={rows} xCol={xCol} yCol={yCol} chartType={chartType} />
          {points3d.length > 0 && (
            <Rotatable3D mode={chartType} points={points3d} labels={{ x: xCol, y: yCol, z: zCol }} />
          )}
          {running && !png && <div className="chat-notice">正在读取数据并渲染图表……</div>}
          {png && (
            <>
              <img className="chart-img" src={artifactUrl(png.url)} alt="生成的图表" />
              <a className="btn-secondary" href={artifactUrl(png.url)} download={png.name}>
                <Icon name="doc" size={14} /> 下载 chart.png
              </a>
            </>
          )}
        </div>
      )}
    </div>
  );
}