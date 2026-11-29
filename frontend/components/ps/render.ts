/**
 * 我的PS —— 渲染与像素处理。
 * 显示合成(混合模式/不透明度/偏移/通道独显/网格)、选区遮罩、
 * 滤镜与调整的实时预览计算、图像变换、填充/描边/清除等像素操作。
 */
import type { Doc, Layer, Pt, SelShape, PathItem, FilterKind, AdjustKind } from './store';
import {
  getDoc, activeLayer, makeCanvas, ctx2d, cloneCanvas, compositeDoc,
  blendOp, traceShape, hexToRgb, rgbToHsv, hsvToRgb, pushHistory, notify, live, ui,
} from './store';

/* ---------------- 显示合成 ---------------- */
export function drawDisplay(canvas: HTMLCanvasElement, d: Doc): void {
  if (canvas.width !== d.width || canvas.height !== d.height) {
    canvas.width = d.width;
    canvas.height = d.height;
  }
  const ctx = ctx2d(canvas);
  ctx.clearRect(0, 0, d.width, d.height);
  for (const l of d.layers) {
    if (!l.visible) continue;
    let src: HTMLCanvasElement = l.canvas;
    if (live.preview && live.preview.layerId === l.id) src = live.preview.canvas;
    if (live.stroke && l.id === d.activeLayerId) {
      const tmp = cloneCanvas(src);
      const tc = ctx2d(tmp);
      tc.save();
      tc.globalAlpha = live.stroke.opacity;
      tc.globalCompositeOperation = live.stroke.erase ? 'destination-out' : 'source-over';
      tc.drawImage(live.stroke.canvas, -l.ox, -l.oy);
      tc.restore();
      src = tmp;
    }
    const md = l.id === d.activeLayerId && ui.moveDelta ? ui.moveDelta : { dx: 0, dy: 0 };
    ctx.save();
    ctx.globalAlpha = l.opacity / 100;
    ctx.globalCompositeOperation = blendOp(l.blend);
    ctx.drawImage(src, l.ox + md.dx, l.oy + md.dy);
    ctx.restore();
  }
  if (live.overlay) ctx.drawImage(live.overlay, 0, 0);
  if (d.channel !== 'rgb') {
    const img = ctx.getImageData(0, 0, d.width, d.height);
    const a = img.data;
    const ci = d.channel === 'r' ? 0 : d.channel === 'g' ? 1 : 2;
    for (let i = 0; i < a.length; i += 4) {
      const v = a[i + ci];
      a[i] = v; a[i + 1] = v; a[i + 2] = v;
    }
    ctx.putImageData(img, 0, 0);
  }
  if (d.showGrid) {
    ctx.save();
    ctx.strokeStyle = 'rgba(73,128,212,0.35)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 50; x < d.width; x += 50) { ctx.moveTo(x + 0.5, 0); ctx.lineTo(x + 0.5, d.height); }
    for (let y = 50; y < d.height; y += 50) { ctx.moveTo(0, y + 0.5); ctx.lineTo(d.width, y + 0.5); }
    ctx.stroke();
    ctx.restore();
  }
}

/** 行军蚁 + 钢笔锚点叠加层,每帧重绘 */
export function drawAnts(canvas: HTMLCanvasElement, d: Doc, tick: number): void {
  if (canvas.width !== d.width || canvas.height !== d.height) {
    canvas.width = d.width;
    canvas.height = d.height;
  }
  const ctx = ctx2d(canvas);
  ctx.clearRect(0, 0, d.width, d.height);
  const shapes: SelShape[] = [];
  if (d.selShape) shapes.push(d.selShape);
  if (ui.dragShape && ui.tool === 'marquee') shapes.push(ui.dragShape);
  for (const s of shapes) {
    ctx.save();
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    traceShape(ctx, s);
    ctx.lineDashOffset = -tick;
    ctx.strokeStyle = '#ffffff';
    ctx.stroke();
    ctx.lineDashOffset = -tick + 4;
    ctx.strokeStyle = '#000000';
    ctx.stroke();
    ctx.restore();
  }
  if (ui.tool === 'pen' && ui.penPoints.length > 0) {
    ctx.save();
    ctx.strokeStyle = '#4980d4';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ui.penPoints.forEach((p, i) => { if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y); });
    if (ui.penCursor) ctx.lineTo(ui.penCursor.x, ui.penCursor.y);
    ctx.stroke();
    ctx.fillStyle = '#ffffff';
    for (const p of ui.penPoints) {
      ctx.fillRect(p.x - 2.5, p.y - 2.5, 5, 5);
      ctx.strokeRect(p.x - 2.5, p.y - 2.5, 5, 5);
    }
    ctx.restore();
  }
}

/* ---------------- 选区遮罩 ---------------- */
/** 将文档坐标遮罩平移到层坐标 */
function maskForLayer(d: Doc, l: Layer): HTMLCanvasElement | null {
  if (!d.selection) return null;
  const m = makeCanvas(l.canvas.width, l.canvas.height);
  ctx2d(m).drawImage(d.selection, -l.ox, -l.oy);
  return m;
}

/** processed 为层坐标处理结果;按选区遮罩合成回原层内容 */
export function applyMasked(l: Layer, processed: HTMLCanvasElement): HTMLCanvasElement {
  const d = getDoc();
  const mask = maskForLayer(d, l);
  if (!mask) return processed;
  const out = cloneCanvas(l.canvas);
  const tmp = cloneCanvas(processed);
  const tc = ctx2d(tmp);
  tc.globalCompositeOperation = 'destination-in';
  tc.drawImage(mask, 0, 0);
  ctx2d(out).drawImage(tmp, 0, 0);
  return out;
}

/** 提交一次受选区约束的像素处理 */
export function commitProcessed(name: string, processed: HTMLCanvasElement): void {
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  l.canvas = applyMasked(l, processed);
  pushHistory(name);
}

/** 不受选区裁剪的提交(描边等跨边界操作) */
export function commitUnmasked(name: string, processed: HTMLCanvasElement): void {
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  const c = ctx2d(l.canvas);
  c.drawImage(processed, 0, 0);
  pushHistory(name);
}

/* ---------------- 填充 / 描边 / 清除 ---------------- */
export function fillSelection(color: string): void {
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  const c = makeCanvas(l.canvas.width, l.canvas.height);
  const ctx = ctx2d(c);
  ctx.fillStyle = color;
  ctx.fillRect(0, 0, c.width, c.height);
  commitProcessed('填充前景', c);
}

export function strokeSelection(width: number, color: string): void {
  const d = getDoc();
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  if (!d.selShape) { notify('请先建立选区'); return; }
  const c = makeCanvas(l.canvas.width, l.canvas.height);
  const ctx = ctx2d(c);
  ctx.save();
  ctx.translate(-l.ox, -l.oy);
  ctx.lineWidth = width;
  ctx.strokeStyle = color;
  traceShape(ctx, d.selShape);
  ctx.stroke();
  ctx.restore();
  commitUnmasked('描边选区', c);
}

export function clearContent(): void {
  const d = getDoc();
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  const mask = maskForLayer(d, l);
  if (mask) {
    const out = cloneCanvas(l.canvas);
    const c = ctx2d(out);
    c.globalCompositeOperation = 'destination-out';
    c.drawImage(mask, 0, 0);
    l.canvas = out;
  } else {
    ctx2d(l.canvas).clearRect(0, 0, l.canvas.width, l.canvas.height);
  }
  pushHistory('清除内容');
}

export function strokePathItem(p: PathItem, width: number, color: string): void {
  const l = activeLayer();
  if (!l) { notify('没有当前图层'); return; }
  const c = makeCanvas(l.canvas.width, l.canvas.height);
  const ctx = ctx2d(c);
  ctx.save();
  ctx.translate(-l.ox, -l.oy);
  ctx.lineWidth = width;
  ctx.strokeStyle = color;
  ctx.lineJoin = 'round';
  ctx.beginPath();
  p.points.forEach((pt, i) => { if (i === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y); });
  if (p.closed) ctx.closePath();
  ctx.stroke();
  ctx.restore();
  commitUnmasked('描边路径', c);
}

/* ---------------- 油漆桶(扫描线洪泛) ---------------- */
export function floodFill(src: HTMLCanvasElement, sx: number, sy: number, tol: number, hex: string): HTMLCanvasElement {
  const w = src.width, h = src.height;
  const out = cloneCanvas(src);
  const ctx = ctx2d(out);
  const img = ctx.getImageData(0, 0, w, h);
  const a = img.data;
  const x0 = Math.round(sx), y0 = Math.round(sy);
  if (x0 < 0 || y0 < 0 || x0 >= w || y0 >= h) return out;
  const i0 = (y0 * w + x0) * 4;
  const tr = a[i0], tg = a[i0 + 1], tb = a[i0 + 2], ta = a[i0 + 3];
  const { r, g, b } = hexToRgb(hex);
  const match = (i: number) =>
    Math.abs(a[i] - tr) <= tol && Math.abs(a[i + 1] - tg) <= tol &&
    Math.abs(a[i + 2] - tb) <= tol && Math.abs(a[i + 3] - ta) <= tol;
  const seen = new Uint8Array(w * h);
  const stack: Array<[number, number]> = [[x0, y0]];
  while (stack.length) {
    const [x, y] = stack.pop() as [number, number];
    let x1 = x;
    while (x1 >= 0 && !seen[y * w + x1] && match((y * w + x1) * 4)) x1--;
    x1++;
    let up = false, down = false;
    for (let xx = x1; xx < w; xx++) {
      const idx = y * w + xx;
      if (seen[idx] || !match(idx * 4)) break;
      seen[idx] = 1;
      const i = idx * 4;
      a[i] = r; a[i + 1] = g; a[i + 2] = b; a[i + 3] = 255;
      if (y > 0) {
        const m = !seen[idx - w] && match((idx - w) * 4);
        if (m && !up) { stack.push([xx, y - 1]); up = true; } else if (!m) up = false;
      }
      if (y < h - 1) {
        const m = !seen[idx + w] && match((idx + w) * 4);
        if (m && !down) { stack.push([xx, y + 1]); down = true; } else if (!m) down = false;
      }
    }
  }
  ctx.putImageData(img, 0, 0);
  return out;
}

/* ---------------- 滤镜 ---------------- */
export interface ParamDef { key: string; label: string; min: number; max: number; step: number; def: number }

export const FILTER_DEFS: Record<FilterKind, ParamDef[]> = {
  gaussian: [{ key: 'radius', label: '半径', min: 0, max: 20, step: 0.5, def: 3 }],
  usm: [
    { key: 'amount', label: '数量', min: 0, max: 200, step: 1, def: 80 },
    { key: 'radius', label: '半径', min: 1, max: 10, step: 0.5, def: 2 },
  ],
  emboss: [{ key: 'strength', label: '强度', min: 1, max: 10, step: 1, def: 2 }],
  grayscale: [],
  invert: [],
  sepia: [{ key: 'mix', label: '强度', min: 0, max: 100, step: 1, def: 80 }],
  pixelate: [{ key: 'size', label: '块大小', min: 2, max: 40, step: 1, def: 8 }],
  noise: [{ key: 'amount', label: '数量', min: 0, max: 100, step: 1, def: 25 }],
};

export const FILTER_NAMES: Record<FilterKind, string> = {
  gaussian: '高斯模糊', usm: 'USM锐化', emboss: '浮雕', grayscale: '灰度',
  invert: '反相', sepia: '怀旧', pixelate: '像素化', noise: '噪声',
};

export const ADJUST_DEFS: Record<AdjustKind, ParamDef[]> = {
  brightness: [
    { key: 'brightness', label: '亮度', min: -100, max: 100, step: 1, def: 0 },
    { key: 'contrast', label: '对比度', min: -100, max: 100, step: 1, def: 0 },
  ],
  huesat: [
    { key: 'hue', label: '色相', min: -180, max: 180, step: 1, def: 0 },
    { key: 'sat', label: '饱和度', min: -100, max: 100, step: 1, def: 0 },
    { key: 'light', label: '明度', min: -100, max: 100, step: 1, def: 0 },
  ],
  levels: [
    { key: 'black', label: '黑场', min: 0, max: 255, step: 1, def: 0 },
    { key: 'white', label: '白场', min: 0, max: 255, step: 1, def: 255 },
    { key: 'gamma', label: '灰度系数', min: 0.1, max: 3, step: 0.05, def: 1 },
  ],
};

export const ADJUST_NAMES: Record<AdjustKind, string> = {
  brightness: '亮度/对比度', huesat: '色相/饱和度', levels: '色阶',
};

function gaussianBlur(src: HTMLCanvasElement, radius: number): HTMLCanvasElement {
  if (radius <= 0) return cloneCanvas(src);
  const w = src.width, h = src.height;
  const out = cloneCanvas(src);
  const ctx = ctx2d(out);
  const img = ctx.getImageData(0, 0, w, h);
  const a = img.data;
  const sigma = Math.max(0.5, radius / 2);
  const r = Math.max(1, Math.ceil(sigma * 3));
  const k: number[] = [];
  let sum = 0;
  for (let i = -r; i <= r; i++) { const v = Math.exp(-(i * i) / (2 * sigma * sigma)); k.push(v); sum += v; }
  for (let i = 0; i < k.length; i++) k[i] /= sum;
  const tmp = new Float32Array(a.length);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      for (let c = 0; c < 4; c++) {
        let acc = 0;
        for (let t = -r; t <= r; t++) {
          const xx = Math.min(w - 1, Math.max(0, x + t));
          acc += k[t + r] * a[(y * w + xx) * 4 + c];
        }
        tmp[(y * w + x) * 4 + c] = acc;
      }
    }
  }
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      for (let c = 0; c < 4; c++) {
        let acc = 0;
        for (let t = -r; t <= r; t++) {
          const yy = Math.min(h - 1, Math.max(0, y + t));
          acc += k[t + r] * tmp[(yy * w + x) * 4 + c];
        }
        a[(y * w + x) * 4 + c] = acc;
      }
    }
  }
  ctx.putImageData(img, 0, 0);
  return out;
}

const clamp255 = (v: number) => (v < 0 ? 0 : v > 255 ? 255 : v);

export function runFilter(kind: FilterKind, p: Record<string, number>, src: HTMLCanvasElement): HTMLCanvasElement {
  const w = src.width, h = src.height;
  if (kind === 'gaussian') return gaussianBlur(src, p.radius ?? 3);
  if (kind === 'pixelate') {
    const size = Math.max(2, Math.round(p.size ?? 8));
    const sw = Math.max(1, Math.round(w / size)), sh = Math.max(1, Math.round(h / size));
    const small = makeCanvas(sw, sh);
    ctx2d(small).drawImage(src, 0, 0, sw, sh);
    const out = makeCanvas(w, h);
    const c = ctx2d(out);
    c.imageSmoothingEnabled = false;
    c.drawImage(small, 0, 0, sw, sh, 0, 0, w, h);
    return out;
  }
  const out = cloneCanvas(src);
  const ctx = ctx2d(out);
  const img = ctx.getImageData(0, 0, w, h);
  const a = img.data;
  if (kind === 'usm') {
    const blurred = ctx2d(gaussianBlur(src, p.radius ?? 2)).getImageData(0, 0, w, h).data;
    const amount = (p.amount ?? 80) / 100;
    for (let i = 0; i < a.length; i += 4) {
      for (let c = 0; c < 3; c++) a[i + c] = clamp255(a[i + c] + amount * (a[i + c] - blurred[i + c]));
    }
  } else if (kind === 'emboss') {
    const s = (p.strength ?? 2) / 2;
    const k = [-s, -s, 0, -s, 0, s, 0, s, s];
    const orig = new Uint8ClampedArray(a);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        for (let c = 0; c < 3; c++) {
          let acc = 0;
          for (let dy = -1; dy <= 1; dy++) {
            for (let dx = -1; dx <= 1; dx++) {
              const xx = Math.min(w - 1, Math.max(0, x + dx));
              const yy = Math.min(h - 1, Math.max(0, y + dy));
              acc += k[(dy + 1) * 3 + (dx + 1)] * orig[(yy * w + xx) * 4 + c];
            }
          }
          a[(y * w + x) * 4 + c] = clamp255(acc + 128);
        }
      }
    }
  } else if (kind === 'grayscale') {
    for (let i = 0; i < a.length; i += 4) {
      const v = 0.299 * a[i] + 0.587 * a[i + 1] + 0.114 * a[i + 2];
      a[i] = v; a[i + 1] = v; a[i + 2] = v;
    }
  } else if (kind === 'invert') {
    for (let i = 0; i < a.length; i += 4) {
      a[i] = 255 - a[i]; a[i + 1] = 255 - a[i + 1]; a[i + 2] = 255 - a[i + 2];
    }
  } else if (kind === 'sepia') {
    const t = (p.mix ?? 80) / 100;
    for (let i = 0; i < a.length; i += 4) {
      const r = a[i], g = a[i + 1], b = a[i + 2];
      a[i] = clamp255(r + t * (0.393 * r + 0.769 * g + 0.189 * b - r));
      a[i + 1] = clamp255(g + t * (0.349 * r + 0.686 * g + 0.168 * b - g));
      a[i + 2] = clamp255(b + t * (0.272 * r + 0.534 * g + 0.131 * b - b));
    }
  } else if (kind === 'noise') {
    const amp = (p.amount ?? 25) * 2.55;
    for (let i = 0; i < a.length; i += 4) {
      const n = (Math.random() * 2 - 1) * amp;
      a[i] = clamp255(a[i] + n); a[i + 1] = clamp255(a[i + 1] + n); a[i + 2] = clamp255(a[i + 2] + n);
    }
  }
  ctx.putImageData(img, 0, 0);
  return out;
}

export function runAdjust(kind: AdjustKind, p: Record<string, number>, src: HTMLCanvasElement): HTMLCanvasElement {
  const w = src.width, h = src.height;
  const out = cloneCanvas(src);
  const ctx = ctx2d(out);
  const img = ctx.getImageData(0, 0, w, h);
  const a = img.data;
  if (kind === 'brightness') {
    const b = (p.brightness ?? 0) * 2.55;
    const c = (p.contrast ?? 0) * 2.55;
    const f = (259 * (c + 255)) / (255 * (259 - c));
    for (let i = 0; i < a.length; i += 4) {
      for (let ch = 0; ch < 3; ch++) a[i + ch] = clamp255(f * (a[i + ch] - 128) + 128 + b);
    }
  } else if (kind === 'huesat') {
    const dh = p.hue ?? 0, ds = (p.sat ?? 0) / 100, dl = (p.light ?? 0) / 100;
    for (let i = 0; i < a.length; i += 4) {
      const hsv = rgbToHsv(a[i], a[i + 1], a[i + 2]);
      let hh = (hsv.h + dh) % 360; if (hh < 0) hh += 360;
      const ss = Math.min(1, Math.max(0, hsv.s * (1 + ds)));
      const vv = Math.min(1, Math.max(0, hsv.v * (1 + dl)));
      const rgb = hsvToRgb(hh, ss, vv);
      a[i] = rgb.r; a[i + 1] = rgb.g; a[i + 2] = rgb.b;
    }
  } else {
    const black = p.black ?? 0, white = Math.max(black + 1, p.white ?? 255);
    const gamma = Math.max(0.1, p.gamma ?? 1);
    const lut = new Uint8ClampedArray(256);
    for (let v = 0; v < 256; v++) {
      const n = Math.min(1, Math.max(0, (v - black) / (white - black)));
      lut[v] = Math.round(255 * Math.pow(n, 1 / gamma));
    }
    for (let i = 0; i < a.length; i += 4) {
      a[i] = lut[a[i]]; a[i + 1] = lut[a[i + 1]]; a[i + 2] = lut[a[i + 2]];
    }
  }
  ctx.putImageData(img, 0, 0);
  return out;
}

/* ---------------- 图像 / 画布大小与变换 ---------------- */
function transformCanvas(src: HTMLCanvasElement, op: 'cw' | 'ccw' | '180' | 'h' | 'v'): HTMLCanvasElement {
  const w = src.width, h = src.height;
  const swap = op === 'cw' || op === 'ccw';
  const out = makeCanvas(swap ? h : w, swap ? w : h);
  const c = ctx2d(out);
  c.save();
  if (op === 'cw') { c.translate(h, 0); c.rotate(Math.PI / 2); }
  else if (op === 'ccw') { c.translate(0, w); c.rotate(-Math.PI / 2); }
  else if (op === '180') { c.translate(w, h); c.rotate(Math.PI); }
  else if (op === 'h') { c.translate(w, 0); c.scale(-1, 1); }
  else { c.translate(0, h); c.scale(1, -1); }
  c.drawImage(src, 0, 0);
  c.restore();
  return out;
}

function transformOffset(ox: number, oy: number, op: 'cw' | 'ccw' | '180' | 'h' | 'v'): Pt {
  if (op === 'cw') return { x: -oy, y: ox };
  if (op === 'ccw') return { x: oy, y: -ox };
  if (op === '180') return { x: -ox, y: -oy };
  if (op === 'h') return { x: -ox, y: oy };
  return { x: ox, y: -oy };
}

function transformPoint(p: Pt, op: 'cw' | 'ccw' | '180' | 'h' | 'v', w: number, h: number): Pt {
  if (op === 'cw') return { x: h - p.y, y: p.x };
  if (op === 'ccw') return { x: p.y, y: w - p.x };
  if (op === '180') return { x: w - p.x, y: h - p.y };
  if (op === 'h') return { x: w - p.x, y: p.y };
  return { x: p.x, y: h - p.y };
}

function transformShape(s: SelShape, op: 'cw' | 'ccw' | '180' | 'h' | 'v', w: number, h: number): SelShape {
  const tp = (p: Pt): Pt => transformPoint(p, op, w, h);
  if (s.kind === 'path') return { kind: 'path', points: s.points.map(tp) };
  const corners = [tp({ x: s.x, y: s.y }), tp({ x: s.x + s.w, y: s.y + s.h })];
  const x = Math.min(corners[0].x, corners[1].x), y = Math.min(corners[0].y, corners[1].y);
  return { kind: s.kind, x, y, w: Math.abs(corners[0].x - corners[1].x), h: Math.abs(corners[0].y - corners[1].y) };
}

export function transformDoc(op: 'cw' | 'ccw' | '180' | 'h' | 'v', name: string): void {
  const d = getDoc();
  const w = d.width, h = d.height;
  const swap = op === 'cw' || op === 'ccw';
  for (const l of d.layers) {
    l.canvas = transformCanvas(l.canvas, op);
    const o = transformOffset(l.ox, l.oy, op);
    l.ox = o.x; l.oy = o.y;
  }
  if (d.selection) d.selection = transformCanvas(d.selection, op);
  if (d.selShape) d.selShape = transformShape(d.selShape, op, w, h);
  d.paths = d.paths.map((p) => ({ ...p, points: p.points.map((pt) => transformPoint(pt, op, w, h)) }));
  d.width = swap ? h : w;
  d.height = swap ? w : h;
  pushHistory(name);
}

export function resizeImage(w: number, h: number): void {
  const d = getDoc();
  const sx = w / d.width, sy = h / d.height;
  for (const l of d.layers) {
    const c = makeCanvas(w, h);
    ctx2d(c).drawImage(l.canvas, 0, 0, w, h);
    l.canvas = c;
    l.ox *= sx; l.oy *= sy;
  }
  if (d.selection) {
    const m = makeCanvas(w, h);
    ctx2d(m).drawImage(d.selection, 0, 0, w, h);
    d.selection = m;
  }
  if (d.selShape) {
    if (d.selShape.kind === 'path') d.selShape = { kind: 'path', points: d.selShape.points.map((p) => ({ x: p.x * sx, y: p.y * sy })) };
    else d.selShape = { ...d.selShape, x: d.selShape.x * sx, y: d.selShape.y * sy, w: d.selShape.w * sx, h: d.selShape.h * sy };
  }
  d.paths = d.paths.map((p) => ({ ...p, points: p.points.map((pt) => ({ x: pt.x * sx, y: pt.y * sy })) }));
  d.width = w; d.height = h;
  pushHistory('图像大小');
}

export function resizeCanvas(w: number, h: number): void {
  const d = getDoc();
  const dx = Math.round((w - d.width) / 2), dy = Math.round((h - d.height) / 2);
  for (const l of d.layers) {
    const c = makeCanvas(w, h);
    ctx2d(c).drawImage(l.canvas, dx, dy);
    l.canvas = c;
    l.ox += dx; l.oy += dy;
  }
  if (d.selection) {
    const m = makeCanvas(w, h);
    ctx2d(m).drawImage(d.selection, dx, dy);
    d.selection = m;
  }
  if (d.selShape) {
    if (d.selShape.kind === 'path') d.selShape = { kind: 'path', points: d.selShape.points.map((p) => ({ x: p.x + dx, y: p.y + dy })) };
    else d.selShape = { ...d.selShape, x: d.selShape.x + dx, y: d.selShape.y + dy };
  }
  d.paths = d.paths.map((p) => ({ ...p, points: p.points.map((pt) => ({ x: pt.x + dx, y: pt.y + dy })) }));
  d.width = w; d.height = h;
  pushHistory('画布大小');
}

/* ---------------- 取色 / 渐变 / 文字 / 形状 ---------------- */
export function sampleColor(x: number, y: number): string | null {
  const d = getDoc();
  const xi = Math.round(x), yi = Math.round(y);
  if (xi < 0 || yi < 0 || xi >= d.width || yi >= d.height) return null;
  const comp = compositeDoc(d);
  const px = ctx2d(comp).getImageData(xi, yi, 1, 1).data;
  const hex = (v: number) => v.toString(16).padStart(2, '0');
  return `#${hex(px[0])}${hex(px[1])}${hex(px[2])}`;
}

/** 文档坐标的前景→背景线性渐变缓冲 */
export function gradientBuffer(p0: Pt, p1: Pt, fg: string, bg: string): HTMLCanvasElement {
  const d = getDoc();
  const c = makeCanvas(d.width, d.height);
  const ctx = ctx2d(c);
  const g = ctx.createLinearGradient(p0.x, p0.y, p1.x, p1.y);
  g.addColorStop(0, fg);
  g.addColorStop(1, bg);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, d.width, d.height);
  return c;
}

export function textCanvas(text: string, x: number, y: number, size: number, family: string, bold: boolean, color: string): HTMLCanvasElement {
  const d = getDoc();
  const c = makeCanvas(d.width, d.height);
  const ctx = ctx2d(c);
  ctx.font = `${bold ? 'bold ' : ''}${size}px ${family}`;
  ctx.fillStyle = color;
  ctx.textBaseline = 'alphabetic';
  ctx.fillText(text, x, y + size);
  return c;
}

export type ShapeSpec =
  | { kind: 'rect' | 'ellipse'; x: number; y: number; w: number; h: number }
  | { kind: 'line'; x0: number; y0: number; x1: number; y1: number };

export function shapeCanvas(spec: ShapeSpec, mode: 'fill' | 'stroke', fill: string, strokeColor: string, width: number): HTMLCanvasElement {
  const d = getDoc();
  const c = makeCanvas(d.width, d.height);
  const ctx = ctx2d(c);
  ctx.beginPath();
  if (spec.kind === 'line') {
    ctx.moveTo(spec.x0, spec.y0);
    ctx.lineTo(spec.x1, spec.y1);
  } else if (spec.kind === 'rect') {
    ctx.rect(spec.x, spec.y, spec.w, spec.h);
  } else {
    ctx.ellipse(spec.x + spec.w / 2, spec.y + spec.h / 2, Math.abs(spec.w / 2), Math.abs(spec.h / 2), 0, 0, Math.PI * 2);
  }
  if (mode === 'fill' && spec.kind !== 'line') {
    ctx.fillStyle = fill;
    ctx.fill();
  } else {
    ctx.lineWidth = width;
    ctx.strokeStyle = strokeColor;
    ctx.stroke();
  }
  return c;
}

export function polygonCanvas(points: Pt[], color: string): HTMLCanvasElement {
  const d = getDoc();
  const c = makeCanvas(d.width, d.height);
  const ctx = ctx2d(c);
  ctx.beginPath();
  points.forEach((p, i) => { if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y); });
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
  return c;
}

/** 文档坐标缓冲 → 层坐标处理结果 */
export function docToLayerBuffer(l: Layer, buf: HTMLCanvasElement): HTMLCanvasElement {
  const c = makeCanvas(l.canvas.width, l.canvas.height);
  ctx2d(c).drawImage(buf, -l.ox, -l.oy);
  return c;
}