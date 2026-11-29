/**
 * 我的PS —— 工具指针逻辑。
 * 所有指针状态保存在模块级 drag 对象与 store 的 ui/live 中,避免闭包过期。
 */
import type { Pt } from './store';
import type { ShapeSpec } from './render';
import {
  getDoc, activeLayer, ui, live, toolOpts, makeCanvas, ctx2d, cloneCanvas,
  bump, bumpView, pushHistory, notify, setSelection, deselect, addLayer, addPath,
  hexToRgb, syncHsvFromColor, setScrollHooks,
} from './store';
import {
  floodFill, commitProcessed, gradientBuffer, docToLayerBuffer,
  shapeCanvas, polygonCanvas, textCanvas, sampleColor,
} from './render';

export interface PointerInfo {
  altKey: boolean;
  shiftKey: boolean;
  clientX: number;
  clientY: number;
}

let scrollEl: HTMLDivElement | null = null;
let canvasEl: HTMLCanvasElement | null = null;
let savedScroll: Pt | null = null;

export function setViewRefs(scroll: HTMLDivElement | null, canvas: HTMLCanvasElement | null): void {
  // 卸载时记住平移位置,路由切换返回后恢复
  if (!scroll && scrollEl) savedScroll = { x: scrollEl.scrollLeft, y: scrollEl.scrollTop };
  scrollEl = scroll;
  canvasEl = canvas;
  const el = scroll;
  setScrollHooks(
    el ? () => ({ x: el.scrollLeft, y: el.scrollTop }) : null,
    el ? (x, y) => { el.scrollLeft = x; el.scrollTop = y; } : null,
  );
  if (el && savedScroll) {
    const s = savedScroll;
    savedScroll = null;
    requestAnimationFrame(() => { el.scrollLeft = s.x; el.scrollTop = s.y; });
  }
}
export function getScrollEl(): HTMLDivElement | null { return scrollEl; }

type DragKind = 'move' | 'marquee' | 'brush' | 'gradient' | 'shape' | 'hand';
const drag: {
  kind: DragKind | null;
  start: Pt;
  last: Pt;
  startClient: Pt;
  scrollStart: Pt;
  baseOffset: Pt;
} = {
  kind: null,
  start: { x: 0, y: 0 },
  last: { x: 0, y: 0 },
  startClient: { x: 0, y: 0 },
  scrollStart: { x: 0, y: 0 },
  baseOffset: { x: 0, y: 0 },
};

export function isDragging(): boolean { return drag.kind !== null; }

/* ---------------- 几何辅助 ---------------- */
function normRect(a: Pt, b: Pt, shift: boolean): { x: number; y: number; w: number; h: number } {
  let dx = b.x - a.x, dy = b.y - a.y;
  if (shift) {
    const m = Math.max(Math.abs(dx), Math.abs(dy));
    dx = (dx < 0 ? -1 : 1) * m;
    dy = (dy < 0 ? -1 : 1) * m;
  }
  return { x: Math.min(a.x, a.x + dx), y: Math.min(a.y, a.y + dy), w: Math.abs(dx), h: Math.abs(dy) };
}

function snapLine(a: Pt, b: Pt, shift: boolean): Pt {
  if (!shift) return b;
  const dx = b.x - a.x, dy = b.y - a.y;
  const len = Math.hypot(dx, dy);
  const ang = Math.round(Math.atan2(dy, dx) / (Math.PI / 4)) * (Math.PI / 4);
  return { x: a.x + Math.cos(ang) * len, y: a.y + Math.sin(ang) * len };
}

function shapeSpecFromDrag(end: Pt, shift: boolean): ShapeSpec {
  if (toolOpts.shapeKind === 'line') {
    const p = snapLine(drag.start, end, shift);
    return { kind: 'line', x0: drag.start.x, y0: drag.start.y, x1: p.x, y1: p.y };
  }
  const r = normRect(drag.start, end, shift);
  return { kind: toolOpts.shapeKind, ...r };
}

/* ---------------- 画笔_stamp ---------------- */
function stamp(pt: Pt): void {
  if (!live.stroke) return;
  const erase = live.stroke.erase;
  const size = erase ? toolOpts.eraserSize : toolOpts.brushSize;
  const hardness = (erase ? toolOpts.eraserHardness : toolOpts.brushHardness) / 100;
  const ctx = ctx2d(live.stroke.canvas);
  const r = Math.max(0.5, size / 2);
  const { r: cr, g: cg, b: cb } = hexToRgb(erase ? '#000000' : getDoc().fg);
  const base = `${cr},${cg},${cb}`;
  const grad = ctx.createRadialGradient(pt.x, pt.y, 0, pt.x, pt.y, r);
  grad.addColorStop(0, `rgba(${base},1)`);
  grad.addColorStop(Math.min(0.99, hardness), `rgba(${base},1)`);
  grad.addColorStop(1, `rgba(${base},0)`);
  ctx.fillStyle = grad;
  ctx.beginPath();
  ctx.arc(pt.x, pt.y, r, 0, Math.PI * 2);
  ctx.fill();
}

function stampLine(a: Pt, b: Pt): void {
  const size = live.stroke?.erase ? toolOpts.eraserSize : toolOpts.brushSize;
  const dist = Math.hypot(b.x - a.x, b.y - a.y);
  const step = Math.max(1, size / 4);
  const n = Math.max(1, Math.ceil(dist / step));
  for (let i = 1; i <= n; i++) {
    stamp({ x: a.x + ((b.x - a.x) * i) / n, y: a.y + ((b.y - a.y) * i) / n });
  }
}

/* ---------------- 指针入口 ---------------- */
export function pointerDown(pt: Pt, ev: PointerInfo): void {
  const d = getDoc();
  drag.start = pt;
  drag.last = pt;
  drag.startClient = { x: ev.clientX, y: ev.clientY };
  switch (ui.tool) {
    case 'move': {
      const l = activeLayer();
      if (!l) { notify('没有当前图层'); return; }
      drag.kind = 'move';
      drag.baseOffset = { x: l.ox, y: l.oy };
      ui.moveDelta = { dx: 0, dy: 0 };
      bumpView();
      break;
    }
    case 'marquee':
      drag.kind = 'marquee';
      ui.dragShape = { kind: toolOpts.marqueeShape, x: pt.x, y: pt.y, w: 0, h: 0 };
      bumpView();
      break;
    case 'brush':
    case 'eraser': {
      const l = activeLayer();
      if (!l) { notify('没有当前图层'); return; }
      const erase = ui.tool === 'eraser';
      live.stroke = {
        canvas: makeCanvas(d.width, d.height),
        opacity: (erase ? toolOpts.eraserOpacity : toolOpts.brushOpacity) / 100,
        erase,
      };
      drag.kind = 'brush';
      stamp(pt);
      bumpView();
      break;
    }
    case 'bucket': {
      const l = activeLayer();
      if (!l) { notify('没有当前图层'); return; }
      const processed = floodFill(l.canvas, pt.x - l.ox, pt.y - l.oy, toolOpts.tolerance, d.fg);
      commitProcessed('油漆桶', processed);
      break;
    }
    case 'gradient':
      drag.kind = 'gradient';
      live.overlay = gradientBuffer(pt, pt, d.fg, d.bg);
      bumpView();
      break;
    case 'text':
      if (ui.textDraft) commitText();
      ui.textDraft = { x: pt.x, y: pt.y, value: '' };
      bumpView();
      break;
    case 'shape':
      drag.kind = 'shape';
      live.overlay = makeCanvas(d.width, d.height);
      bumpView();
      break;
    case 'pen':
      ui.penPoints = [...ui.penPoints, pt];
      bumpView();
      break;
    case 'eyedropper': {
      const hex = sampleColor(pt.x, pt.y);
      if (!hex) { notify('取色位置超出画布'); return; }
      if (ev.altKey) d.bg = hex; else d.fg = hex;
      syncHsvFromColor();
      bump();
      notify(`已吸取颜色 ${hex}${ev.altKey ? '（背景色）' : '（前景色）'}`);
      break;
    }
    case 'hand':
      drag.kind = 'hand';
      if (scrollEl) drag.scrollStart = { x: scrollEl.scrollLeft, y: scrollEl.scrollTop };
      break;
    case 'zoom': {
      const old = d.zoom;
      const out = ev.altKey || toolOpts.zoomMode === 'out';
      const next = Math.max(0.1, Math.min(8, old * (out ? 0.8 : 1.25)));
      d.zoom = next;
      bumpView();
      const dx = pt.x * (next - old), dy = pt.y * (next - old);
      requestAnimationFrame(() => {
        if (scrollEl) { scrollEl.scrollLeft += dx; scrollEl.scrollTop += dy; }
      });
      break;
    }
  }
}

export function pointerMove(pt: Pt, ev: PointerInfo): void {
  const d = getDoc();
  if (ui.tool === 'pen' && ui.penPoints.length > 0) {
    ui.penCursor = pt;
    bumpView();
  }
  if (!drag.kind) return;
  switch (drag.kind) {
    case 'move':
      ui.moveDelta = { dx: pt.x - drag.start.x, dy: pt.y - drag.start.y };
      bumpView();
      break;
    case 'marquee': {
      const r = normRect(drag.start, pt, ev.shiftKey);
      ui.dragShape = { kind: toolOpts.marqueeShape, ...r };
      bumpView();
      break;
    }
    case 'brush':
      stampLine(drag.last, pt);
      drag.last = pt;
      bumpView();
      break;
    case 'gradient': {
      const end = snapLine(drag.start, pt, ev.shiftKey);
      live.overlay = gradientBuffer(drag.start, end, d.fg, d.bg);
      bumpView();
      break;
    }
    case 'shape': {
      const spec = shapeSpecFromDrag(pt, ev.shiftKey);
      live.overlay = shapeCanvas(spec, toolOpts.shapeMode, d.fg, d.fg, toolOpts.strokeWidth);
      bumpView();
      break;
    }
    case 'hand':
      if (scrollEl) {
        scrollEl.scrollLeft = drag.scrollStart.x - (ev.clientX - drag.startClient.x);
        scrollEl.scrollTop = drag.scrollStart.y - (ev.clientY - drag.startClient.y);
      }
      break;
  }
}

export function pointerUp(pt: Pt, ev: PointerInfo): void {
  const d = getDoc();
  const kind = drag.kind;
  drag.kind = null;
  if (!kind) return;
  switch (kind) {
    case 'move': {
      const l = activeLayer();
      const md = ui.moveDelta;
      ui.moveDelta = null;
      if (l && md && (md.dx !== 0 || md.dy !== 0)) {
        l.ox = drag.baseOffset.x + md.dx;
        l.oy = drag.baseOffset.y + md.dy;
        pushHistory('移动图层');
      } else bumpView();
      break;
    }
    case 'marquee': {
      const s = ui.dragShape;
      ui.dragShape = null;
      if (!s || s.kind === 'path' || (s.w < 2 && s.h < 2)) deselect();
      else setSelection(s, true, '建立选区');
      break;
    }
    case 'brush': {
      const l = activeLayer();
      const stroke = live.stroke;
      live.stroke = null;
      if (!l || !stroke) { bumpView(); break; }
      if (d.selection) {
        const sc = ctx2d(stroke.canvas);
        sc.globalCompositeOperation = 'destination-in';
        sc.drawImage(d.selection, 0, 0);
      }
      const out = cloneCanvas(l.canvas);
      const c = ctx2d(out);
      c.save();
      c.globalAlpha = stroke.opacity;
      c.globalCompositeOperation = stroke.erase ? 'destination-out' : 'source-over';
      c.drawImage(stroke.canvas, -l.ox, -l.oy);
      c.restore();
      l.canvas = out;
      pushHistory(stroke.erase ? '橡皮擦' : '画笔');
      break;
    }
    case 'gradient': {
      const l = activeLayer();
      live.overlay = null;
      if (!l) { bumpView(); break; }
      const end = snapLine(drag.start, pt, ev.shiftKey);
      if (Math.hypot(end.x - drag.start.x, end.y - drag.start.y) < 2) { bumpView(); break; }
      const buf = gradientBuffer(drag.start, end, d.fg, d.bg);
      commitProcessed('渐变填充', docToLayerBuffer(l, buf));
      break;
    }
    case 'shape': {
      live.overlay = null;
      const spec = shapeSpecFromDrag(pt, ev.shiftKey);
      const tiny = spec.kind === 'line'
        ? Math.hypot(spec.x1 - spec.x0, spec.y1 - spec.y0) < 2
        : spec.w < 2 && spec.h < 2;
      if (tiny) { bumpView(); break; }
      const canvas = shapeCanvas(spec, toolOpts.shapeMode, d.fg, d.fg, toolOpts.strokeWidth);
      const names = { rect: '矩形', ellipse: '椭圆', line: '直线' } as const;
      addLayer(names[spec.kind], canvas);
      pushHistory('形状');
      break;
    }
    case 'hand':
      bumpView();
      break;
  }
}

/* ---------------- 钢笔 / 文字 ---------------- */
export function closePen(): void {
  const pts = ui.penPoints;
  ui.penPoints = [];
  ui.penCursor = null;
  if (pts.length < 3) {
    if (pts.length > 0) notify('至少需要 3 个锚点才能闭合路径');
    bumpView();
    return;
  }
  const d = getDoc();
  addLayer('钢笔形状', polygonCanvas(pts, d.fg));
  addPath(pts, true);
  pushHistory('钢笔路径');
  notify('路径已闭合，生成形状图层');
}

export function cancelPen(): void {
  ui.penPoints = [];
  ui.penCursor = null;
  bumpView();
}

export function commitText(): void {
  const draft = ui.textDraft;
  ui.textDraft = null;
  if (!draft || !draft.value.trim()) { bumpView(); return; }
  const canvas = textCanvas(
    draft.value, draft.x, draft.y,
    toolOpts.textSize, toolOpts.textFamily, toolOpts.textBold, toolOpts.textColor,
  );
  addLayer(draft.value.slice(0, 12) || '文字', canvas);
  pushHistory('文字');
}

export function cancelText(): void {
  ui.textDraft = null;
  bumpView();
}

/** 供视图菜单使用:以滚动容器中心为基准缩放 */
export function zoomBy(factor: number): void {
  const d = getDoc();
  const old = d.zoom;
  const next = Math.max(0.1, Math.min(8, old * factor));
  d.zoom = next;
  bumpView();
  if (scrollEl && canvasEl) {
    const el = scrollEl;
    const cx = scrollEl.clientWidth / 2, cy = scrollEl.clientHeight / 2;
    const rect = canvasEl.getBoundingClientRect();
    const srect = scrollEl.getBoundingClientRect();
    const px = cx - (rect.left - srect.left), py = cy - (rect.top - srect.top);
    const dx = (px / old) * (next - old), dy = (py / old) * (next - old);
    requestAnimationFrame(() => {
      el.scrollLeft += dx;
      el.scrollTop += dy;
    });
  }
}