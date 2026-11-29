/**
 * 我的PS —— 模块级单例文档存储。
 * 文档模型、历史快照(上限40)、localStorage 防抖持久化(800ms)、通知、UI 状态。
 * 不依赖 React,路由切换后状态依然保留。
 */

export type Pt = { x: number; y: number };

export const BLEND_NAMES = [
  '正常', '正片叠底', '滤色', '叠加', '变暗', '变亮', '颜色减淡', '颜色加深',
  '强光', '柔光', '差值', '排除', '色相', '饱和度', '颜色', '明度',
] as const;
export type BlendName = (typeof BLEND_NAMES)[number];

export type Channel = 'rgb' | 'r' | 'g' | 'b';

export type ToolId =
  | 'move' | 'marquee' | 'brush' | 'eraser' | 'bucket' | 'gradient'
  | 'text' | 'shape' | 'pen' | 'eyedropper' | 'hand' | 'zoom';

export type SelShape =
  | { kind: 'rect' | 'ellipse'; x: number; y: number; w: number; h: number }
  | { kind: 'path'; points: Pt[] };

export interface Layer {
  id: string;
  name: string;
  visible: boolean;
  opacity: number; // 0-100
  blend: BlendName;
  ox: number; // 图层偏移(文档坐标)
  oy: number;
  canvas: HTMLCanvasElement; // 与文档同尺寸,内容位于层坐标原点
}

export interface PathItem {
  id: string;
  name: string;
  points: Pt[];
  closed: boolean;
}

export interface SerLayer {
  id: string;
  name: string;
  visible: boolean;
  opacity: number;
  blend: BlendName;
  ox: number;
  oy: number;
  data: string; // dataURL PNG
}

export interface Snapshot {
  name: string;
  width: number;
  height: number;
  layers: SerLayer[];
  activeLayerId: string | null;
  selection: string | null;
  selShape: SelShape | null;
  paths: PathItem[];
}

export interface Doc {
  width: number;
  height: number;
  layers: Layer[]; // 自底向上
  activeLayerId: string | null;
  selection: HTMLCanvasElement | null; // 白色遮罩(文档坐标)
  selShape: SelShape | null;
  paths: PathItem[];
  activePathId: string | null;
  fg: string;
  bg: string;
  zoom: number;
  channel: Channel;
  showGrid: boolean;
}

export type FilterKind = 'gaussian' | 'usm' | 'emboss' | 'grayscale' | 'invert' | 'sepia' | 'pixelate' | 'noise';
export type AdjustKind = 'brightness' | 'huesat' | 'levels';

export type DialogState =
  | { type: 'new' }
  | { type: 'jpeg' }
  | { type: 'stroke' }
  | { type: 'imageSize' }
  | { type: 'canvasSize' }
  | { type: 'filter'; kind: FilterKind }
  | { type: 'adjust'; kind: AdjustKind }
  | { type: 'help' };

export interface Notice { id: number; text: string }
export interface PanelPos { x: number; y: number }

export interface UiState {
  tool: ToolId;
  dialog: DialogState | null;
  notice: Notice | null;
  panels: { layers: PanelPos; paths: PanelPos; history: PanelPos };
  colorTarget: 'fg' | 'bg';
  hsv: { h: number; s: number; v: number };
  textDraft: { x: number; y: number; value: string } | null;
  penPoints: Pt[];
  penCursor: Pt | null;
  dragShape: SelShape | null; // 选框拖拽预览
  moveDelta: { dx: number; dy: number } | null; // 移动工具实时偏移
}

/* --------- 工具选项(模块级,指针处理器直接读取,避免闭包过期) --------- */
export const toolOpts = {
  marqueeShape: 'rect' as 'rect' | 'ellipse',
  brushSize: 12,
  brushOpacity: 100,
  brushHardness: 80,
  eraserSize: 24,
  eraserOpacity: 100,
  eraserHardness: 80,
  tolerance: 32,
  textSize: 32,
  textFamily: 'sans-serif',
  textBold: false,
  textColor: '#000000',
  shapeKind: 'rect' as 'rect' | 'ellipse' | 'line',
  shapeMode: 'fill' as 'fill' | 'stroke',
  strokeWidth: 4,
  zoomMode: 'in' as 'in' | 'out',
};

/* ---------------- 内部状态 ---------------- */
const STORAGE_KEY = 'keyan-ps-doc';
const HISTORY_CAP = 40;

let initialized = false;
let version = 0;
const listeners = new Set<() => void>();

let doc: Doc = {
  width: 800, height: 600, layers: [], activeLayerId: null,
  selection: null, selShape: null, paths: [], activePathId: null,
  fg: '#000000', bg: '#ffffff', zoom: 1, channel: 'rgb', showGrid: false,
};

export const ui: UiState = {
  tool: 'move',
  dialog: null,
  notice: null,
  panels: { layers: { x: 52, y: 16 }, paths: { x: 52, y: 348 }, history: { x: -1, y: 16 } },
  colorTarget: 'fg',
  hsv: { h: 0, s: 0, v: 0 },
  textDraft: null,
  penPoints: [],
  penCursor: null,
  dragShape: null,
  moveDelta: null,
};

let history: Snapshot[] = [];
let historyIndex = -1;

/** 显示期叠加:画笔笔画缓冲 / 形状与渐变预览 / 滤镜实时预览 */
export const live: {
  stroke: { canvas: HTMLCanvasElement; opacity: number; erase: boolean } | null;
  overlay: HTMLCanvasElement | null;
  preview: { layerId: string; canvas: HTMLCanvasElement } | null;
} = { stroke: null, overlay: null, preview: null };

let persistTimer: ReturnType<typeof setTimeout> | null = null;
let noticeTimer: ReturnType<typeof setTimeout> | null = null;
let noticeSeq = 0;
let restoreToken = 0;

/* ---------------- 订阅 ---------------- */
export function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => { listeners.delete(cb); };
}
export function getVersion(): number { return version; }
export function bump(): void {
  version++;
  listeners.forEach((cb) => cb());
  schedulePersist();
}
/** 仅重绘,不触发持久化(平移/缩放/面板拖动等视图状态) */
export function bumpView(): void {
  version++;
  listeners.forEach((cb) => cb());
}

export function getDoc(): Doc {
  if (!initialized && typeof document !== 'undefined') initSync();
  return doc;
}
export function getHistory(): { steps: Snapshot[]; index: number } {
  return { steps: history, index: historyIndex };
}

/* ---------------- 通知 ---------------- */
export function notify(text: string): void {
  noticeSeq++;
  ui.notice = { id: noticeSeq, text };
  if (noticeTimer) clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { ui.notice = null; bumpView(); }, 4000);
  bumpView();
}

/* ---------------- 画布工具 ---------------- */
export function makeCanvas(w: number, h: number): HTMLCanvasElement {
  const c = document.createElement('canvas');
  c.width = Math.max(1, Math.round(w));
  c.height = Math.max(1, Math.round(h));
  return c;
}
export function ctx2d(c: HTMLCanvasElement): CanvasRenderingContext2D {
  const ctx = c.getContext('2d', { willReadFrequently: true });
  if (!ctx) throw new Error('无法创建 2D 上下文');
  return ctx;
}
export function cloneCanvas(src: HTMLCanvasElement): HTMLCanvasElement {
  const c = makeCanvas(src.width, src.height);
  ctx2d(c).drawImage(src, 0, 0);
  return c;
}
let idSeq = 0;
export function uid(prefix: string): string {
  idSeq++;
  return `${prefix}-${Date.now().toString(36)}-${idSeq}`;
}
export function activeLayer(d: Doc = doc): Layer | null {
  return d.layers.find((l) => l.id === d.activeLayerId) ?? null;
}

/* ---------------- 初始化 / 持久化 ---------------- */
function defaultDoc(): Doc {
  const bg = makeCanvas(800, 600);
  const c = ctx2d(bg);
  c.fillStyle = '#ffffff';
  c.fillRect(0, 0, 800, 600);
  const layer: Layer = { id: uid('layer'), name: '背景', visible: true, opacity: 100, blend: '正常', ox: 0, oy: 0, canvas: bg };
  return {
    width: 800, height: 600, layers: [layer], activeLayerId: layer.id,
    selection: null, selShape: null, paths: [], activePathId: null,
    fg: '#000000', bg: '#ffffff', zoom: 1, channel: 'rgb', showGrid: false,
  };
}

function initSync(): void {
  initialized = true;
  doc = defaultDoc();
  history = [takeSnapshot('新建')];
  historyIndex = 0;
}

let storeStarted = false;
export function initStore(): void {
  if (storeStarted) return;
  storeStarted = true;
  if (!initialized) initSync();
  bumpView();
  void hydrate();
  window.addEventListener('beforeunload', persistNow);
}

export interface PersistShape {
  v: number;
  width: number; height: number;
  layers: SerLayer[];
  activeLayerId: string | null;
  selection: string | null;
  selShape: SelShape | null;
  paths: PathItem[];
  fg: string; bg: string;
  zoom: number;
  showGrid: boolean;
  scroll?: { x: number; y: number };
}

/* 滚动视图钩子:由 tools.setViewRefs 注册,用于持久化/恢复画布平移位置 */
let scrollReader: (() => { x: number; y: number } | null) | null = null;
let scrollWriter: ((x: number, y: number) => void) | null = null;
export function setScrollHooks(
  read: (() => { x: number; y: number } | null) | null,
  write: ((x: number, y: number) => void) | null,
): void {
  scrollReader = read;
  scrollWriter = write;
}

export function serializeDoc(d: Doc = doc): PersistShape {
  return {
    v: 1,
    width: d.width, height: d.height,
    layers: d.layers.map((l) => ({
      id: l.id, name: l.name, visible: l.visible, opacity: l.opacity, blend: l.blend,
      ox: l.ox, oy: l.oy,
      data: l.canvas.toDataURL('image/png'),
    })),
    activeLayerId: d.activeLayerId,
    selection: d.selection ? d.selection.toDataURL('image/png') : null,
    selShape: d.selShape,
    paths: d.paths,
    fg: d.fg, bg: d.bg,
    zoom: d.zoom,
    showGrid: d.showGrid,
    scroll: scrollReader ? scrollReader() ?? undefined : undefined,
  };
}

function schedulePersist(): void {
  if (typeof window === 'undefined' || !initialized) return;
  if (persistTimer) clearTimeout(persistTimer);
  persistTimer = setTimeout(persistNow, 800);
}

export function persistNow(): void {
  if (!initialized || typeof window === 'undefined') return;
  if (persistTimer) { clearTimeout(persistTimer); persistTimer = null; }
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(serializeDoc()));
  } catch {
    notify('存储超出浏览器配额，工程未持久化');
  }
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('图像解码失败'));
    img.src = src;
  });
}

async function layersFromSer(ser: SerLayer[], w: number, h: number): Promise<Layer[]> {
  const out: Layer[] = [];
  for (const s of ser) {
    const canvas = makeCanvas(w, h);
    try {
      const img = await loadImage(s.data);
      ctx2d(canvas).drawImage(img, 0, 0);
    } catch { /* 单层损坏时保留空层 */ }
    out.push({
      id: s.id, name: s.name, visible: s.visible, opacity: s.opacity, blend: s.blend,
      ox: s.ox || 0, oy: s.oy || 0, canvas,
    });
  }
  return out;
}

async function hydrate(): Promise<void> {
  let raw: string | null = null;
  try { raw = window.localStorage.getItem(STORAGE_KEY); } catch { raw = null; }
  if (!raw) return;
  try {
    const p = JSON.parse(raw) as PersistShape;
    if (!p || p.v !== 1 || !Array.isArray(p.layers) || p.layers.length === 0) return;
    const token = ++restoreToken;
    const layers = await layersFromSer(p.layers, p.width, p.height);
    let selection: HTMLCanvasElement | null = null;
    if (p.selection) {
      try {
        const img = await loadImage(p.selection);
        selection = makeCanvas(p.width, p.height);
        ctx2d(selection).drawImage(img, 0, 0);
      } catch { selection = null; }
    }
    if (token !== restoreToken) return;
    doc = {
      width: p.width, height: p.height, layers,
      activeLayerId: layers.some((l) => l.id === p.activeLayerId) ? p.activeLayerId : layers[layers.length - 1].id,
      selection, selShape: p.selShape ?? null,
      paths: Array.isArray(p.paths) ? p.paths : [], activePathId: null,
      fg: p.fg || '#000000', bg: p.bg || '#ffffff',
      zoom: p.zoom || 1, channel: 'rgb', showGrid: !!p.showGrid,
    };
    history = [takeSnapshot('恢复工程')];
    historyIndex = 0;
    syncHsvFromColor();
    notify('已恢复上次编辑的工程');
    bump();
    if (p.scroll && scrollWriter) {
      const s = p.scroll;
      const write = scrollWriter;
      requestAnimationFrame(() => requestAnimationFrame(() => write(s.x, s.y)));
    }
  } catch {
    notify('本地工程数据损坏，已新建文档');
  }
}

/* ---------------- 历史 ---------------- */
export function takeSnapshot(name: string): Snapshot {
  const s = serializeDoc();
  return {
    name, width: s.width, height: s.height, layers: s.layers,
    activeLayerId: s.activeLayerId, selection: s.selection, selShape: s.selShape, paths: s.paths,
  };
}

export function pushHistory(name: string): void {
  history = history.slice(0, historyIndex + 1);
  history.push(takeSnapshot(name));
  if (history.length > HISTORY_CAP) history.shift();
  historyIndex = history.length - 1;
  bump();
}

async function applySnapshot(s: Snapshot, index: number): Promise<void> {
  const token = ++restoreToken;
  const layers = await layersFromSer(s.layers, s.width, s.height);
  let selection: HTMLCanvasElement | null = null;
  if (s.selection) {
    try {
      const img = await loadImage(s.selection);
      selection = makeCanvas(s.width, s.height);
      ctx2d(selection).drawImage(img, 0, 0);
    } catch { selection = null; }
  }
  if (token !== restoreToken) return;
  const keepZoom = doc.zoom;
  doc = {
    ...doc,
    width: s.width, height: s.height, layers,
    activeLayerId: layers.some((l) => l.id === s.activeLayerId) ? s.activeLayerId : (layers[layers.length - 1]?.id ?? null),
    selection, selShape: s.selShape, paths: s.paths,
    zoom: keepZoom,
  };
  historyIndex = index;
  live.stroke = null; live.overlay = null; live.preview = null;
  ui.moveDelta = null; ui.dragShape = null;
  bump();
}

export function jumpHistory(index: number): void {
  if (index < 0 || index >= history.length || index === historyIndex) return;
  void applySnapshot(history[index], index);
}
export function undo(): void {
  if (historyIndex <= 0) { notify('没有可撤销的操作'); return; }
  void applySnapshot(history[historyIndex - 1], historyIndex - 1);
}
export function redo(): void {
  if (historyIndex >= history.length - 1) { notify('没有可重做的操作'); return; }
  void applySnapshot(history[historyIndex + 1], historyIndex + 1);
}

/* ---------------- 文档操作 ---------------- */
export function newDocument(w: number, h: number, background: 'white' | 'transparent' | 'fg'): void {
  const canvas = makeCanvas(w, h);
  if (background !== 'transparent') {
    const c = ctx2d(canvas);
    c.fillStyle = background === 'white' ? '#ffffff' : doc.fg;
    c.fillRect(0, 0, w, h);
  }
  const layer: Layer = { id: uid('layer'), name: '背景', visible: true, opacity: 100, blend: '正常', ox: 0, oy: 0, canvas };
  doc = {
    ...doc, width: w, height: h, layers: [layer], activeLayerId: layer.id,
    selection: null, selShape: null, paths: [], activePathId: null,
    zoom: 1, channel: 'rgb',
  };
  live.stroke = null; live.overlay = null; live.preview = null;
  ui.penPoints = []; ui.textDraft = null; ui.moveDelta = null; ui.dragShape = null;
  history = [takeSnapshot('新建')];
  historyIndex = 0;
  bump();
  notify(`已新建 ${w}×${h} 文档`);
}

export function addLayer(name?: string, canvas?: HTMLCanvasElement): Layer {
  const c = canvas ?? makeCanvas(doc.width, doc.height);
  const layer: Layer = {
    id: uid('layer'), name: name ?? `图层 ${doc.layers.length + 1}`,
    visible: true, opacity: 100, blend: '正常', ox: 0, oy: 0, canvas: c,
  };
  const idx = doc.layers.findIndex((l) => l.id === doc.activeLayerId);
  doc.layers.splice(idx >= 0 ? idx + 1 : doc.layers.length, 0, layer);
  doc.activeLayerId = layer.id;
  return layer;
}

export function duplicateLayer(): void {
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  const copy: Layer = { ...l, id: uid('layer'), name: `${l.name} 副本`, canvas: cloneCanvas(l.canvas) };
  const idx = doc.layers.indexOf(l);
  doc.layers.splice(idx + 1, 0, copy);
  doc.activeLayerId = copy.id;
  pushHistory('复制图层');
}

export function deleteLayer(): void {
  if (doc.layers.length <= 1) { notify('至少保留一个图层'); return; }
  const idx = doc.layers.findIndex((l) => l.id === doc.activeLayerId);
  if (idx < 0) return;
  doc.layers.splice(idx, 1);
  doc.activeLayerId = doc.layers[Math.min(idx, doc.layers.length - 1)].id;
  pushHistory('删除图层');
}

export function moveLayer(dir: 1 | -1): void {
  const idx = doc.layers.findIndex((l) => l.id === doc.activeLayerId);
  const to = idx + dir;
  if (idx < 0 || to < 0 || to >= doc.layers.length) { notify('无法移动图层'); return; }
  const [l] = doc.layers.splice(idx, 1);
  doc.layers.splice(to, 0, l);
  pushHistory(dir === 1 ? '上移图层' : '下移图层');
}

export function mergeDown(): void {
  const idx = doc.layers.findIndex((l) => l.id === doc.activeLayerId);
  if (idx <= 0) { notify('没有可合并的下方图层'); return; }
  const top = doc.layers[idx], below = doc.layers[idx - 1];
  const c = ctx2d(below.canvas);
  c.save();
  c.globalAlpha = top.opacity / 100;
  c.globalCompositeOperation = blendOp(top.blend);
  c.drawImage(top.canvas, top.ox - below.ox, top.oy - below.oy);
  c.restore();
  doc.layers.splice(idx, 1);
  doc.activeLayerId = below.id;
  pushHistory('向下合并');
}

export function flatten(): void {
  const comp = compositeDoc();
  const layer: Layer = { id: uid('layer'), name: '背景', visible: true, opacity: 100, blend: '正常', ox: 0, oy: 0, canvas: comp };
  doc.layers = [layer];
  doc.activeLayerId = layer.id;
  pushHistory('拼合图像');
}

export function blendOp(name: BlendName): GlobalCompositeOperation {
  const map: Record<BlendName, GlobalCompositeOperation> = {
    '正常': 'source-over', '正片叠底': 'multiply', '滤色': 'screen', '叠加': 'overlay',
    '变暗': 'darken', '变亮': 'lighten', '颜色减淡': 'color-dodge', '颜色加深': 'color-burn',
    '强光': 'hard-light', '柔光': 'soft-light', '差值': 'difference', '排除': 'exclusion',
    '色相': 'hue', '饱和度': 'saturation', '颜色': 'color', '明度': 'luminosity',
  };
  return map[name];
}

/** 纯合成(导出/拼合/取色用,不含显示期叠加与通道滤镜) */
export function compositeDoc(d: Doc = doc): HTMLCanvasElement {
  const out = makeCanvas(d.width, d.height);
  const c = ctx2d(out);
  for (const l of d.layers) {
    if (!l.visible) continue;
    c.save();
    c.globalAlpha = l.opacity / 100;
    c.globalCompositeOperation = blendOp(l.blend);
    c.drawImage(l.canvas, l.ox, l.oy);
    c.restore();
  }
  return out;
}

/* ---------------- 选区 ---------------- */
export function traceShape(c: CanvasRenderingContext2D, shape: SelShape): void {
  c.beginPath();
  if (shape.kind === 'rect') {
    c.rect(shape.x, shape.y, shape.w, shape.h);
  } else if (shape.kind === 'ellipse') {
    c.ellipse(shape.x + shape.w / 2, shape.y + shape.h / 2, Math.abs(shape.w / 2), Math.abs(shape.h / 2), 0, 0, Math.PI * 2);
  } else if (shape.kind === 'path') {
    shape.points.forEach((p, i) => { if (i === 0) c.moveTo(p.x, p.y); else c.lineTo(p.x, p.y); });
    c.closePath();
  }
}

export function buildSelectionMask(shape: SelShape): HTMLCanvasElement {
  const mask = makeCanvas(doc.width, doc.height);
  const c = ctx2d(mask);
  c.fillStyle = '#ffffff';
  traceShape(c, shape);
  c.fill();
  return mask;
}

export function setSelection(shape: SelShape | null, push = false, name = '选区'): void {
  doc.selShape = shape;
  doc.selection = shape ? buildSelectionMask(shape) : null;
  if (push) pushHistory(name); else bump();
}

export function deselect(): void {
  if (!doc.selection) return;
  setSelection(null, true, '取消选择');
}

export function selectAll(): void {
  setSelection({ kind: 'rect', x: 0, y: 0, w: doc.width, h: doc.height }, true, '全部选择');
}

/* ---------------- 颜色 ---------------- */
export function hexToRgb(hex: string): { r: number; g: number; b: number } {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return { r: 0, g: 0, b: 0 };
  const n = parseInt(m[1], 16);
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
}
export function rgbToHex(r: number, g: number, b: number): string {
  const cl = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
  return `#${((cl(r) << 16) | (cl(g) << 8) | cl(b)).toString(16).padStart(6, '0')}`;
}
export function rgbToHsv(r: number, g: number, b: number): { h: number; s: number; v: number } {
  const rn = r / 255, gn = g / 255, bn = b / 255;
  const max = Math.max(rn, gn, bn), min = Math.min(rn, gn, bn), d = max - min;
  let h = 0;
  if (d !== 0) {
    if (max === rn) h = ((gn - bn) / d) % 6;
    else if (max === gn) h = (bn - rn) / d + 2;
    else h = (rn - gn) / d + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return { h, s: max === 0 ? 0 : d / max, v: max };
}
export function hsvToRgb(h: number, s: number, v: number): { r: number; g: number; b: number } {
  const c = v * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = v - c;
  let rp = 0, gp = 0, bp = 0;
  if (h < 60) { rp = c; gp = x; } else if (h < 120) { rp = x; gp = c; }
  else if (h < 180) { gp = c; bp = x; } else if (h < 240) { gp = x; bp = c; }
  else if (h < 300) { rp = x; bp = c; } else { rp = c; bp = x; }
  return { r: (rp + m) * 255, g: (gp + m) * 255, b: (bp + m) * 255 };
}

export function targetColor(): string { return ui.colorTarget === 'fg' ? doc.fg : doc.bg; }

export function syncHsvFromColor(): void {
  const { r, g, b } = hexToRgb(targetColor());
  const hsv = rgbToHsv(r, g, b);
  if (hsv.s > 0.001 || hsv.v > 0.001) ui.hsv = hsv;
  else ui.hsv = { ...ui.hsv, s: hsv.s, v: hsv.v };
}

export function setTargetColor(hex: string, keepHue = false): void {
  if (ui.colorTarget === 'fg') doc.fg = hex; else doc.bg = hex;
  if (!keepHue) syncHsvFromColor();
  bump();
}
export function setHsv(h: number, s: number, v: number): void {
  ui.hsv = { h, s, v };
  const { r, g, b } = hsvToRgb(h, s, v);
  const hex = rgbToHex(r, g, b);
  if (ui.colorTarget === 'fg') doc.fg = hex; else doc.bg = hex;
  bump();
}
export function swapColors(): void {
  const t = doc.fg; doc.fg = doc.bg; doc.bg = t;
  syncHsvFromColor();
  bump();
}
export function defaultColors(): void {
  doc.fg = '#000000'; doc.bg = '#ffffff';
  syncHsvFromColor();
  bump();
}

/* ---------------- 视图 ---------------- */
export function setZoom(z: number): void {
  doc.zoom = Math.max(0.1, Math.min(8, z));
  bumpView();
}
export function fitZoom(cw: number, ch: number): void {
  const z = Math.min((cw - 64) / doc.width, (ch - 64) / doc.height);
  doc.zoom = Math.max(0.1, Math.min(8, z));
  bumpView();
}

/* ---------------- 路径 ---------------- */
export function addPath(points: Pt[], closed: boolean, name?: string): PathItem {
  const p: PathItem = { id: uid('path'), name: name ?? `路径 ${doc.paths.length + 1}`, points, closed };
  doc.paths.push(p);
  doc.activePathId = p.id;
  return p;
}
export function deletePath(id: string): void {
  doc.paths = doc.paths.filter((p) => p.id !== id);
  if (doc.activePathId === id) doc.activePathId = doc.paths[doc.paths.length - 1]?.id ?? null;
  pushHistory('删除路径');
}

/* ---------------- 工程文件 ---------------- */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

export function saveProject(): void {
  try {
    const blob = new Blob([JSON.stringify(serializeDoc())], { type: 'application/json' });
    downloadBlob(blob, '我的PS工程.json');
    notify('工程已保存为 JSON 文件');
  } catch {
    notify('保存工程失败');
  }
}

export async function openProject(file: File): Promise<void> {
  try {
    const text = await file.text();
    const p = JSON.parse(text) as PersistShape;
    if (!p || p.v !== 1 || !Array.isArray(p.layers) || p.layers.length === 0) {
      notify('工程文件格式无效');
      return;
    }
    const token = ++restoreToken;
    const layers = await layersFromSer(p.layers, p.width, p.height);
    let selection: HTMLCanvasElement | null = null;
    if (p.selection) {
      try {
        const img = await loadImage(p.selection);
        selection = makeCanvas(p.width, p.height);
        ctx2d(selection).drawImage(img, 0, 0);
      } catch { selection = null; }
    }
    if (token !== restoreToken) return;
    doc = {
      ...doc, width: p.width, height: p.height, layers,
      activeLayerId: layers.some((l) => l.id === p.activeLayerId) ? p.activeLayerId : layers[layers.length - 1].id,
      selection, selShape: p.selShape ?? null,
      paths: Array.isArray(p.paths) ? p.paths : [], activePathId: null,
      fg: p.fg || '#000000', bg: p.bg || '#ffffff',
      zoom: 1, channel: 'rgb', showGrid: !!p.showGrid,
    };
    live.stroke = null; live.overlay = null; live.preview = null;
    ui.penPoints = []; ui.textDraft = null; ui.moveDelta = null; ui.dragShape = null;
    history = [takeSnapshot('打开工程')];
    historyIndex = 0;
    syncHsvFromColor();
    bump();
    notify('工程已打开');
  } catch {
    notify('无法读取工程文件');
  }
}

export async function openImageFile(file: File): Promise<void> {
  try {
    const url = URL.createObjectURL(file);
    const img = await loadImage(url);
    URL.revokeObjectURL(url);
    const canvas = makeCanvas(doc.width, doc.height);
    ctx2d(canvas).drawImage(img, 0, 0);
    const name = file.name.replace(/\.[^.]+$/, '') || '导入图像';
    addLayer(name, canvas);
    pushHistory('打开图像');
    notify(`已导入「${name}」为新图层`);
  } catch {
    notify('无法打开图像文件');
  }
}

export function exportPNG(): void {
  const comp = compositeDoc();
  comp.toBlob((blob) => {
    if (!blob) { notify('导出 PNG 失败'); return; }
    downloadBlob(blob, '我的PS导出.png');
    notify('已导出 PNG');
  }, 'image/png');
}

export function exportJPEG(quality: number): void {
  const comp = compositeDoc();
  const out = makeCanvas(doc.width, doc.height);
  const c = ctx2d(out);
  c.fillStyle = '#ffffff';
  c.fillRect(0, 0, out.width, out.height);
  c.drawImage(comp, 0, 0);
  out.toBlob((blob) => {
    if (!blob) { notify('导出 JPEG 失败'); return; }
    downloadBlob(blob, '我的PS导出.jpg');
    notify('已导出 JPEG');
  }, 'image/jpeg', quality / 100);
}

/* ---------------- 对话框 / 预览 ---------------- */
export function openDialog(d: DialogState): void {
  ui.dialog = d;
  bumpView();
}
export function closeDialog(): void {
  ui.dialog = null;
  live.preview = null;
  bumpView();
}
export function setPreview(layerId: string, canvas: HTMLCanvasElement | null): void {
  live.preview = canvas ? { layerId, canvas } : null;
  bumpView();
}
export function commitPreview(name: string): void {
  const l = activeLayer();
  if (l && live.preview && live.preview.layerId === l.id) {
    l.canvas = live.preview.canvas;
  }
  live.preview = null;
  ui.dialog = null;
  pushHistory(name);
}