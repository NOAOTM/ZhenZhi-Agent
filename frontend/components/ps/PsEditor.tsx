'use client';
/**
 * 我的PS —— 主编辑器:菜单栏 / 选项栏 / 工具条 / 画布区 / 浮动面板 / 右 dock / 状态栏。
 */
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { PointerEvent as RPointerEvent, ReactNode } from 'react';
import './ps.css';
import {
  getDoc, getVersion, subscribe, initStore, ui, toolOpts, bumpView,
  undo, redo, saveProject, deselect, selectAll, swapColors, defaultColors,
  closeDialog, openDialog, setZoom,
} from './store';
import type { ToolId } from './store';
import { drawDisplay, drawAnts, clearContent } from './render';
import {
  setViewRefs, pointerDown, pointerMove, pointerUp, closePen,
  cancelPen, cancelText, commitText, zoomBy,
} from './tools';
import MenuBar from './menus';
import Dialogs from './dialogs';
import {
  LayersPanel, PathsPanel, HistoryPanel, ColorPanel, AdjustPanel, ChannelsPanel,
} from './panels';

/* ---------------- 工具条 ---------------- */
interface ToolDef { id: ToolId; key: string; label: string; icon: ReactNode }
const TOOLS: ToolDef[] = [
  {
    id: 'move', key: 'V', label: '移动',
    icon: <path d="M8 1v14M1 8h14M8 1l-2 2M8 1l2 2M8 15l-2-2M8 15l2-2M1 8l2-2M1 8l2 2M15 8l-2-2M15 8l-2 2" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'marquee', key: 'M', label: '选框',
    icon: <rect x="2.5" y="2.5" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.2" strokeDasharray="3 2" />,
  },
  {
    id: 'brush', key: 'B', label: '画笔',
    icon: <path d="M13 2l1 1-7 8-2 1 1-2zM4 12c-1 0-2 1-2 2h3c0-1 0-2-1-2z" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'eraser', key: 'E', label: '橡皮',
    icon: <path d="M9 3l4 4-6 6H4l-1-1zM3 13h10" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'bucket', key: 'G', label: '油漆桶',
    icon: <path d="M8 2l5 5-6 6-5-5zM13.5 10c.8 1.2.8 2.6-.2 2.6s-1-1.4.2-2.6z" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'gradient', key: '', label: '渐变',
    icon: <><rect x="2" y="4" width="12" height="8" fill="none" stroke="currentColor" strokeWidth="1.2" /><rect x="2" y="4" width="6" height="8" fill="currentColor" opacity="0.55" /></>,
  },
  {
    id: 'text', key: 'T', label: '文字',
    icon: <path d="M4 3h8M8 3v10M6 13h4" fill="none" stroke="currentColor" strokeWidth="1.4" />,
  },
  {
    id: 'shape', key: '', label: '形状',
    icon: <><rect x="2" y="2.5" width="8" height="8" fill="none" stroke="currentColor" strokeWidth="1.2" /><circle cx="11" cy="11" r="3.5" fill="none" stroke="currentColor" strokeWidth="1.2" /></>,
  },
  {
    id: 'pen', key: 'P', label: '钢笔',
    icon: <path d="M8 2l3 5-3 7-3-7zM8 6.5v1" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'eyedropper', key: 'I', label: '吸管',
    icon: <path d="M11 2l3 3-2 2-3-3zM9 4l-6 6-1 3 3-1 6-6" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'hand', key: 'H', label: '抓手',
    icon: <path d="M5 8V4.5a1 1 0 012 0V8V3.5a1 1 0 012 0V8V4.5a1 1 0 012 0V9c0 3-2 5-4.5 5S4 12 4 10V8a1 1 0 011 0z" fill="none" stroke="currentColor" strokeWidth="1.2" />,
  },
  {
    id: 'zoom', key: 'Z', label: '缩放',
    icon: <><circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M10.5 10.5L14 14M5 7h4M7 5v4" fill="none" stroke="currentColor" strokeWidth="1.2" /></>,
  },
];

function ToolStrip(): JSX.Element {
  return (
    <div className="ps-toolbar">
      {TOOLS.map((t) => (
        <button
          type="button"
          key={t.id}
          className={`ps-tool${ui.tool === t.id ? ' on' : ''}`}
          title={t.key ? `${t.label} (${t.key})` : t.label}
          onClick={() => { ui.tool = t.id; bumpView(); }}
        >
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">{t.icon}</svg>
        </button>
      ))}
      <div className="ps-toolbar-colors">
        <span className="ps-mini-fg" style={{ background: getDoc().fg }} title="前景色" />
        <span className="ps-mini-bg" style={{ background: getDoc().bg }} title="背景色" />
      </div>
    </div>
  );
}

/* ---------------- 选项栏 ---------------- */
function OptNum({ label, value, min, max, onChange }: {
  label: string; value: number; min: number; max: number; onChange: (v: number) => void;
}): JSX.Element {
  return (
    <label className="ps-opt">
      <span>{label}</span>
      <input
        type="number"
        className="ps-input opt-num"
        min={min}
        max={max}
        value={value}
        onChange={(e) => {
          const v = parseInt(e.target.value, 10);
          if (!Number.isNaN(v)) onChange(Math.max(min, Math.min(max, v)));
        }}
      />
    </label>
  );
}

function OptRange({ label, value, min, max, onChange }: {
  label: string; value: number; min: number; max: number; onChange: (v: number) => void;
}): JSX.Element {
  return (
    <label className="ps-opt">
      <span>{label}</span>
      <input
        type="range"
        className="ps-range opt-range"
        min={min}
        max={max}
        value={value}
        onChange={(e) => onChange(parseInt(e.target.value, 10))}
      />
      <span className="ps-slider-value">{value}</span>
    </label>
  );
}

function OptionsBar(): JSX.Element {
  const d = getDoc();
  const t = ui.tool;
  const set = () => bumpView();
  let body: ReactNode = null;
  if (t === 'move') body = <span className="ps-opt-hint">拖动以移动当前图层</span>;
  else if (t === 'marquee') body = (
    <>
      <span className="ps-opt-label">样式</span>
      <button type="button" className={`ps-btn tiny${toolOpts.marqueeShape === 'rect' ? ' on' : ''}`} onClick={() => { toolOpts.marqueeShape = 'rect'; set(); }}>矩形</button>
      <button type="button" className={`ps-btn tiny${toolOpts.marqueeShape === 'ellipse' ? ' on' : ''}`} onClick={() => { toolOpts.marqueeShape = 'ellipse'; set(); }}>椭圆</button>
      <span className="ps-opt-hint">Shift 约束比例</span>
    </>
  );
  else if (t === 'brush') body = (
    <>
      <OptRange label="大小" value={toolOpts.brushSize} min={1} max={200} onChange={(v) => { toolOpts.brushSize = v; set(); }} />
      <OptRange label="不透明度" value={toolOpts.brushOpacity} min={1} max={100} onChange={(v) => { toolOpts.brushOpacity = v; set(); }} />
      <OptRange label="硬度" value={toolOpts.brushHardness} min={0} max={100} onChange={(v) => { toolOpts.brushHardness = v; set(); }} />
    </>
  );
  else if (t === 'eraser') body = (
    <>
      <OptRange label="大小" value={toolOpts.eraserSize} min={1} max={200} onChange={(v) => { toolOpts.eraserSize = v; set(); }} />
      <OptRange label="不透明度" value={toolOpts.eraserOpacity} min={1} max={100} onChange={(v) => { toolOpts.eraserOpacity = v; set(); }} />
      <OptRange label="硬度" value={toolOpts.eraserHardness} min={0} max={100} onChange={(v) => { toolOpts.eraserHardness = v; set(); }} />
    </>
  );
  else if (t === 'bucket') body = <OptNum label="容差" value={toolOpts.tolerance} min={0} max={255} onChange={(v) => { toolOpts.tolerance = v; set(); }} />;
  else if (t === 'gradient') body = <span className="ps-opt-hint">拖动绘制前景 → 背景线性渐变，Shift 吸附 45°</span>;
  else if (t === 'text') body = (
    <>
      <OptNum label="字号" value={toolOpts.textSize} min={6} max={300} onChange={(v) => { toolOpts.textSize = v; set(); }} />
      <label className="ps-opt">
        <span>字体</span>
        <select className="ps-input" value={toolOpts.textFamily} onChange={(e) => { toolOpts.textFamily = e.target.value; set(); }}>
          <option value="sans-serif">黑体</option>
          <option value="serif">宋体</option>
          <option value="monospace">等宽</option>
          <option value="cursive">手写</option>
        </select>
      </label>
      <label className="ps-opt check">
        <input type="checkbox" checked={toolOpts.textBold} onChange={(e) => { toolOpts.textBold = e.target.checked; set(); }} />
        <span>加粗</span>
      </label>
      <label className="ps-opt">
        <span>颜色</span>
        <input type="color" className="ps-input color" value={toolOpts.textColor} onChange={(e) => { toolOpts.textColor = e.target.value; set(); }} />
      </label>
    </>
  );
  else if (t === 'shape') body = (
    <>
      <label className="ps-opt">
        <span>形状</span>
        <select className="ps-input" value={toolOpts.shapeKind} onChange={(e) => { toolOpts.shapeKind = e.target.value as 'rect' | 'ellipse' | 'line'; set(); }}>
          <option value="rect">矩形</option>
          <option value="ellipse">椭圆</option>
          <option value="line">直线</option>
        </select>
      </label>
      <label className="ps-opt">
        <span>模式</span>
        <select className="ps-input" value={toolOpts.shapeMode} onChange={(e) => { toolOpts.shapeMode = e.target.value as 'fill' | 'stroke'; set(); }}>
          <option value="fill">填充</option>
          <option value="stroke">描边</option>
        </select>
      </label>
      <OptNum label="描边宽度" value={toolOpts.strokeWidth} min={1} max={64} onChange={(v) => { toolOpts.strokeWidth = v; set(); }} />
      <span className="ps-opt-hint">Shift 约束比例</span>
    </>
  );
  else if (t === 'pen') body = <span className="ps-opt-hint">单击添加锚点，Enter 或双击闭合路径，Esc 取消</span>;
  else if (t === 'eyedropper') body = <span className="ps-opt-hint">单击吸取前景色，Alt+单击吸取背景色</span>;
  else if (t === 'hand') body = <span className="ps-opt-hint">拖动以平移画布</span>;
  else if (t === 'zoom') body = (
    <>
      <button type="button" className={`ps-btn tiny${toolOpts.zoomMode === 'in' ? ' on' : ''}`} onClick={() => { toolOpts.zoomMode = 'in'; set(); }}>放大</button>
      <button type="button" className={`ps-btn tiny${toolOpts.zoomMode === 'out' ? ' on' : ''}`} onClick={() => { toolOpts.zoomMode = 'out'; set(); }}>缩小</button>
      <span className="ps-opt-hint">Alt+单击反向</span>
    </>
  );
  return (
    <div className="ps-optionsbar">
      {body}
      <span className="ps-options-zoom">{Math.round(d.zoom * 100)}%</span>
    </div>
  );
}

/* ---------------- 主组件 ---------------- */
export default function PsEditor(): JSX.Element {
  const version = useSyncExternalStore(subscribe, getVersion, getVersion);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const antsRef = useRef<HTMLCanvasElement | null>(null);
  const [cursor, setCursor] = useState<{ x: number; y: number } | null>(null);
  const [mounted, setMounted] = useState(false);
  const d = getDoc();

  useEffect(() => {
    initStore();
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!mounted) return;
    setViewRefs(scrollRef.current, canvasRef.current);
    return () => setViewRefs(null, null);
  }, [mounted]);

  useEffect(() => {
    const c = canvasRef.current;
    if (c) drawDisplay(c, getDoc());
  }, [version, mounted]);

  useEffect(() => {
    const a = antsRef.current;
    if (!a) return;
    drawAnts(a, getDoc(), 0);
    const d = getDoc();
    // 仅在存在选区(含拖拽预览)时运行行军蚁动画循环
    if (!d.selShape && !ui.dragShape) return;
    let raf = 0;
    const loop = (t: number) => {
      const c = antsRef.current;
      if (c) drawAnts(c, getDoc(), Math.floor(t / 60) % 1024);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [version, mounted]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      const mod = e.ctrlKey || e.metaKey;
      if (mod) {
        const k = e.key.toLowerCase();
        if (k === 'z') { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
        else if (k === 'y') { e.preventDefault(); redo(); }
        else if (k === 's') { e.preventDefault(); saveProject(); }
        else if (k === 'n') { e.preventDefault(); openDialog({ type: 'new' }); }
        else if (k === 'a') { e.preventDefault(); selectAll(); }
        else if (k === '0') { e.preventDefault(); setZoom(1); }
        else if (k === '=' || k === '+') { e.preventDefault(); zoomBy(1.25); }
        else if (k === '-') { e.preventDefault(); zoomBy(0.8); }
        return;
      }
      if (e.key === 'Escape') {
        if (ui.dialog) closeDialog();
        else if (ui.textDraft) cancelText();
        else if (ui.penPoints.length > 0) cancelPen();
        else deselect();
        return;
      }
      if (e.key === 'Delete') { clearContent(); return; }
      if (e.key === '+' || e.key === '=') { zoomBy(1.25); return; }
      if (e.key === '-' || e.key === '_') { zoomBy(0.8); return; }
      const k = e.key.toLowerCase();
      const map: Record<string, ToolId> = {
        v: 'move', m: 'marquee', b: 'brush', e: 'eraser', g: 'bucket',
        t: 'text', i: 'eyedropper', h: 'hand', z: 'zoom', p: 'pen',
      };
      if (map[k]) { ui.tool = map[k]; bumpView(); return; }
      if (k === 'd') { defaultColors(); return; }
      if (k === 'x') { swapColors(); return; }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // 服务端与首帧渲染骨架,避免画布文档水合不一致
  if (!mounted) return <div className="ps-root" />;

  const toDoc = (e: RPointerEvent<HTMLCanvasElement>) => {
    const c = canvasRef.current;
    if (!c) return { x: 0, y: 0 };
    const r = c.getBoundingClientRect();
    return { x: (e.clientX - r.left) / d.zoom, y: (e.clientY - r.top) / d.zoom };
  };
  const info = (e: RPointerEvent<HTMLCanvasElement>) => ({
    altKey: e.altKey, shiftKey: e.shiftKey, clientX: e.clientX, clientY: e.clientY,
  });

  const cw = d.width * d.zoom, ch = d.height * d.zoom;
  const draft = ui.textDraft;

  return (
    <div className="ps-root">
      <MenuBar />
      <OptionsBar />
      <div className="ps-main">
        <ToolStrip />
        <div className="ps-canvas-area" ref={scrollRef}>
          <div className="ps-canvas-wrap" style={{ width: cw + 48, height: ch + 48 }}>
            <div className="ps-canvas-holder" style={{ left: 24, top: 24, width: cw, height: ch }}>
              <canvas
                ref={canvasRef}
                className="ps-canvas"
                style={{ width: cw, height: ch }}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  pointerDown(toDoc(e), info(e));
                }}
                onPointerMove={(e) => {
                  const pt = toDoc(e);
                  setCursor({ x: Math.round(pt.x), y: Math.round(pt.y) });
                  pointerMove(pt, info(e));
                }}
                onPointerUp={(e) => pointerUp(toDoc(e), info(e))}
                onPointerLeave={() => setCursor(null)}
                onDoubleClick={() => {
                  if (ui.tool === 'pen') {
                    const pts = ui.penPoints;
                    if (pts.length >= 2) {
                      const a = pts[pts.length - 1], b = pts[pts.length - 2];
                      if (a.x === b.x && a.y === b.y) ui.penPoints = pts.slice(0, -1);
                    }
                    closePen();
                  }
                }}
              />
              <canvas ref={antsRef} className="ps-ants" style={{ width: cw, height: ch }} />
              {draft ? (
                <input
                  className="ps-text-draft"
                  autoFocus
                  placeholder="输入文字，Enter 确认"
                  value={draft.value}
                  style={{
                    left: draft.x * d.zoom,
                    top: draft.y * d.zoom,
                    fontSize: toolOpts.textSize * d.zoom,
                    fontFamily: toolOpts.textFamily,
                    fontWeight: toolOpts.textBold ? 700 : 400,
                    color: toolOpts.textColor,
                  }}
                  onChange={(e) => { draft.value = e.target.value; bumpView(); }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') commitText();
                    else if (e.key === 'Escape') cancelText();
                  }}
                />
              ) : null}
            </div>
          </div>
        </div>
        <div className="ps-dock">
          <ColorPanel />
          <AdjustPanel />
          <ChannelsPanel />
        </div>
        <LayersPanel />
        <PathsPanel />
        <HistoryPanel />
      </div>
      <div className="ps-statusbar">
        <span>{Math.round(d.zoom * 100)}%</span>
        <span>{d.width}×{d.height} 像素</span>
        <span>{cursor ? `x: ${cursor.x}, y: ${cursor.y}` : 'x: —, y: —'}</span>
        <span className="ps-notice">{ui.notice ? ui.notice.text : ''}</span>
      </div>
      <Dialogs />
    </div>
  );
}