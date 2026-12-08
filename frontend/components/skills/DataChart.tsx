'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { FileMeta, artifactUrl, isTableFile, jobStatusLabel, listFiles, tableInfo, uploadFile } from '@/lib/api';
import { ThinkGraph, hasThinking } from '@/lib/thinking';
import { JobRuntime, useJobs } from '../Jobs';
import { Icon } from '../Icons';

const CHART_TYPES = [
  { id: 'line', label: '折线图' },
  { id: 'bar', label: '柱状图' },
  { id: 'scatter', label: '散点图' },
  { id: 'pie', label: '饼图' },
];

const CHART_CN: Record<string, string> = {
  line: '折线图', bar: '柱状图', scatter: '散点图', pie: '饼图',
  'stacked-bar': '堆叠柱状图', boxplot: '箱线图', heatmap: '热力图',
};

const AGGS = [
  { id: 'none', label: '不聚合（逐行出点）' },
  { id: 'sum', label: '按类别求和' },
  { id: 'mean', label: '按类别取均值' },
  { id: 'min', label: '按类别取最小' },
  { id: 'max', label: '按类别取最大' },
];

const SORTS = [
  { id: 'source', label: '保持原始行序' },
  { id: 'asc', label: '按数值升序' },
  { id: 'desc', label: '按数值降序' },
  { id: 'x_asc', label: '按横轴字典序' },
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
  /** auto = 走 DataFlow 编排（后端推荐图型并出五项校验）；manual = 原来那条手选列链路；
   *  formula = 不上传文件，由后端把公式/物理模型翻译成 numpy 代码、在沙箱里算出数据再画图 */
  const [mode, setMode] = useState<'auto' | 'manual' | 'formula'>('auto');
  const [formula, setFormula] = useState('');
  const [dfType, setDfType] = useState('');
  const [agg, setAgg] = useState('none');
  const [sort, setSort] = useState('source');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);

  const loadFiles = useCallback(() => {
    // 自动编排链路连 PDF 表格也要能选，所以这里不再按扩展名筛；筛法挪到列表渲染处
    listFiles().then(setFiles).catch(() => {});
  }, []);
  useEffect(loadFiles, [loadFiles]);
  /** 手动链路只列能被 tableInfo 读出列的文件；自动链路全放出来，能不能解析由后端说了算 */
  const shownFiles = mode === 'auto' ? files : files.filter(f => isTableFile(f.ext));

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
    const mine = Object.values(jobs).filter(j => j.kind === 'dataflow' || j.kind === 'chart');
    const running = mine.filter(j => j.status === 'running');
    const j = running.length ? running[running.length - 1] : mine[mine.length - 1];
    if (j) {
      setJobId(j.id);
      setMode(j.kind === 'dataflow' ? 'auto' : (j.payload.formula ? 'formula' : 'manual'));
      const fid = j.payload.file_id as string | undefined;
      if (j.kind === 'chart') {
        const text = j.payload.formula as string | undefined;
        if (text) setFormula(text);
      }
      if (fid) {
        setFileId(fid);
        // DataFlow 任务的列在后端 IR 里，不必（也无法对 PDF）再走一次前端读列
        if (j.kind === 'chart') void loadCols(fid);
      }
    } else {
      // 刷新页面后两种链路都要捞：DataFlow 是新的默认入口，chart 是老链路
      void restoreLatest('dataflow');
      void restoreLatest('chart');
    }
  }, [jobs, jobId, loadCols, restoreLatest]);

  const job = jobId ? jobs[jobId] : undefined;
  const running = job?.status === 'running';

  const pick = (fid: string | null) => {
    setFileId(fid);
    setError(null);
    if (!fid) { setCols([]); return; }
    // 自动链路的列由后端 IR 决定，不需要前端先读出列名（PDF 更是读不出来）
    if (mode === 'manual') void loadCols(fid);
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
    if (mode === 'formula') {
      // 公式模式没有文件可校验，唯一的前置条件就是「真写了点什么」——空串交给后端也是白跑一趟
      if (!formula.trim()) { setError('请写下公式或物理模型，例如「爱因斯坦固体热容，特征温度 300K」。'); return; }
    } else if (!fileId) {
      setError('请先上传或选择一个数据文件。');
      return;
    }
    if (mode === 'manual' && !cols.length) {
      setError('尚未识别到数据列，请重新选择文件或检查首行表头。');
      return;
    }
    try {
      const id = mode === 'formula'
        ? await start('chart', { formula: formula.trim(), chart_type: chartType, title })
        : mode === 'auto'
        // 自动链路不传列名：横纵轴由后端 IR 的字段角色决定，前端不该替它猜
        ? await start('dataflow', { file_id: fileId, chart_type: dfType, aggregate: agg, sort, title })
        : await start('chart', {
            file_id: fileId, x_col: xCol, y_col: yCol, chart_type: chartType, title,
          });
      setJobId(id);
    } catch (e: any) {
      setError(e?.message || '无法连接后端服务，请确认 scripts\\start.bat 已运行。');
    }
  }, [fileId, cols, mode, formula, xCol, yCol, chartType, dfType, agg, sort, title, start]);

  const png = job?.artifacts.find(a => a.kind === 'png');
  const json = job?.artifacts.find(a => a.kind === 'json');
  // 公式链路把沙箱算出来的那表数据也落成产物，用户拿到的不只是图，还有能自己重画的数
  const csv = job?.artifacts.find(a => a.kind === 'csv');
  // 后端在出图同一次解析里另存了一段本机可运行的绘图脚本；生成失败时它只是缺席，不影响图片
  const code = job?.artifacts.find(a => a.kind === 'code');
  const graph: ThinkGraph | null = job?.thinking || null;

  return (
    <div className="skill-wrap">
      <div className="skill-head">
        <span className="skill-head-icon"><Icon name="chart" size={20} /></span>
        <div>
          <h1 className="skill-head-title">数据图表</h1>
          <p className="skill-head-desc">自动编排链路由后端做准入检查、解析成统一中间表示、推荐图型并逐项校验；手动链路仍然由你自己选横纵列。两条链路的 PNG 出自同一套绘图代码。</p>
        </div>
      </div>

      <div className="skill-card">
        <div className="seg-row" role="radiogroup" aria-label="出图链路">
          <button type="button" role="radio" aria-checked={mode === 'auto'}
                  className={`seg-btn ${mode === 'auto' ? 'is-on' : ''}`}
                  onClick={() => setMode('auto')}>自动编排（DataFlow）</button>
          <button type="button" role="radio" aria-checked={mode === 'manual'}
                  className={`seg-btn ${mode === 'manual' ? 'is-on' : ''}`}
                  onClick={() => setMode('manual')}>手动选列</button>
          <button type="button" role="radio" aria-checked={mode === 'formula'}
                  className={`seg-btn ${mode === 'formula' ? 'is-on' : ''}`}
                  onClick={() => setMode('formula')}>通过公式/模型生成数据</button>
          <span className="seg-hint">
            {mode === 'auto'
              ? '任意数据文件：类型判定只信文件头，图型与横纵轴由后端推荐，过程在右下角思考浮窗里可视化展开。'
              : mode === 'formula'
              ? '不用上传文件：写下公式或物理模型，后端把它翻成 numpy 代码放进受限子进程算出数据，图和模拟数据表一起回来。'
              : '自己指定横纵列与图型，后端直接渲染，不做推荐与校验。'}
          </span>
        </div>
        {mode === 'formula' ? (
          <>
            <label className="skill-field-label">公式 / 物理模型</label>
            <textarea
              className="skill-textarea"
              rows={6}
              value={formula}
              maxLength={2000}
              placeholder={'例如：请画出爱因斯坦固体内能随温度的变化趋势，特征温度 300K\n\n也可以直接写：U = 3R(θ/2 + θ/(e^{θ/T} - 1))，θ=300K，T 从 20K 到 1200K，叠加 3% 高斯噪声的模拟实验数据'}
              onChange={e => setFormula(e.target.value)}
            />
            <div className="chat-notice">
              模型信息不全时后端会直接问你要补充条件，不会替你编数据；算出的代码在受限子进程里执行，只允许 numpy 与 math。
            </div>
          </>
        ) : (
          <>
        <div className="skill-field-label">数据文件</div>
        <div className="skill-files">
          {shownFiles.length === 0 && <div className="skill-empty">还没有数据文件，请先上传。</div>}
          {shownFiles.map(f => (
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
          </>
        )}

        {mode === 'formula' && (
          <div className="chart-controls">
            <label className="skill-field">
              <span className="skill-field-label">图表类型</span>
              <select className="skill-input" value={chartType} onChange={e => setChartType(e.target.value)}>
                {CHART_TYPES.filter(t => t.id !== 'pie').map(t => <option key={t.id} value={t.id}>{t.label}</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">标题（可选）</span>
              <input className="skill-input" value={title} placeholder="默认用模型名，如「爱因斯坦固体内能」" onChange={e => setTitle(e.target.value)} />
            </label>
          </div>
        )}

        {mode === 'manual' && cols.length > 0 && (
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

        {mode === 'auto' && (
          <div className="chart-controls">
            <label className="skill-field">
              <span className="skill-field-label">图型偏好</span>
              <select className="skill-input" value={dfType} onChange={e => setDfType(e.target.value)}>
                <option value="">交给后端推荐</option>
                {CHART_TYPES.map(t => <option key={t.id} value={t.id}>{t.label}（若被排除会说明原因）</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">聚合方式</span>
              <select className="skill-input" value={agg} onChange={e => setAgg(e.target.value)}>
                {AGGS.map(a => <option key={a.id} value={a.id}>{a.label}</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">排序</span>
              <select className="skill-input" value={sort} onChange={e => setSort(e.target.value)}>
                {SORTS.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
            </label>
            <label className="skill-field">
              <span className="skill-field-label">标题（可选）</span>
              <input className="skill-input" value={title} placeholder="默认「Y 列 vs X 列」" onChange={e => setTitle(e.target.value)} />
            </label>
          </div>
        )}

        <div className="skill-toolbar">
          <span className="skill-toolbar-hint">
            {mode === 'auto'
              ? '缺失值以断点表示、不按 0 处理；聚合在原始精度上做，只在渲染时舍入。'
              : mode === 'formula'
              ? '理论值画线、带「实验/模拟」字样的系列画散点；随机种子固定，重跑得到同一条曲线。'
              : 'Y 列必须为数值；饼图以 X 列为标签。'}
          </span>
          <button className="send-btn skill-run" type="button"
                  disabled={running || (mode === 'formula' ? !formula.trim() : !fileId)}
                  onClick={() => void submit()}>
            <Icon name="send" size={14} /> {running ? '渲染中……' : mode === 'auto' ? '开始编排' : mode === 'formula' ? '生成数据与图表' : '生成图表'}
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
          {/* 降级口径必须跟着产物一起留在页面上：公式链路可能是「内置库 + 教科书常数」算出来的，
              只在跑的那一刻说一次，等于刷新后悄悄把 caveat 抹掉。
              dataflow 的画廊自己会渲染 final.notices，这里再打一遍就是同句话出现两次。*/}
          {job.kind !== 'dataflow' &&
            job.notices.map((n, i) => <div key={`jn-${i}`} className="chat-notice">{n}</div>)}
          {running && !png && (
            <div className="chat-notice">
              {job.kind === 'dataflow'
                ? '正在做准入检查与解析，进度见右下角「思考中」浮窗……'
                : job.payload.formula
                ? '正在把公式翻译成 numpy 代码，并在受限子进程里求解、绘图……'
                : '正在读取数据并渲染图表……'}
            </div>
          )}
          {job.kind === 'dataflow' && hasThinking(graph) && <DataFlowResult graph={graph} />}          {png && (
            <>
              <img className="chart-img" src={artifactUrl(png.url)} alt="生成的图表" />
              <div className="df-acts">
                <a className="btn-secondary" href={artifactUrl(png.url)} download={png.name}>
                  <Icon name="doc" size={14} /> 下载 chart.png
                </a>
                {csv && (
                  <a className="btn-secondary" href={artifactUrl(csv.url)} download={csv.name}>
                    <Icon name="doc" size={14} /> 下载 formula_data.csv
                  </a>
                )}
                {json && (
                  <a className="btn-secondary" href={artifactUrl(json.url)} download={json.name}>
                    <Icon name="doc" size={14} /> 下载 chart.json
                  </a>
                )}
                {code && (
                  <a className="btn-secondary" href={artifactUrl(code.url)} download={code.name}>
                    <Icon name="doc" size={14} /> 📥 下载本地绘图脚本 (.py)
                  </a>
                )}
              </div>
              {code && (
                <p className="chat-notice">
                  {job.payload.formula
                    ? '脚本里内联了同一段公式代码与同一个随机种子，装好依赖直接运行即可，不需要任何数据文件。支持本地 Origin 驱动。'
                    : '下载后请将原数据文件放在同一目录下，安装依赖后可直接运行。支持本地 Origin 驱动。'}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

const s = (v: unknown): string => (typeof v === 'string' ? v : v == null ? '' : String(v));
const n = (v: unknown): string => (typeof v === 'number' ? String(v) : v == null ? '—' : s(v));

/**
 * DataFlow 的结构化结论：图型与理由、IR 字段摘要、五项校验逐项、可复现指纹。
 *
 * 顺序照任务书的输出要求来（结论 → 依据 → 校验 → 产物），一条都不自己编：
 * 所有字段都来自后端事件，页面只做排版与截断。
 */
function DataFlowResult({ graph }: { graph: ThinkGraph }) {
  const spec = graph.spec;
  const rec = graph.candidates;
  const prof = (graph.ir?.profile || {}) as Record<string, any>;
  const fields = graph.ir?.fields || [];
  const checks = graph.verify?.checks || [];
  const notices = graph.final?.notices || [];
  const optionText = graph.echartsOption ? JSON.stringify(graph.echartsOption, null, 1) : '';
  const GRADE_CN: Record<string, string> = { ok: '良好', warn: '有告警', poor: '不达标' };
  const aggNote = s(spec?.aggregate?.note);
  const missingNote = s(spec?.missing?.note);
  const truncNote = s(spec?.axis?.y?.truncation_note) || s(spec?.axis?.x?.truncation_note);
  const reproducible = Boolean(s(spec?.checksum) || Object.keys(spec?.provenance || {}).length);

  return (
    <div className="df-report">
      <div className="df-h">图型结论</div>
      <div className="df-lead">
        <b>{CHART_CN[s(spec?.chart_type)] || s(spec?.chart_type) || '尚未选定'}</b>
        {spec ? ` · ${spec.data?.categories?.length ?? 0} 个数据点` : ''}
        {spec?.title ? ` · 「${s(spec.title)}」` : ''}
      </div>
      <div className="df-kv">
        <span>横轴</span><b>{s(spec?.x?.axis_name) || '—'}</b>
        <span>纵轴</span><b>{s(spec?.y?.axis_name) || '—'}</b>
        <span>聚合</span><b>{s(spec?.aggregate?.mode) || '—'}</b>
        <span>排序</span><b>{s(spec?.sort?.mode) || '—'}</b>
      </div>
      {aggNote && <div className="df-sub">{aggNote}</div>}
      {missingNote && (
        <div className="df-sub">缺失 {n(spec?.missing?.cell_count)} 格、图上留 {n(spec?.missing?.count)} 个断点；零值 {n(spec?.zero?.count)} 格分开计数。</div>
      )}
      {truncNote && <div className="chat-notice">轴范围：{truncNote}</div>}

      {rec && (rec.candidates.length > 0 || rec.excluded.length > 0) && (
        <>
          <div className="df-h">推荐理由（含排除项）</div>
          {rec.note && <div className="df-sub">{rec.note}</div>}
          <div className="df-cands">
            {rec.candidates.map(c => (
              <div key={c.chart_type} className="df-cand is-accept">
                <span className="df-cand-name">{CHART_CN[c.chart_type] || c.chart_type}</span>
                <span className="df-cand-bar"><i style={{ width: `${Math.round((c.confidence || 0) * 100)}%` }} /></span>
                <span className="df-cand-conf">{(c.confidence || 0).toFixed(2)}</span>
                <span className="df-cand-why">{c.reason}</span>
              </div>
            ))}
            {rec.excluded.map(c => (
              <div key={c.chart_type} className="df-cand is-reject">
                <span className="df-cand-name">{CHART_CN[c.chart_type] || c.chart_type}</span>
                <span className="df-cand-tag">排除</span>
                <span className="df-cand-why">{c.exclude_reason || c.reason}</span>
              </div>
            ))}
          </div>
        </>
      )}

      {fields.length > 0 && (
        <>
          <div className="df-h">IR 字段摘要（{prof.row_count ?? fields.length} 行 × {fields.length} 列）</div>
          <table className="df-fields">
            <thead>
              <tr><th>字段</th><th>角色</th><th>类型</th><th>单位</th><th>有效</th><th>缺失</th><th>零值</th><th>基数</th><th>范围</th></tr>
            </thead>
            <tbody>
              {fields.map(f => (
                <tr key={f.name}>
                  <td title={f.name}>{f.name}</td>
                  <td>{f.role}</td>
                  <td>{f.dtype}</td>
                  <td>{f.unit || '—'}</td>
                  <td>{f.numeric ?? 0}/{f.count ?? 0}</td>
                  <td className={f.missing ? 'is-warn' : ''}>{f.missing ?? 0}</td>
                  <td className={f.zero ? 'is-warn' : ''}>{f.zero ?? 0}</td>
                  <td>{f.distinct ?? '—'}</td>
                  <td>{f.min == null && f.max == null ? '—' : `${f.min} ~ ${f.max}`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="df-sub">
            数据质量 {GRADE_CN[s(prof.grade)] || s(prof.grade) || '未知'} · 缺失 {n(prof.missing_cells)} 格 · 零值 {n(prof.zero_cells)} 格
            · 重复行 {n(prof.duplicate_rows)} · 合并单元格 {n(prof.merged_cells)} · 公式格 {n(prof.formula_cells)}
            · 最多小数位 {n(prof.precision_max_decimals)}
          </div>
          {(prof.issues || []).length > 0 && (
            <ul className="df-issues">{(prof.issues as string[]).map((x, i) => <li key={i}>{x}</li>)}</ul>
          )}
        </>
      )}

      {checks.length > 0 && (
        <>
          <div className="df-h">五项校验{graph.verify?.retry ? ` · 第 ${Number(graph.verify.retry) + 1} 轮` : ''}</div>
          <ul className="df-checks">
            {checks.map(c => (
              <li key={c.id} className={c.passed ? 'is-ok' : 'is-bad'}>
                <b>{c.passed ? '✓' : '✗'} {c.name}</b>
                <span>{c.detail}</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {reproducible && (
        <div className="df-repro">
          <span>pipeline {s(spec?.pipeline_version)}</span>
          <span>IR {s(spec?.ir_version)}</span>
          <span>dataset {s(spec?.dataset_id || graph.ir?.dataset_id)}</span>
          <span>checksum <code>{s(spec?.checksum)}</code></span>
          {(spec?.repair_log || []).length > 0 && <span>已修复 {(spec?.repair_log as string[]).join(' / ')}</span>}
        </div>
      )}

      {notices.map((x, i) => <div key={i} className="chat-notice">{x}</div>)}

      {optionText && (
        <details className="df-opt">
          <summary>查看 ECharts option（{optionText.length.toLocaleString()} 字符 · 本部署未引入 echarts 依赖，产物为 chart.json）</summary>
          <pre>{optionText.slice(0, 6000)}{optionText.length > 6000 ? '\n… 完整内容见 chart.json' : ''}</pre>
        </details>
      )}
    </div>
  );
}