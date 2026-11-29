'use client';
/**
 * 我的PS —— 面板:浮动(图层/路径/历史记录,标题栏可拖拽)与右侧停靠(颜色/调整/通道)。
 */
import { useEffect, useRef, useState } from 'react';
import type { ReactNode, PointerEvent as RPointerEvent } from 'react';
import {
  getDoc, getVersion, activeLayer, ui, toolOpts, BLEND_NAMES, compositeDoc,
  bump, bumpView, pushHistory, addLayer, duplicateLayer, deleteLayer, moveLayer,
  jumpHistory, getHistory, setSelection, deletePath,
  hexToRgb, rgbToHex, hsvToRgb, targetColor, setTargetColor, setHsv,
  syncHsvFromColor, swapColors, defaultColors, openDialog,
} from './store';
import type { BlendName, Channel, Layer, PathItem } from './store';
import { strokePathItem } from './render';

/* ---------------- 浮动面板外壳 ---------------- */
function FloatingPanel({ id, title, children }: {
  id: 'layers' | 'paths' | 'history';
  title: string;
  children: ReactNode;
}): JSX.Element {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ px: number; py: number; ox: number; oy: number } | null>(null);
  const pos = ui.panels[id];
  const onDown = (e: RPointerEvent<HTMLDivElement>) => {
    const root = rootRef.current;
    if (!root) return;
    const parent = root.offsetParent as HTMLElement | null;
    if (!parent) return;
    const r = root.getBoundingClientRect();
    const pr = parent.getBoundingClientRect();
    dragRef.current = { px: e.clientX, py: e.clientY, ox: r.left - pr.left, oy: r.top - pr.top };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onMove = (e: RPointerEvent<HTMLDivElement>) => {
    const dr = dragRef.current;
    const root = rootRef.current;
    if (!dr || !root) return;
    const parent = root.offsetParent as HTMLElement | null;
    const maxX = parent ? parent.clientWidth - 80 : 4000;
    const maxY = parent ? parent.clientHeight - 40 : 4000;
    ui.panels[id] = {
      x: Math.max(0, Math.min(maxX, dr.ox + e.clientX - dr.px)),
      y: Math.max(0, Math.min(maxY, dr.oy + e.clientY - dr.py)),
    };
    bumpView();
  };
  const onUp = () => { dragRef.current = null; };
  const style = pos.x < 0
    ? { right: 256, top: pos.y }
    : { left: pos.x, top: pos.y };
  return (
    <div className={`ps-float ps-float-${id}`} ref={rootRef} style={style}>
      <div className="ps-float-head" onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp}>
        <span>{title}</span>
        <span className="ps-float-grip">⋮⋮</span>
      </div>
      <div className="ps-float-body">{children}</div>
    </div>
  );
}

/* ---------------- 图层 ---------------- */
function LayerThumb({ layer }: { layer: Layer }): JSX.Element {
  const ref = useRef<HTMLCanvasElement | null>(null);
  const v = getVersion();
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, c.width, c.height);
    const s = Math.min(c.width / layer.canvas.width, c.height / layer.canvas.height);
    const w = layer.canvas.width * s, h = layer.canvas.height * s;
    ctx.drawImage(layer.canvas, (c.width - w) / 2, (c.height - h) / 2, w, h);
  }, [v, layer.canvas, layer.id]);
  return <canvas ref={ref} width={36} height={26} className="ps-layer-thumb" />;
}

function EyeIcon({ on }: { on: boolean }): JSX.Element {
  return on ? (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
      <path d="M8 3C4 3 1.5 8 1.5 8S4 13 8 13s6.5-5 6.5-5S12 3 8 3z" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <circle cx="8" cy="8" r="2.2" fill="currentColor" />
    </svg>
  ) : (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
      <path d="M2 2l12 12M8 3C4 3 1.5 8 1.5 8S4 13 8 13s6.5-5 6.5-5S12 3 8 3z" fill="none" stroke="currentColor" strokeWidth="1.2" />
    </svg>
  );
}

export function LayersPanel(): JSX.Element {
  const d = getDoc();
  const act = activeLayer();
  const [editId, setEditId] = useState<string | null>(null);
  const [editVal, setEditVal] = useState('');
  const opStart = useRef(100);
  const commitRename = (l: Layer) => {
    const name = editVal.trim();
    if (name && name !== l.name) {
      l.name = name;
      pushHistory('重命名图层');
    }
    setEditId(null);
  };
  const commitOpacity = (l: Layer) => {
    if (l.opacity !== opStart.current) pushHistory('不透明度');
  };
  return (
    <FloatingPanel id="layers" title="图层">
      <div className="ps-layer-controls">
        <select
          className="ps-input ps-blend"
          value={act ? act.blend : '正常'}
          disabled={!act}
          onChange={(e) => {
            if (!act) return;
            act.blend = e.target.value as BlendName;
            pushHistory('混合模式');
          }}
        >
          {BLEND_NAMES.map((b) => <option key={b} value={b}>{b}</option>)}
        </select>
        <div className="ps-opacity-row">
          <span>不透明度</span>
          <input
            type="range"
            className="ps-range"
            min={0}
            max={100}
            value={act ? act.opacity : 100}
            disabled={!act}
            onPointerDown={() => { if (act) opStart.current = act.opacity; }}
            onChange={(e) => {
              if (!act) return;
              act.opacity = parseInt(e.target.value, 10);
              bump();
            }}
            onPointerUp={() => { if (act) commitOpacity(act); }}
            onKeyUp={(e) => { if (act && e.key.startsWith('Arrow')) commitOpacity(act); }}
          />
          <span className="ps-slider-value">{act ? act.opacity : 100}%</span>
        </div>
      </div>
      <div className="ps-layer-list">
        {[...d.layers].reverse().map((l) => (
          <div
            key={l.id}
            className={`ps-layer-row${l.id === d.activeLayerId ? ' on' : ''}`}
            onClick={() => { d.activeLayerId = l.id; bumpView(); }}
          >
            <button
              type="button"
              className="ps-icon-btn"
              title={l.visible ? '隐藏图层' : '显示图层'}
              onClick={(e) => {
                e.stopPropagation();
                l.visible = !l.visible;
                pushHistory(l.visible ? '显示图层' : '隐藏图层');
              }}
            >
              <EyeIcon on={l.visible} />
            </button>
            <LayerThumb layer={l} />
            {editId === l.id ? (
              <input
                className="ps-input ps-rename"
                autoFocus
                value={editVal}
                onChange={(e) => setEditVal(e.target.value)}
                onBlur={() => commitRename(l)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') commitRename(l);
                  if (e.key === 'Escape') setEditId(null);
                }}
                onClick={(e) => e.stopPropagation()}
              />
            ) : (
              <span
                className="ps-layer-name"
                title="双击重命名"
                onDoubleClick={(e) => {
                  e.stopPropagation();
                  setEditId(l.id);
                  setEditVal(l.name);
                }}
              >
                {l.name}
              </span>
            )}
          </div>
        ))}
      </div>
      <div className="ps-panel-footer">
        <button type="button" className="ps-icon-btn" title="新建图层" onClick={() => { addLayer(); pushHistory('新建图层'); }}>
          <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 2v12M2 8h12" stroke="currentColor" strokeWidth="1.4" /></svg>
        </button>
        <button type="button" className="ps-icon-btn" title="复制图层" onClick={duplicateLayer}>
          <svg viewBox="0 0 16 16" width="14" height="14"><rect x="5" y="5" width="9" height="9" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M11 5V2H2v9h3" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
        </button>
        <button type="button" className="ps-icon-btn" title="上移一层" onClick={() => moveLayer(1)}>
          <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 13V3M4 7l4-4 4 4" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
        </button>
        <button type="button" className="ps-icon-btn" title="下移一层" onClick={() => moveLayer(-1)}>
          <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 3v10M4 9l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
        </button>
        <button type="button" className="ps-icon-btn" title="删除图层" onClick={deleteLayer}>
          <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3 4h10M6 4V2h4v2M5 4l1 10h4l1-10" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
        </button>
      </div>
    </FloatingPanel>
  );
}

/* ---------------- 路径 ---------------- */
export function PathsPanel(): JSX.Element {
  const d = getDoc();
  const act: PathItem | null = d.paths.find((p) => p.id === d.activePathId) ?? null;
  return (
    <FloatingPanel id="paths" title="路径">
      <div className="ps-path-list">
        {d.paths.length === 0 ? <div className="ps-empty">暂无路径，使用钢笔工具绘制</div> : null}
        {d.paths.map((p) => (
          <div
            key={p.id}
            className={`ps-path-row${p.id === d.activePathId ? ' on' : ''}`}
            onClick={() => { d.activePathId = p.id; bumpView(); }}
          >
            <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3 13L7 3l6 10z" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
            <span>{p.name}</span>
            <span className="ps-dim">{p.points.length} 锚点</span>
          </div>
        ))}
      </div>
      <div className="ps-panel-footer ps-path-footer">
        <button
          type="button"
          className="ps-btn tiny"
          disabled={!act}
          onClick={() => { if (act) setSelection({ kind: 'path', points: act.points }, true, '载入选区'); }}
        >
          载入选区
        </button>
        <button
          type="button"
          className="ps-btn tiny"
          disabled={!act}
          onClick={() => { if (act) strokePathItem(act, toolOpts.strokeWidth, d.fg); }}
        >
          描边路径
        </button>
        <button
          type="button"
          className="ps-btn tiny"
          disabled={!act}
          onClick={() => { if (act) deletePath(act.id); }}
        >
          删除
        </button>
      </div>
    </FloatingPanel>
  );
}

/* ---------------- 历史记录 ---------------- */
export function HistoryPanel(): JSX.Element {
  const { steps, index } = getHistory();
  return (
    <FloatingPanel id="history" title="历史记录">
      <div className="ps-history-list">
        {steps.map((s, i) => (
          <div
            key={`${i}-${s.name}`}
            className={`ps-history-row${i === index ? ' on' : ''}${i > index ? ' future' : ''}`}
            onClick={() => jumpHistory(i)}
          >
            <svg viewBox="0 0 16 16" width="13" height="13"><path d="M4 2h6l3 3v9H4z" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
            <span>{s.name}</span>
          </div>
        ))}
      </div>
    </FloatingPanel>
  );
}

/* ---------------- 颜色 ---------------- */
const SWATCHES = ['#000000', '#ffffff', '#e06c5a', '#4980d4', '#57b87a', '#e8c15a', '#9b6cd4', '#8a5a3b'];

export function ColorPanel(): JSX.Element {
  const d = getDoc();
  const hsv = ui.hsv;
  const svRef = useRef<HTMLCanvasElement | null>(null);
  const hueRef = useRef<HTMLCanvasElement | null>(null);
  const svDrag = useRef(false);
  const hueDrag = useRef(false);
  const target = targetColor();
  const [hex, setHex] = useState(target);
  useEffect(() => { setHex(target); }, [target]);
  useEffect(() => {
    const c = svRef.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    const base = hsvToRgb(hsv.h, 1, 1);
    ctx.fillStyle = rgbToHex(base.r, base.g, base.b);
    ctx.fillRect(0, 0, c.width, c.height);
    const gw = ctx.createLinearGradient(0, 0, c.width, 0);
    gw.addColorStop(0, '#ffffff');
    gw.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = gw;
    ctx.fillRect(0, 0, c.width, c.height);
    const gb = ctx.createLinearGradient(0, 0, 0, c.height);
    gb.addColorStop(0, 'rgba(0,0,0,0)');
    gb.addColorStop(1, '#000000');
    ctx.fillStyle = gb;
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(hsv.s * c.width, (1 - hsv.v) * c.height, 4, 0, Math.PI * 2);
    ctx.stroke();
  }, [hsv.h, hsv.s, hsv.v]);
  useEffect(() => {
    const c = hueRef.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    const g = ctx.createLinearGradient(0, 0, 0, c.height);
    for (let i = 0; i <= 6; i++) {
      const rgb = hsvToRgb(i * 60, 1, 1);
      g.addColorStop(i / 6, rgbToHex(rgb.r, rgb.g, rgb.b));
    }
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, (hsv.h / 360) * c.height - 1, c.width, 2);
  }, [hsv.h]);
  const svPick = (e: RPointerEvent<HTMLCanvasElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const s = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
    const v = Math.max(0, Math.min(1, 1 - (e.clientY - r.top) / r.height));
    setHsv(hsv.h, s, v);
  };
  const huePick = (e: RPointerEvent<HTMLCanvasElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const h = Math.max(0, Math.min(359.9, ((e.clientY - r.top) / r.height) * 360));
    setHsv(h, hsv.s, hsv.v);
  };
  const rgb = hexToRgb(target);
  const setRgb = (key: 'r' | 'g' | 'b', v: number) => {
    const next = { ...rgb, [key]: Math.max(0, Math.min(255, v)) };
    setTargetColor(rgbToHex(next.r, next.g, next.b));
  };
  return (
    <div className="ps-dock-section">
      <div className="ps-dock-title">颜色</div>
      <div className="ps-color-top">
        <div className="ps-fgbg">
          <button
            type="button"
            className={`ps-bg-swatch${ui.colorTarget === 'bg' ? ' on' : ''}`}
            style={{ background: d.bg }}
            title="背景色"
            onClick={() => { ui.colorTarget = 'bg'; syncHsvFromColor(); bumpView(); }}
          />
          <button
            type="button"
            className={`ps-fg-swatch${ui.colorTarget === 'fg' ? ' on' : ''}`}
            style={{ background: d.fg }}
            title="前景色"
            onClick={() => { ui.colorTarget = 'fg'; syncHsvFromColor(); bumpView(); }}
          />
        </div>
        <button type="button" className="ps-icon-btn" title="交换前景/背景 (X)" onClick={swapColors}>
          <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3 6h8l-2-2M13 10H5l2 2" fill="none" stroke="currentColor" strokeWidth="1.3" /></svg>
        </button>
        <button type="button" className="ps-icon-btn" title="默认颜色 (D)" onClick={defaultColors}>
          <svg viewBox="0 0 16 16" width="14" height="14"><rect x="2" y="2" width="8" height="8" fill="currentColor" /><rect x="6" y="6" width="8" height="8" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
        </button>
        <span className="ps-dim ps-color-target">{ui.colorTarget === 'fg' ? '前景' : '背景'}</span>
      </div>
      <div className="ps-color-pickers">
        <canvas
          ref={svRef}
          width={150}
          height={150}
          className="ps-sv"
          onPointerDown={(e) => { svDrag.current = true; e.currentTarget.setPointerCapture(e.pointerId); svPick(e); }}
          onPointerMove={(e) => { if (svDrag.current) svPick(e); }}
          onPointerUp={() => { svDrag.current = false; }}
        />
        <canvas
          ref={hueRef}
          width={16}
          height={150}
          className="ps-hue"
          onPointerDown={(e) => { hueDrag.current = true; e.currentTarget.setPointerCapture(e.pointerId); huePick(e); }}
          onPointerMove={(e) => { if (hueDrag.current) huePick(e); }}
          onPointerUp={() => { hueDrag.current = false; }}
        />
      </div>
      <div className="ps-color-inputs">
        <label className="ps-field inline">
          <span>#</span>
          <input
            className="ps-input hex"
            value={hex.replace('#', '')}
            maxLength={6}
            onChange={(e) => {
              const v = e.target.value;
              setHex(v);
              if (/^[0-9a-fA-F]{6}$/.test(v)) setTargetColor(`#${v}`);
            }}
          />
        </label>
        {(['r', 'g', 'b'] as const).map((k) => (
          <label className="ps-field inline" key={k}>
            <span>{k.toUpperCase()}</span>
            <input
              type="number"
              className="ps-input rgb"
              min={0}
              max={255}
              value={rgb[k]}
              onChange={(e) => {
                const v = parseInt(e.target.value, 10);
                setRgb(k, Number.isNaN(v) ? 0 : v);
              }}
            />
          </label>
        ))}
      </div>
      <div className="ps-swatches">
        {SWATCHES.map((s) => (
          <button
            type="button"
            key={s}
            className="ps-swatch"
            style={{ background: s }}
            title={s}
            onClick={() => setTargetColor(s)}
          />
        ))}
      </div>
    </div>
  );
}

/* ---------------- 调整 ---------------- */
export function AdjustPanel(): JSX.Element {
  const rows: Array<{ kind: 'brightness' | 'huesat' | 'levels'; label: string }> = [
    { kind: 'brightness', label: '亮度/对比度…' },
    { kind: 'huesat', label: '色相/饱和度…' },
    { kind: 'levels', label: '色阶…' },
  ];
  return (
    <div className="ps-dock-section">
      <div className="ps-dock-title">调整</div>
      {rows.map((r) => (
        <button
          type="button"
          key={r.kind}
          className="ps-adjust-row"
          onClick={() => openDialog({ type: 'adjust', kind: r.kind })}
        >
          <svg viewBox="0 0 16 16" width="14" height="14"><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M8 2.5v11" stroke="currentColor" strokeWidth="1.2" /></svg>
          <span>{r.label}</span>
        </button>
      ))}
      <p className="ps-hint">作用于当前图层，滑杆实时预览。</p>
    </div>
  );
}

/* ---------------- 通道 ---------------- */
let compCache: { v: number; canvas: HTMLCanvasElement } | null = null;
function cachedComposite(): HTMLCanvasElement {
  const v = getVersion();
  if (!compCache || compCache.v !== v) compCache = { v, canvas: compositeDoc() };
  return compCache.canvas;
}

function ChannelThumb({ ch }: { ch: Channel }): JSX.Element {
  const ref = useRef<HTMLCanvasElement | null>(null);
  const v = getVersion();
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    const comp = cachedComposite();
    ctx.clearRect(0, 0, c.width, c.height);
    ctx.drawImage(comp, 0, 0, c.width, c.height);
    if (ch !== 'rgb') {
      const img = ctx.getImageData(0, 0, c.width, c.height);
      const a = img.data;
      const ci = ch === 'r' ? 0 : ch === 'g' ? 1 : 2;
      for (let i = 0; i < a.length; i += 4) {
        const val = a[i + ci];
        a[i] = val; a[i + 1] = val; a[i + 2] = val;
      }
      ctx.putImageData(img, 0, 0);
    }
  }, [v, ch]);
  return <canvas ref={ref} width={30} height={22} className="ps-layer-thumb" />;
}

export function ChannelsPanel(): JSX.Element {
  const d = getDoc();
  const rows: Array<{ ch: Channel; label: string }> = [
    { ch: 'rgb', label: 'RGB' },
    { ch: 'r', label: '红' },
    { ch: 'g', label: '绿' },
    { ch: 'b', label: '蓝' },
  ];
  return (
    <div className="ps-dock-section">
      <div className="ps-dock-title">通道</div>
      {rows.map((r) => (
        <div
          key={r.ch}
          className={`ps-channel-row${d.channel === r.ch ? ' on' : ''}`}
          onClick={() => { d.channel = r.ch; bumpView(); }}
        >
          <EyeIcon on={d.channel === r.ch} />
          <ChannelThumb ch={r.ch} />
          <span>{r.label}</span>
        </div>
      ))}
      <p className="ps-hint">独显通道仅影响显示，不修改像素。</p>
    </div>
  );
}