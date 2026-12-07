/**
 * DataFlow 思考协议的前端折叠器——backend/app/dataflow.py 里 fold_thinking() 的 TS 镜像。
 *
 * 为什么要两份：后端那份服务 /status 快照（刷新页面、SSE 断线重连时用），前端这份服务
 * SSE 实时流（每个事件增量更新，不必等任务跑完才画图）。两边的输入输出同形，
 * 语义就只有一处真相：节点/连线都是幂等 upsert，重复投递不会画重。
 */
import type { JobStepStatus } from './api';

export type ThinkNodeKind = 'phase' | 'candidate' | 'check' | 'answer' | 'gap' | 'pending';

export interface ThinkNode {
  id: string;
  kind: ThinkNodeKind;
  step: number | null;
  phase: string;
  title: string;
  summary: string;
  status: JobStepStatus;
  confidence: number | null;
  /** thinking.delta 按所属阶段累加，展开卡片时才显示 */
  reasoning: string;
  /** 收到 phase.awaiting_tool 但还没有对应 tool.result 时的工具名：卡片显示「等待返回」 */
  pendingTool?: string | null;
}

export interface ThinkEdge {
  from: string;
  to: string;
  label: string;
  status: JobStepStatus;
}

export interface ThinkConsoleLine {
  kind: 'call' | 'ok' | 'err';
  step: number | null;
  phase: string;
  text: string;
}

export interface IrField {
  name: string;
  role: string;
  dtype: string;
  unit?: string;
  axis_label?: string;
  count?: number;
  numeric?: number;
  missing?: number;
  zero?: number;
  distinct?: number;
  min?: string | null;
  max?: string | null;
}

export interface IrSummary {
  dataset_id: string | null;
  row_count: number | null;
  fields: IrField[];
  quality: Record<string, unknown>;
  profile: { grade?: string; issues?: string[] } & Record<string, unknown>;
}

export interface ChartCandidate {
  chart_type: string;
  reason?: string;
  confidence?: number;
  accepted?: boolean;
  exclude_reason?: string;
}

export interface ThinkSpec {
  chart_id?: string;
  chart_type?: string;
  title?: string;
  dataset_id?: string;
  x?: Record<string, any>;
  y?: { name?: string; unit?: string | null; axis_name?: string } & Record<string, any>;
  aggregate?: { mode?: string; requested?: string; note?: string } & Record<string, any>;
  sort?: Record<string, any>;
  axis?: { x?: Record<string, any>; y?: Record<string, any> };
  legend?: { capacity?: number; scroll?: boolean } & Record<string, any>;
  missing?: { count?: number; cell_count?: number; keys?: string[]; note?: string } & Record<string, any>;
  zero?: { count?: number; note?: string } & Record<string, any>;
  rounding?: { decimals?: number } & Record<string, any>;
  data?: { categories: string[]; series: { name: string; values: (number | null)[]; raw: string[] }[] };
  provenance?: Record<string, any>;
  checksum?: string;
  pipeline_version?: string;
  ir_version?: string;
  repair_log?: string[];
}

export interface ThinkVerify {
  checks: { id: string; name: string; passed: boolean; detail: string }[];
  passed: boolean;
  retry: number | null;
  summary: string;
}

export interface ThinkFinal {
  chart_id: string | null;
  download_url: string | null;
  json_url: string | null;
  chart_type: string | null;
  dataset_id: string | null;
  notices: string[];
}

export interface ThinkGraph {
  nodes: ThinkNode[];
  edges: ThinkEdge[];
  console: ThinkConsoleLine[];
  phases: { step: number | null; phase: string; title: string; relation: string }[];
  ir: IrSummary | null;
  candidates: { candidates: ChartCandidate[]; excluded: ChartCandidate[];
                x_field?: string | null; y_field?: string | null; note?: string } | null;
  spec: ThinkSpec | null;
  echartsOption: Record<string, unknown> | null;
  verify: ThinkVerify | null;
  final: ThinkFinal | null;
  /** 快照已经折到第几号事件：SSE 续传时靠它把重放的旧事件丢掉，否则控制台会被拼两遍。 */
  lastSeq: number;
}

/** 控制台只留最近这么多行：长任务的 tool 事件能刷出几百行，全留着没法看。 */
const CONSOLE_CAP = 60;
const REASONING_CAP = 2400;

export function emptyThinking(): ThinkGraph {
  return { nodes: [], edges: [], console: [], phases: [], ir: null, candidates: null,
           spec: null, echartsOption: null, verify: null, final: null, lastSeq: 0 };
}

/** 只有真的收到思考协议事件才算有图：老 kind（chat/research）保持原来的线性画布。 */
export function hasThinking(g: ThinkGraph | null): g is ThinkGraph {
  return !!g && (g.nodes.length > 0 || g.console.length > 0 || !!g.final);
}

const str = (v: unknown, d = ''): string => (typeof v === 'string' ? v : v == null ? d : String(v));
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function upsertNode(g: ThinkGraph, id: string, patch: Partial<ThinkNode>): void {
  const i = g.nodes.findIndex(n => n.id === id);
  if (i < 0) {
    g.nodes.push({ id, kind: 'phase', step: null, phase: '', title: id, summary: '',
                   status: 'pending', confidence: null, reasoning: '', pendingTool: null, ...patch });
    return;
  }
  const prev = g.nodes[i];
  g.nodes[i] = {
    ...prev,
    kind: (patch.kind ?? prev.kind),
    step: patch.step !== undefined ? patch.step : prev.step,
    phase: patch.phase || prev.phase,
    title: patch.title || prev.title,
    summary: patch.summary || prev.summary,
    status: patch.status || prev.status,
    // 置信度只有 candidate 会带；没带时别把已有的抹成 null
    confidence: patch.confidence !== undefined ? patch.confidence : prev.confidence,
    reasoning: patch.reasoning !== undefined ? patch.reasoning : prev.reasoning,
    pendingTool: patch.pendingTool !== undefined ? patch.pendingTool : prev.pendingTool,
  };
}

function upsertEdge(g: ThinkGraph, from: string, to: string, label: string,
                   status: JobStepStatus): void {
  if (!from || !to) return;
  const hit = g.edges.find(e => e.from === from && e.to === to);
  if (hit) {
    hit.label = label || hit.label;
    hit.status = status || hit.status;
  } else {
    g.edges.push({ from, to, label, status });
  }
}

/** `> tool(a=1, b=2)`：后端 _args_str 的同款截断，控制台一行不该把整个 payload 打出来。 */
function argsLine(args: Record<string, unknown> | undefined): string {
  const parts: string[] = [];
  const entries = Object.entries(args || {});
  for (let i = 0; i < entries.length; i += 1) {
    if (i >= 4) { parts.push('…'); break; }
    const [k, v] = entries[i];
    parts.push(`${k}=${str(v).slice(0, 24)}`);
  }
  return parts.join(', ');
}

/**
 * 把一个 SSE 事件并进图里。返回新数组的新对象，React 才能靠引用变化重渲染。
 * 与后端 fold_thinking 一致：未知事件原样返回（同一张图重复折叠不会变形）。
 */
export function applyThinkingEvent(graph: ThinkGraph | null, ev: any): ThinkGraph {
  const seq = num(ev?.seq) ?? 0;
  // /status 快照已经把这些事件折进图里了，SSE 又从 seq=1 重放一遍：
  // 节点/连线是幂等的，但控制台与 reasoning 是追加，不去重就会看到双份。
  if (graph && seq > 0 && seq <= graph.lastSeq) return graph;
  const g: ThinkGraph = graph
    ? { ...graph, nodes: graph.nodes.slice(), edges: graph.edges.slice(),
        console: graph.console.slice(), phases: graph.phases.slice() }
    : emptyThinking();
  if (seq > g.lastSeq) g.lastSeq = seq;
  const phase = str(ev?.phase);
  const step = num(ev?.step);
  switch (ev?.type) {
    case 'graph.node': {
      const id = str(ev.id) || `p${step ?? 0}`;
      upsertNode(g, id, {
        kind: (ev.kind as ThinkNodeKind) || 'phase', step, phase,
        title: str(ev.title), summary: str(ev.summary),
        status: (ev.status as JobStepStatus) || 'pending',
        confidence: num(ev.confidence),
      });
      break;
    }
    case 'graph.edge':
      upsertEdge(g, str(ev.from), str(ev.to), str(ev.label),
                 (ev.status as JobStepStatus) || 'pending');
      break;
    case 'thinking.delta': {
      const id = `p${step ?? 0}`;
      const prev = g.nodes.find(n => n.id === id);
      const text = str(ev.delta);
      upsertNode(g, id, {
        kind: prev?.kind || 'phase', step, phase, title: prev?.title || id,
        status: prev?.status || 'running',
        reasoning: ((prev?.reasoning || '') + text).slice(0, REASONING_CAP),
      });
      break;
    }
    case 'tool.call':
      g.console.push({ kind: 'call', step, phase, text: `> ${str(ev.tool)}(${argsLine(ev.args)})` });
      break;
    case 'phase.awaiting_tool':
      // 任务书要求：工具参数阶段可能降级为非流式，必须先给一个「在等什么」的占位
      upsertNode(g, `p${step ?? 0}`, { step, phase, pendingTool: str(ev.tool) || '工具' });
      break;
    case 'tool.result': {
      const ok = ev.status === 'ok';
      const ms = num(ev.latency_ms);
      g.console.push({
        kind: ok ? 'ok' : 'err', step, phase,
        text: `${ok ? 'DONE.' : 'FAILED.'}${ms != null ? ` (Time: ${(ms / 1000).toFixed(2)}s)` : ''} ${str(ev.summary)}`,
      });
      upsertNode(g, `p${step ?? 0}`, { step, phase, pendingTool: null });
      break;
    }
    case 'step.start':
      if (!g.phases.some(p => p.step === step)) {
        g.phases.push({ step, phase, title: str(ev.title), relation: str(ev.relation) });
      }
      break;
    case 'ir.ready':
      g.ir = {
        dataset_id: ev.dataset_id ?? null, row_count: num(ev.row_count),
        fields: (ev.fields || []) as IrField[],
        quality: (ev.quality || {}) as Record<string, unknown>,
        profile: (ev.profile || {}) as IrSummary['profile'],
      };
      break;
    case 'chart.candidates':
      g.candidates = {
        candidates: (ev.candidates || []) as ChartCandidate[],
        excluded: (ev.excluded || []) as ChartCandidate[],
        x_field: ev.x_field ?? null, y_field: ev.y_field ?? null, note: str(ev.note),
      };
      break;
    case 'chart.spec':
      g.spec = (ev.spec || null) as ThinkSpec | null;
      g.echartsOption = (ev.echarts_option || null) as Record<string, unknown> | null;
      break;
    case 'verify.result':
      g.verify = {
        checks: (ev.checks || []) as ThinkVerify['checks'], passed: !!ev.passed,
        retry: num(ev.retry), summary: str(ev.summary),
      };
      break;
    case 'final':
      g.final = {
        chart_id: ev.chart_id ?? null, download_url: ev.download_url ?? null,
        json_url: ev.json_url ?? null, chart_type: ev.chart_type ?? null,
        dataset_id: ev.dataset_id ?? null, notices: (ev.notices || []) as string[],
      };
      if (ev.spec) g.spec = ev.spec as ThinkSpec;
      if (ev.echarts_option) g.echartsOption = ev.echarts_option as Record<string, unknown>;
      break;
    default:
      return graph || g;
  }
  if (g.console.length > CONSOLE_CAP) g.console = g.console.slice(-CONSOLE_CAP);
  return g;
}

/** /status 快照里的 thinking（后端 fold_thinking 的输出）→ 前端图。字段名两边一致，只做防御性归一。 */
export function thinkingFromSnapshot(raw: any): ThinkGraph | null {
  if (!raw || (!raw.nodes?.length && !raw.console?.length && !raw.final)) return null;
  const g = emptyThinking();
  (raw.nodes || []).forEach((n: any) => upsertNode(g, str(n.id), {
    kind: (n.kind as ThinkNodeKind) || 'phase', step: num(n.step), phase: str(n.phase),
    title: str(n.title), summary: str(n.summary), status: (n.status as JobStepStatus) || 'pending',
    confidence: num(n.confidence), reasoning: str(n.reasoning),
    // pendingTool 只在实时流里有意义（工具返回前那一瞬），快照不带就按 null 处理
    pendingTool: n.pendingTool == null ? null : str(n.pendingTool),
  }));
  (raw.edges || []).forEach((e: any) => upsertEdge(g, str(e.from), str(e.to), str(e.label),
    (e.status as JobStepStatus) || 'pending'));
  g.console = (raw.console || []).map((c: any) => ({ kind: c.kind === 'err' ? 'err' : c.kind === 'call' ? 'call' : 'ok',
    step: num(c.step), phase: str(c.phase), text: str(c.text) }));
  g.phases = (raw.phases || []).map((p: any) => ({ step: num(p.step), phase: str(p.phase),
    title: str(p.title), relation: str(p.relation) }));
  g.ir = raw.ir || null;
  g.candidates = raw.candidates || null;
  g.spec = raw.spec || null;
  g.echartsOption = raw.echarts_option || raw.echartsOption || null;
  g.verify = raw.verify || null;
  g.final = raw.final || null;
  g.lastSeq = num(raw.last_seq) ?? 0;
  return g;
}

/** 校验点 → 卡片副标题用的一句话（悬浮窗里逐项显示结论）。 */
export const checkTitle = (c: ThinkVerify['checks'][number]): string =>
  `${c.passed ? '✓' : '✗'} ${c.name}`;
