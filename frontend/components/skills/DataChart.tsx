'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { FileMeta, artifactUrl, isTableFile, jobStatusLabel, listFiles, tableInfo, uploadFile } from '@/lib/api';
import { useJobs } from '../Jobs';
import { Icon } from '../Icons';

const CHART_TYPES = [
  { id: 'line', label: '折线图' },
  { id: 'bar', label: '柱状图' },
  { id: 'scatter', label: '散点图' },
  { id: 'pie', label: '饼图' },
];

/** 与后端 storage.TABLE_EXT 对齐的口径说明，避免用户以为传什么都能画 */
const TABLE_HINT = '支持 CSV / TSV / XLSX / XLSM / JSON 等表格文件；老格式 .xls 请先另存为 .xlsx 或 .csv。';

export default function DataChart() {
  const { jobs, start, cancel, restoreLatest } = useJobs();
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [fileId, setFileId] = useState<string | null>(null);
  const [cols, setCols] = useState<string[]>([]);
  const [xCol, setXCol] = useState('');
  const [yCol, setYCol] = useState('');
  const [chartType, setChartType] = useState('line');
  const [title, setTitle] = useState('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);

  const loadFiles = useCallback(() => {
    // 不再只看 .csv：XLSX/TSV/JSON 由后端统一解析成行列，前端只按「能不能解析成表」筛候选
    listFiles().then(fs => setFiles(fs.filter(f => isTableFile(f.ext)))).catch(() => {});
  }, []);
  useEffect(loadFiles, [loadFiles]);

  const loadCols = useCallback(async (fid: string) => {
    try {
      const t = await tableInfo(fid);
      if (!t.columns.length) throw new Error('未能识别到列名，请确认首行是表头。');
      setCols(t.columns);
      setXCol(t.columns[0]);
      setYCol(t.columns[1] || t.columns[0]);
      if (t.truncated) {
        setUploadNotice(`数据行数较多，后端只解析了前 ${t.rows} 行用于选列与绘图。`);
      }
    } catch (e: any) {
      // 后端 422 的 detail 已经是中文原因（如 .xls 需另存），原样展示，不换成通用报错
      setError(e?.message || '无法解析表格列');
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
    if (!fileId) { setError('请先上传或选择一个数据文件。'); return; }
    if (!cols.length) { setError('尚未识别到数据列，请重新选择文件或检查首行表头。'); return; }
    try {
      const id = await start('chart', {
        file_id: fileId, x_col: xCol, y_col: yCol, chart_type: chartType, title,
      });
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [fileId, cols, xCol, yCol, chartType, title, start]);

  const png = job?.artifacts.find(a => a.kind === 'png');

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="chart" size={20} /></span>
        <div>
          <h1 className="skill-head-title">数据图表</h1>
          <p className="skill-head-desc">上传表格文件（CSV / XLSX / TSV / JSON），选择横纵列与图表类型，由后端 matplotlib 用真实数值渲染出版级 PNG（含中文字体）。</p>
        </div>
      </div>

      <div className="skill-card">
        <div className="skill-field-label">数据文件</div>
        <div className="skill-files">
          {files.length === 0 && <div className="skill-empty">暂无可解析为表格的文件，请上传。</div>}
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
          <Icon name="plus" size={14} /> {uploading ? '上传中……' : '上传数据文件'}
          {/* 不设 accept：文件选择器不给类型门槛，能不能画由后端解析结果说话 */}
          <input
            type="file"
            style={{ display: 'none' }}
            disabled={uploading}
            onChange={e => { const f = e.target.files?.[0]; if (f) void onUpload(f); e.target.value = ''; }}
          />
        </label>
        <div className="chat-notice">支持选择任意文件，服务端处理能力以实际上传结果为准。{TABLE_HINT}</div>
        {uploadNotice && <div className="chat-notice">{uploadNotice}</div>}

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
            <label className="skill-field">
              <span className="skill-field-label">标题（可选）</span>
              <input className="skill-input" value={title} placeholder="默认使用文件名" onChange={e => setTitle(e.target.value)} />
            </label>
          </div>
        )}

        <div className="skill-toolbar">
          <span className="skill-toolbar-hint">Y 列必须为数值；饼图以 X 列为标签。</span>
          <button className="send-btn skill-run" type="button" disabled={running || !fileId} onClick={() => void submit()}>
            <Icon name="send" size={14} /> {running ? '渲染中……' : '生成图表'}
          </button>
        </div>
      </div>

      {error && <div className="chat-error">{error}</div>}

      {job && (
        <div className="skill-card">
          <div className="skill-out-head">
            <span className={`job-badge ${job.status}`}>
              {jobStatusLabel(job.status)}
            </span>
            <span className="toolbar-spacer" />
            {running && <button className="btn-secondary" type="button" onClick={() => void cancel(job.id)}>取消任务</button>}
            {(job.status === 'error' || job.status === 'timeout') && (
              <button className="btn-secondary" type="button" onClick={() => void submit()}>重试</button>
            )}
          </div>
          {job.error && <div className="chat-error">{job.error}</div>}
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