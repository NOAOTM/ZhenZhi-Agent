'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { JobStep, artifactUrl, jobStatusLabel } from '@/lib/api';
import { ThinkGraph, ThinkNode, hasThinking } from '@/lib/thinking';
import { JobRuntime, useJobs } from './Jobs';
import { Icon } from './Icons';

const KIND_LABELS: Record<string, string> = {
  chat: '对话生成',
  'lit-guide': '文献导读',
  chart: '数据图表',
  'knowledge-front': '知识前沿',
  food: '美食推荐',
  inspiration: '灵感前沿',
  research: '深度文献分析',
  image: '文生图',
  'surface3d': '3D 曲面',
  dataflow: '数据编排',
  ppt: '组会 PPT',
};

const DOT: Record<JobStep['status'], string> = {
  pending: 'var(--color-text-faint)',
  running: 'var(--color-settings)',
  done: 'var(--color-primary)',
  error: 'var(--color-danger)',
  skipped: 'var(--color-border-strong)',
};

/** 画布几何：一处改动会同时影响连线锚点、小地图与滚动范围，所以全部走常量。 */
const CARD_W = 182;
const CARD_H = 66;
const GAP_X = 92;
const ROW_Y = [34, 34 + CARD_H + 46];
const PAD = 18;
const ZOOM_MIN = 0.55;
const ZOOM_MAX = 2.2;
/** 分支卡（候选/校验/缺口）比阶段卡矮：它们承载的是「为什么选它」的一句话，不是阶段结论。 */
const BR_W = 158;
const BR_H = 46;
const BR_GAP_Y = 12;

function fmt(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(Math.round(n));
}

function sec(n: number): string {
  if (!Number.isFinite(n)) return '0';
  return n >= 60 ? `${Math.floor(n / 60)}分${Math.round(n % 60)}秒` : `${n < 10 ? n.toFixed(1) : Math.round(n)}秒`;
}

interface Card {
  id: string;
  title: string;
  msg: string;
  status: JobStep['status'];
  elapsed: number | null;
  x: number;
  y: number;
  w: number;
  h: number;
  answer?: boolean;
  /** 思考协议节点类型：决定卡片配色与小徽标；线性布局没有这个字段 */
  kind?: ThinkNode['kind'] | 'step';
  confidence?: number | null;
  pendingTool?: string | null;
  reasoning?: string;
}

interface Edge {
  from: Card;
  to: Card;
  label: string;
  status: JobStep['status'];
  /** 反向边（最终回答 → 被扩展的候选）：走卡片下方的弧，别画成穿过整张图的倒钩 */
  back?: boolean;
}

/**
 * 把步骤序列摊成「链式 + 双行错位」的思维导图坐标。
 *
 * 纯函数、不依赖 React：布局算法一旦和渲染耦合，缩放/小地图/滚动三处就得各算一遍。
 */
function layout(steps: JobStep[], answer: Card | null): { cards: Card[]; edges: Edge[]; w: number; h: number } {
  const cards: Card[] = steps.map((s, i) => ({
    id: s.id,
    title: s.name,
    msg: s.message || (s.status === 'pending' ? '等待执行' : s.status === 'skipped' ? '已跳过' : ''),
    status: s.status,
    elapsed: s.elapsed ?? null,
    x: PAD + i * (CARD_W + GAP_X),
    y: ROW_Y[i % ROW_Y.length],
    w: CARD_W,
    h: CARD_H,
    kind: 'step',
  }));
  const chain = answer ? [...cards, answer] : cards;
  const edges: Edge[] = [];
  for (let i = 0; i < chain.length - 1; i += 1) {
    const from = chain[i];
    const to = chain[i + 1];
    edges.push({
      from,
      to,
      status: to.answer ? from.status : to.status,
      label: from.elapsed != null ? `${from.elapsed}s`
        : from.status === 'running' ? '进行中'
          : from.status === 'pending' ? '' : '—',
    });
  }
  const cols = chain.length;
  // 高度按真实卡片位置算，别写死常数：单行任务留一大片空白会把小地图的比例也带歪。
  const bottom = chain.reduce((m, c) => Math.max(m, c.y + c.h), ROW_Y[0] + CARD_H);
  return {
    cards: chain,
    edges,
    w: PAD * 2 + Math.max(0, cols - 1) * (CARD_W + GAP_X) + CARD_W,
    h: Math.max(230, bottom + PAD),
  };
}

const NODE_KIND_CN: Record<string, string> = {
  phase: '阶段', candidate: '候选', check: '校验', answer: '结论', gap: '信息缺失', pending: '待复核',
};

/**
 * 思考协议图 → 画布坐标：阶段链占第一行，候选/校验/缺口按所属阶段挂在同一列的下方。
 *
 * 参考图的关键不是"好看"，而是让人看见「为什么排除了另外三种」——所以被排除的候选
 * 也必须成为节点（skipped 灰色），只在理由里写一句是不夠的。
 */
function graphLayout(g: ThinkGraph): { cards: Card[]; edges: Edge[]; w: number; h: number } {
  const byId = new Map<string, ThinkNode>(g.nodes.map(n => [n.id, n]));
  const phaseStep = (n: ThinkNode) => (typeof n.step === 'number' && n.step > 0 ? n.step : 1);
  const maxPhase = g.nodes.reduce((m, n) => Math.max(m, n.kind === 'phase' ? phaseStep(n) : 0), 1);
  const colOf = (n: ThinkNode): number => {
    if (n.kind === 'answer') return maxPhase + 1;
    if (n.kind === 'phase') return phaseStep(n);
    return phaseStep(n);                       // 分支节点挂在所属阶段那一列
  };
  const cards: Card[] = [];
  // 先排阶段（决定列宽与首行），再按列把分支节点往下堆
  const phases = g.nodes.filter(n => n.kind === 'phase')
    .sort((a, b) => phaseStep(a) - phaseStep(b));
  const answer = g.nodes.find(n => n.kind === 'answer') || null;
  const colX = (col: number) => PAD + (col - 1) * (CARD_W + GAP_X);
  const bottomOf: Record<number, number> = {};
  for (const n of phases) {
    const col = colOf(n);
    const card: Card = {
      id: n.id, title: n.title, msg: n.summary, status: n.status, elapsed: null,
      x: colX(col), y: PAD + 16, w: CARD_W, h: CARD_H + 12, kind: n.kind,
      reasoning: n.reasoning,
    };
    cards.push(card);
    bottomOf[col] = card.y + card.h;
  }
  const branches = g.nodes.filter(n => n.kind !== 'phase' && n.kind !== 'answer');
  for (const n of branches) {
    const col = colOf(n);
    const top = (bottomOf[col] ?? PAD + CARD_H + 28) + BR_GAP_Y;
    const card: Card = {
      id: n.id, title: n.title, msg: n.summary, status: n.status, elapsed: null,
      x: colX(col) + 10, y: top, w: BR_W, h: BR_H, kind: n.kind,
      confidence: n.confidence, pendingTool: n.pendingTool, reasoning: n.reasoning,
    };
    cards.push(card);
    bottomOf[col] = top + BR_H;
  }
  if (answer) {
    const col = colOf(answer);
    cards.push({
      id: answer.id, title: answer.title, msg: answer.summary, status: answer.status,
      elapsed: null, x: colX(col), y: PAD + 16, w: CARD_W, h: CARD_H + 26,
      kind: 'answer', answer: true, reasoning: answer.reasoning,
    });
  }
  const index = new Map(cards.map(c => [c.id, c]));
  const edges: Edge[] = [];
  for (const e of g.edges) {
    const from = index.get(e.from);
    const to = index.get(e.to);
    if (!from || !to) continue;               // 悬空箭头宁可不上画布，也不画到不存在的节点上
    edges.push({ from, to, label: e.label, status: e.status, back: to.x < from.x });
  }
  // 后端漏发 graph.node 时（只有 step.start），也要能把阶段链连起来
  if (!edges.length) {
    for (let i = 0; i < phases.length - 1; i += 1) {
      const from = index.get(phases[i].id);
      const to = index.get(phases[i + 1].id);
      if (from && to) edges.push({ from, to, label: g.phases[i + 1]?.relation || '', status: to.status });
    }
  }
  const maxCol = Math.max(maxPhase, answer ? maxPhase + 1 : maxPhase);
  const w = PAD * 2 + (maxCol - 1) * (CARD_W + GAP_X) + CARD_W;
  const h = Math.max(260, Object.values(bottomOf).reduce((m, b) => Math.max(m, b), PAD + CARD_H) + PAD + 30);
  return { cards, edges, w, h };
}

/** 连线路径：从左卡右边中点到右卡左边中点的三次贝塞尔，双行错位时自然弯成 S 形。 */
function edgePath(e: Edge): string {
  if (e.back) {
    // 反向边从两张卡的底边中点之间绕过：横穿画布的倒箭头会把阅读顺序彻底打乱
    const x1 = e.from.x + e.from.w / 2;
    const y1 = e.from.y + e.from.h;
    const x2 = e.to.x + e.to.w / 2;
    const y2 = e.to.y + e.to.h;
    const dip = Math.max(y1, y2) + 34;
    return `M ${x1} ${y1} C ${x1} ${dip}, ${x2} ${dip}, ${x2} ${y2}`;
  }
  const x1 = e.from.x + e.from.w;
  const y1 = e.from.y + e.from.h / 2;
  const x2 = e.to.x;
  const y2 = e.to.y + e.to.h / 2;
  const mx = (x1 + x2) / 2;
  return `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
}

function edgeLabelAt(e: Edge): { x: number; y: number } {
  if (e.back) {
    const dip = Math.max(e.from.y + e.from.h, e.to.y + e.to.h) + 34;
    return { x: (e.from.x + e.from.w / 2 + e.to.x + e.to.w / 2) / 2, y: dip + 4 };
  }
  return { x: (e.from.x + e.from.w + e.to.x) / 2, y: (e.from.y + e.to.y) / 2 + CARD_H / 2 - 5 };
}

/**
 * 后台思考浮窗：缩成一行（mini）或摊成节点-连线画布（panel/big）。
 *
 * 画布支持三种移动方式：滚轮滚、按住空白处拖（平移）、右上 −/+ 与「适应」缩放，
 * 右下角小地图点击可直接把视口跳过去。全部手写 SVG + CSS transform，不引第三方图库。
 * 只读展示，不改任务行为；关闭后同一任务不再自动弹出。
 */
export default function ThinkingWindow() {
  const { jobs } = useJobs();
  const router = useRouter();
  const [mode, setMode] = useState<'mini' | 'panel' | 'big'>('mini');
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [zoom, setZoom] = useState(1);
  const [focus, setFocus] = useState<string | null>(null);
  const [tab, setTab] = useState<'console' | 'log' | 'reason'>('console');
  const [vp, setVp] = useState({ l: 0, t: 0, w: 0, h: 0 });
  const dragRef = useRef<{ px: number; py: number; ox: number; oy: number } | null>(null);
  const panRef = useRef<{ px: number; py: number; sl: number; st: number } | null>(null);
  const viewRef = useRef<HTMLDivElement>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const [, setTick] = useState(0);

  const job: JobRuntime | null = useMemo(() => {
    const all = Object.values(jobs).filter(j => !dismissed.has(j.id));
    if (!all.length) return null;
    const running = all.filter(j => j.status === 'running');
    if (running.length) return running[running.length - 1];
    return all.sort((a, b) => (b.endedAt || b.startedAt) - (a.endedAt || a.startedAt))[0] || null;
  }, [jobs, dismissed]);

  const jobId = job?.id || null;
  useEffect(() => {
    if (jobId) { setMode('mini'); setZoom(1); setFocus(null); setTab('console'); }
  }, [jobId]);

  // 依赖用状态字符串而不是 job 对象：每个 token 都会生成新的 job，
  // 跟着重建 setInterval 会让 1 秒计时永远走不满一格。
  useEffect(() => {
    if (job?.status !== 'running') return;
    const t = setInterval(() => setTick(x => x + 1), 1000);
    return () => clearInterval(t);
  }, [jobId, job?.status]);

  useEffect(() => {
    const el = streamRef.current;
    if (el && tab !== 'console') el.scrollTop = el.scrollHeight;
    // 依赖只碰 job：graph 常量在下面的 useMemo 附近才声明，写进依赖数组会踩 TDZ
  }, [job?.reasoning, job?.content, tab, job?.thinking?.console.length]);

  const steps = job?.steps || [];
  const running = job?.status === 'running';
  // 产物判定只算一次：按钮文案和点击行为各查一遍的话，会出现「写着下载 PDF 却跳去正文」。
  const pdf = job?.artifacts.find(a => a.kind === 'pdf' || a.name.endsWith('.pdf')) || null;

  // 步骤总数在 plan/search 之前只有 5 个（deep 是 7）：最终回答节点跟着实际序列走，
  // 不写死步数，否则换 RESEARCH_MODE 就会多出一根悬空的箭头。
  const graph = job?.thinking || null;
  const isGraph = hasThinking(graph);
  const geom = useMemo(() => {
    if (isGraph && graph) return graphLayout(graph);
    const answer: Card | null = job ? {
      id: '__answer__',
      title: '最终回答',
      msg: job.status === 'done' ? (pdf ? '报告已生成' : '回答已完成')
        : running ? '等待正文完成' : job.error || '任务未产出正文',
      status: job.status === 'done' ? 'done' : job.status === 'running' ? 'running'
        : job.status === 'cancelled' ? 'skipped' : 'error',
      elapsed: null,
      x: PAD + steps.length * (CARD_W + GAP_X),
      y: steps.length % ROW_Y.length === 0 ? ROW_Y[0] : ROW_Y[ROW_Y.length - 1],
      w: CARD_W,
      h: CARD_H,
      answer: true,
    } : null;
    return layout(steps, answer);
  }, [steps, job, running, pdf, isGraph, graph]);

  const fit = useCallback(() => {
    const el = viewRef.current;
    if (!el || !geom.w) return;
    const z = Math.min((el.clientWidth - 24) / geom.w, (el.clientHeight - 24) / geom.h);
    setZoom(Math.max(ZOOM_MIN, Math.min(1, z || 1)));
    el.scrollLeft = 0;
    el.scrollTop = 0;
  }, [geom.w, geom.h]);

  // 滚轮只在按住 Ctrl/⌘ 时缩放，否则保持原生滚动：触控板上直接滚动才是预期行为。
  // React 的 onWheel 是 passive 监听，preventDefault 会被忽略，所以这里手动挂非 passive。
  useEffect(() => {
    const el = viewRef.current;
    if (!el || mode === 'mini') return;
    const onWheel = (ev: WheelEvent) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      setZoom(z => Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, z * (ev.deltaY > 0 ? 0.9 : 1.1))));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [mode]);

  // 小地图的视口框必须跟着滚动实时动，而 React 不会因为 scrollLeft 变化重渲染。
  // 这里按时间戳节流而不是 rAF：后台标签页的 rAF 会被暂停，视口框会直接冻在 0。
  useEffect(() => {
    const el = viewRef.current;
    if (!el || mode === 'mini') return;
    let last = 0;
    const sync = (force = false) => {
      const t = Date.now();
      if (!force && t - last < 80) return;
      last = t;
      setVp({ l: el.scrollLeft, t: el.scrollTop, w: el.clientWidth, h: el.clientHeight });
    };
    const onScroll = () => sync();
    sync(true);
    el.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    return () => {
      el.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
  }, [mode, jobId, zoom, geom.w, geom.h]);

  const panStart = (e: React.PointerEvent) => {
    const el = viewRef.current;
    if (!el) return;
    // 卡片上要留给文字选中，只有按住空白处才平移，否则点一下就变成一次拖拽。
    if ((e.target as HTMLElement).closest('.tw-card')) return;
    panRef.current = { px: e.clientX, py: e.clientY, sl: el.scrollLeft, st: el.scrollTop };
    el.setPointerCapture?.(e.pointerId);
  };
  const panMove = (e: React.PointerEvent) => {
    const p = panRef.current;
    const el = viewRef.current;
    if (!p || !el) return;
    el.scrollLeft = p.sl - (e.clientX - p.px);
    el.scrollTop = p.st - (e.clientY - p.py);
  };
  const panEnd = () => { panRef.current = null; };

  const jumpTo = (rx: number, ry: number) => {
    const el = viewRef.current;
    if (!el) return;
    el.scrollLeft = Math.max(0, rx * geom.w * zoom - el.clientWidth / 2);
    el.scrollTop = Math.max(0, ry * geom.h * zoom - el.clientHeight / 2);
  };

  const openReport = () => {
    if (pdf) {
      window.open(artifactUrl(pdf.url), '_blank', 'noopener');
      return;
    }
    // 没有 PDF 产物（导出失败或还在跑）就回主工作区看正文：研究类任务只在 agent 模块渲染报告。
    router.push('/');
    setMode('mini');
  };

  // 来源条数只存在于 search 步骤的完成文案里（SSE 没有单独字段）：取不到就显示「—」，
  // 宁可空着也不把步骤数或产物数当成来源数。必须放在提前 return 之前——hook 顺序不能随 job 有无而变。
  const sources = useMemo(() => {
    const hit = steps.map(s => s.message || '').join(' ').match(/(\d+)\s*条来源/);
    return hit ? Number(hit[1]) : null;
  }, [steps]);

  if (!job) return null;

  const cur = steps.find(s => s.status === 'running');
  const now = job.endedAt || Date.now();
  const used = Math.max(0, (now - job.startedAt) / 1000);
  const chars = job.content.length + job.reasoning.length;
  const eta = job.progress?.etaSeconds ?? null;
  const pct = running ? (job.progress?.percent ?? 0) : job.status === 'done' ? 100 : job.progress?.percent ?? 0;
  const failed = job.status === 'error' || job.status === 'timeout';
  const burn = used > 4 ? (chars * 0.7) / (used / 60) : 0;
  const focused = steps.find(s => s.id === focus) || null;
  const fcard = geom.cards.find(c => c.id === focus) || null;
  // 思考图模式下的真实数据摘要：列数/点数/校验通过数，全部取自后端事件，页面不自己算
  const irFields = graph?.ir?.fields.length ?? 0;
  const irRows = graph?.ir?.row_count ?? null;
  const dataPts = graph?.spec?.data?.series?.[0]?.values.length ?? null;
  const checksPassed = graph?.verify?.checks.filter(c => c.passed).length ?? null;
  const checksTotal = graph?.verify?.checks.length ?? null;
  // 缩得很小时，内容层也得铺满视口：否则点阵背景只盖住左上角一块，下方露出一片死白。
  const scaleW = Math.max(geom.w, (vp.w || 0) / zoom);
  const scaleH = Math.max(geom.h, (vp.h || 0) / zoom);
  const worldW = scaleW * zoom;
  const worldH = scaleH * zoom;
  const statusText = running ? '思考中' : jobStatusLabel(job.status);

  const onHeadDown = (e: React.PointerEvent) => {
    dragRef.current = { px: e.clientX, py: e.clientY, ox: offset.x, oy: offset.y };
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);
  };
  const onHeadMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    setOffset({
      x: Math.max(-window.innerWidth + 200, Math.min(40, d.ox + (e.clientX - d.px))),
      y: Math.max(-window.innerHeight + 160, Math.min(40, d.oy + (e.clientY - d.py))),
    });
  };
  const onHeadUp = () => { dragRef.current = null; };
  const close = () => setDismissed(prev => new Set(prev).add(job.id));

  return (
    <div className={`tw tw-mode-${mode}`} style={{ transform: `translate(${offset.x}px, ${offset.y}px)` }}>
      <div className="tw-head" onPointerDown={onHeadDown} onPointerMove={onHeadMove} onPointerUp={onHeadUp}>
        <span className={`tw-dot tw-${job.status}`} />
        <span className="tw-title">{running ? '深度思考中' : `思考${statusText}`}</span>
        <span className="tw-kind">{KIND_LABELS[job.kind] || job.kind}</span>
        <span className="tw-spacer" />
        <button className="tw-btn" type="button" title={mode === 'mini' ? '展开思考窗口' : '收起为小条'}
                onClick={() => setMode(m => (m === 'mini' ? 'panel' : 'mini'))}>
          <Icon name={mode === 'mini' ? 'panel' : 'chevron'} size={13} />
        </button>
        {mode !== 'mini' && (
          <button className="tw-btn" type="button" title={mode === 'big' ? '还原窗口' : '放大窗口'}
                  onClick={() => setMode(m => (m === 'big' ? 'panel' : 'big'))}>
            <Icon name={mode === 'big' ? 'eye' : 'grid'} size={13} />
          </button>
        )}
        <button className="tw-btn" type="button" title="关闭" onClick={close}>
          <Icon name="close" size={13} />
        </button>
      </div>

      {mode === 'mini' ? (
        <button className="tw-mini" type="button" onClick={() => setMode('panel')}>
          <span className="tw-nodes">
            {steps.map((s, i) => (
              <React.Fragment key={s.id}>
                {i > 0 && <i className="tw-edge" />}
                <i className="tw-nd" style={{ background: DOT[s.status] }} title={s.name} />
              </React.Fragment>
            ))}
          </span>
          <span className="tw-mini-text">
            {running
              ? <>第 {cur?.stepIndex || job.progress?.currentStep || 1}/{steps.length || job.progress?.totalSteps || 1} 步 · {cur?.name || '准备中'}
                  {eta != null && ` · 约剩 ${sec(eta)}`}</>
              : job.status === 'done' ? `已完成 · 用时 ${sec(used)}`
                : job.status === 'cancelled' ? '任务已取消'
                : job.status === 'timeout' ? '任务超时 · 已停止等待'
                : (job.error || '任务未完成')}
          </span>
          <span className="tw-mini-go">查看 ›</span>
        </button>
      ) : (
        <div className="tw-body">
          <div className="tw-map">
            <aside className="tw-stats">
              <div><span>BURN</span><b>{burn ? `${fmt(burn)}` : '—'}<i>tok/min</i></b></div>
              {isGraph ? (
                <div><span>DATA</span><b>{irFields || '—'}<i>{irRows == null ? '列' : `列 · ${irRows} 行`}</i></b></div>
              ) : (
                <div><span>SOURCES</span><b>{sources == null ? '—' : sources}<i>条</i></b></div>
              )}
              {isGraph && (
                <div><span>POINTS</span><b>{dataPts == null ? '—' : dataPts}<i>个数据点</i></b></div>
              )}
              <div><span>REMAINING</span><b>{eta == null ? '—' : sec(eta)}</b></div>
              <div><span>TIME</span><b>{sec(used)}</b></div>
              {isGraph && checksTotal != null && (
                <div className={`tw-checks${checksPassed === checksTotal ? ' is-ok' : checksPassed == null ? '' : ' is-bad'}`}>
                  五项校验 {checksPassed ?? 0}/{checksTotal}
                </div>
              )}
              <div className="tw-bar"><i style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} /></div>
              <button className="tw-jump" type="button" onClick={openReport}>
                {pdf ? '下载 PDF 报告' : job.kind === 'research' ? '打开报告页' : '查看回答'}
              </button>
            </aside>

            <div className="tw-viewwrap">
              <div className="tw-view" ref={viewRef} onPointerDown={panStart}
                   onPointerMove={panMove} onPointerUp={panEnd} onPointerCancel={panEnd}>
                <div className="tw-world" style={{ width: worldW, height: worldH }}>
                  <div className="tw-scale" style={{ transform: `scale(${zoom})`, width: scaleW, height: scaleH }}>
                    <svg className="tw-links" width={geom.w} height={geom.h} aria-hidden="true">
                      {geom.edges.map((e, i) => (
                        <g key={`${e.from.id}-${e.to.id}-${i}`} className={`tw-lk tw-lk-${e.status}`}>
                          <path d={edgePath(e)} className="tw-link" />
                          {e.label && (
                            <text x={edgeLabelAt(e).x} y={edgeLabelAt(e).y} className="tw-lab" textAnchor="middle">
                              {e.label}
                            </text>
                          )}
                        </g>
                      ))}
                    </svg>
                    {geom.cards.map(c => (
                      <div key={c.id}
                           className={`tw-card tw-card-${c.status}${c.answer ? ' is-answer' : ''}`
                             + `${c.kind && c.kind !== 'step' ? ` tw-k-${c.kind}` : ''}`
                             + `${focus === c.id ? ' is-focus' : ''}`}
                           style={{ left: c.x, top: c.y, width: c.w, minHeight: c.h }}
                           role="button" tabIndex={0}
                           title={c.reasoning || c.msg || c.title}
                           onClick={() => setFocus(f => (f === c.id ? null : c.id))}
                           onKeyDown={ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); setFocus(f => (f === c.id ? null : c.id)); } }}>
                        <span className="tw-card-dot" style={{ background: DOT[c.status] }} />
                        {c.kind && c.kind !== 'step' && (
                          <span className="tw-card-kind">{NODE_KIND_CN[c.kind] || c.kind}</span>
                        )}
                        <span className="tw-card-title">{c.title}</span>
                        {c.confidence != null && (
                          <span className="tw-card-conf">{c.confidence.toFixed(2)}</span>
                        )}
                        {c.elapsed != null && <span className="tw-card-time">{c.elapsed}s</span>}
                        <span className={`tw-card-msg${c.pendingTool ? ' is-wait' : ''}`}>
                          {c.pendingTool ? `等待 ${c.pendingTool} 返回…` : c.msg}
                        </span>
                        {c.answer && (
                          <span className="tw-card-acts">
                            <button type="button" onClick={ev => { ev.stopPropagation(); setTab(t => (t === 'reason' ? 'console' : 'reason')); }}>
                              {isGraph ? '思考过程' : '研究思路'}
                            </button>
                            <button type="button" onClick={ev => { ev.stopPropagation(); openReport(); }}>
                              {job.kind === 'dataflow' ? '查看图表' : '查看报告'}
                            </button>
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className="tw-zoom">
                <button type="button" title="缩小画布" onClick={() => setZoom(z => Math.max(ZOOM_MIN, z * 0.85))}>−</button>
                <span>{Math.round(zoom * 100)}%</span>
                <button type="button" title="放大画布" onClick={() => setZoom(z => Math.min(ZOOM_MAX, z * 1.15))}>+</button>
                <button type="button" title="适应窗口" onClick={fit}>适应</button>
              </div>

              <svg className="tw-mini-map" viewBox={`0 0 ${geom.w} ${geom.h}`} preserveAspectRatio="xMidYMid meet"
                   role="button" aria-label="画布缩略图，点击跳转视口"
                   onClick={ev => {
                     const r = (ev.currentTarget as SVGSVGElement).getBoundingClientRect();
                     jumpTo((ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height);
                   }}>
                {geom.cards.map(c => (
                  <rect key={c.id} x={c.x} y={c.y} width={c.w} height={c.h} rx={7}
                        className={`tw-mm tw-mm-${c.status}`} />
                ))}
                <rect x={vp.l / zoom} y={vp.t / zoom}
                      width={Math.min(geom.w, (vp.w || geom.w) / zoom)}
                      height={Math.min(geom.h, (vp.h || geom.h) / zoom)}
                      className="tw-mm-view" />
              </svg>
            </div>
          </div>

          <div className="tw-tabs">
            <button type="button" className={tab === 'console' ? 'is-on' : ''} onClick={() => setTab('console')}>控制台</button>
            {isGraph && (
              <button type="button" className={tab === 'log' ? 'is-on' : ''} onClick={() => setTab('log')}>
                工具日志{graph?.console.length ? ` · ${graph.console.length}` : ''}
              </button>
            )}
            <button type="button" className={tab === 'reason' ? 'is-on' : ''} onClick={() => setTab('reason')}>
              {isGraph ? '思考过程' : '研究思路'}
              {isGraph
                ? ` · ${(graph?.nodes || []).filter(n => n.reasoning).length} 段`
                : (job.reasoning ? ` · ${fmt(job.reasoning.length)} 字` : '')}
            </button>
            {(focused || fcard) && (
              <button type="button" className="tw-clear" onClick={() => setFocus(null)}>清除选中</button>
            )}
          </div>

          {tab === 'console' ? (
            <div className="tw-console">
              <span>{isGraph ? `> DataFlow.Thinking(${job.kind})` : `Keyan.Think(${job.kind})`}</span>
              <span className={running ? 'is-run' : failed ? 'is-err' : 'is-ok'}>
                {running ? 'RUNNING' : job.status.toUpperCase()}
              </span>
              <span>Time: {sec(used)} · {isGraph
                ? `nodes ${geom.cards.length} · edges ${geom.edges.length}`
                : `chars: ${fmt(chars)}`}{job.model ? ` · ${job.model}` : ''}</span>
              <span className="tw-con-msg">
                {fcard ? `${fcard.title}：${fcard.msg || fcard.status}`
                  : focused ? `${focused.name}：${focused.message || focused.status}`
                  : (isGraph && graph?.console.length ? graph.console[graph.console.length - 1].text
                    : (job.notices[job.notices.length - 1]
                      || (running ? (cur?.message || '等待模型返回…') : (job.error || '已完成'))))}
              </span>
            </div>
          ) : tab === 'log' ? (
            <div className="tw-stream tw-log" ref={streamRef}>
              {(graph?.console || []).map((l, i) => (
                <div key={i} className={`tw-log-${l.kind}`}>{l.text}</div>
              ))}
              {!graph?.console.length && <div className="tw-idle">还没有工具事件：链路尚未开始执行。</div>}
            </div>
          ) : (
            <div className="tw-stream" ref={streamRef}>
              {isGraph ? (
                (graph?.nodes || []).filter(n => n.reasoning).length
                  ? (graph?.nodes || []).filter(n => n.reasoning).map(n => (
                    <div key={n.id} className="tw-reason">
                      <b>{n.title}</b>
                      <p>{n.reasoning}</p>
                      {n.summary && <i className="tw-reason-dec">结论：{n.summary}</i>}
                    </div>
                  ))
                  : <div className="tw-idle">后端还没发出 thinking.delta：第一阶段正在做文件准入检查。</div>
              ) : job.reasoning
                ? <div className="tw-reason">{job.reasoning}</div>
                : job.content
                  ? <div className="tw-reason is-answer">{job.content}</div>
                  : <div className="tw-idle">模型尚未返回思考内容（该档位可能不输出推理过程）。</div>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
