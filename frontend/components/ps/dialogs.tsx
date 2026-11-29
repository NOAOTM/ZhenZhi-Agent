'use client';
/**
 * 我的PS —— 模态对话框:新建/JPEG/描边/图像大小/画布大小/
 * 滤镜与调整(滑杆实时预览,确定提交,取消还原)/快捷键帮助。
 */
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import {
  getDoc, activeLayer, ui, closeDialog, newDocument, exportJPEG,
  commitPreview, setPreview,
} from './store';
import type { FilterKind, AdjustKind } from './store';
import type { ParamDef } from './render';
import {
  strokeSelection, resizeImage, resizeCanvas, runFilter, runAdjust, applyMasked,
  FILTER_DEFS, FILTER_NAMES, ADJUST_DEFS, ADJUST_NAMES,
} from './render';

function Modal({ title, children, footer }: { title: string; children: ReactNode; footer: ReactNode }): JSX.Element {
  return (
    <div
      className="ps-modal-mask"
      onPointerDown={(e) => { if (e.target === e.currentTarget) closeDialog(); }}
    >
      <div className="ps-modal">
        <div className="ps-modal-title">{title}</div>
        <div className="ps-modal-body">{children}</div>
        <div className="ps-modal-footer">{footer}</div>
      </div>
    </div>
  );
}

function NumField({ label, value, min, max, onChange }: {
  label: string; value: number; min: number; max: number; onChange: (v: number) => void;
}): JSX.Element {
  return (
    <label className="ps-field">
      <span>{label}</span>
      <input
        type="number"
        className="ps-input"
        value={value}
        min={min}
        max={max}
        onChange={(e) => {
          const v = parseInt(e.target.value, 10);
          if (!Number.isNaN(v)) onChange(Math.max(min, Math.min(max, v)));
        }}
      />
    </label>
  );
}

function SliderRow({ def, value, onChange }: { def: ParamDef; value: number; onChange: (v: number) => void }): JSX.Element {
  return (
    <div className="ps-slider-row">
      <span className="ps-slider-label">{def.label}</span>
      <input
        type="range"
        className="ps-range"
        min={def.min}
        max={def.max}
        step={def.step}
        value={value}
        onChange={(e) => onChange(parseFloat(e.target.value))}
      />
      <span className="ps-slider-value">{value}</span>
    </div>
  );
}

function NewDialog(): JSX.Element {
  const d = getDoc();
  const [w, setW] = useState(d.width);
  const [h, setH] = useState(d.height);
  const [bg, setBg] = useState<'white' | 'transparent' | 'fg'>('white');
  return (
    <Modal
      title="新建文档"
      footer={
        <>
          <button type="button" className="ps-btn" onClick={closeDialog}>取消</button>
          <button type="button" className="ps-btn primary" onClick={() => { newDocument(w, h, bg); closeDialog(); }}>确定</button>
        </>
      }
    >
      <NumField label="宽度(像素)" value={w} min={1} max={4096} onChange={setW} />
      <NumField label="高度(像素)" value={h} min={1} max={4096} onChange={setH} />
      <label className="ps-field">
        <span>背景内容</span>
        <select className="ps-input" value={bg} onChange={(e) => setBg(e.target.value as 'white' | 'transparent' | 'fg')}>
          <option value="white">白色</option>
          <option value="transparent">透明</option>
          <option value="fg">前景色</option>
        </select>
      </label>
    </Modal>
  );
}

function JpegDialog(): JSX.Element {
  const [q, setQ] = useState(90);
  return (
    <Modal
      title="导出 JPEG"
      footer={
        <>
          <button type="button" className="ps-btn" onClick={closeDialog}>取消</button>
          <button type="button" className="ps-btn primary" onClick={() => { exportJPEG(q); closeDialog(); }}>导出</button>
        </>
      }
    >
      <div className="ps-slider-row">
        <span className="ps-slider-label">品质</span>
        <input type="range" className="ps-range" min={10} max={100} step={1} value={q} onChange={(e) => setQ(parseInt(e.target.value, 10))} />
        <span className="ps-slider-value">{q}</span>
      </div>
      <p className="ps-hint">透明区域将以白色填充。</p>
    </Modal>
  );
}

function StrokeDialog(): JSX.Element {
  const [w, setW] = useState(4);
  const d = getDoc();
  return (
    <Modal
      title="描边选区"
      footer={
        <>
          <button type="button" className="ps-btn" onClick={closeDialog}>取消</button>
          <button
            type="button"
            className="ps-btn primary"
            onClick={() => { strokeSelection(w, d.fg); closeDialog(); }}
          >
            确定
          </button>
        </>
      }
    >
      <NumField label="宽度(像素)" value={w} min={1} max={64} onChange={setW} />
      <p className="ps-hint">使用前景色 {d.fg} 沿选区边缘描边。</p>
    </Modal>
  );
}

function SizeDialog({ kind }: { kind: 'imageSize' | 'canvasSize' }): JSX.Element {
  const d = getDoc();
  const [w, setW] = useState(d.width);
  const [h, setH] = useState(d.height);
  const isImage = kind === 'imageSize';
  return (
    <Modal
      title={isImage ? '图像大小' : '画布大小'}
      footer={
        <>
          <button type="button" className="ps-btn" onClick={closeDialog}>取消</button>
          <button
            type="button"
            className="ps-btn primary"
            onClick={() => {
              if (isImage) resizeImage(w, h); else resizeCanvas(w, h);
              closeDialog();
            }}
          >
            确定
          </button>
        </>
      }
    >
      <NumField label="宽度(像素)" value={w} min={1} max={4096} onChange={setW} />
      <NumField label="高度(像素)" value={h} min={1} max={4096} onChange={setH} />
      <p className="ps-hint">{isImage ? '缩放全部图层内容。' : '以中心为锚点扩展或裁剪画布。'}</p>
    </Modal>
  );
}

function PreviewDialog({ defs, title, compute, commitName }: {
  defs: ParamDef[];
  title: string;
  compute: (p: Record<string, number>, src: HTMLCanvasElement) => HTMLCanvasElement;
  commitName: string;
}): JSX.Element {
  const init: Record<string, number> = {};
  for (const def of defs) init[def.key] = def.def;
  const [params, setParams] = useState<Record<string, number>>(init);
  const layer = activeLayer();
  const layerId = layer ? layer.id : null;
  const layerCanvas = layer ? layer.canvas : null;
  useEffect(() => {
    if (!layerId || !layerCanvas) return;
    const l = activeLayer();
    if (!l) return;
    const processed = compute(params, layerCanvas);
    setPreview(layerId, applyMasked(l, processed));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params, layerId, layerCanvas]);
  return (
    <Modal
      title={title}
      footer={
        <>
          <button type="button" className="ps-btn" onClick={closeDialog}>取消</button>
          <button
            type="button"
            className="ps-btn primary"
            disabled={!layer}
            onClick={() => commitPreview(commitName)}
          >
            确定
          </button>
        </>
      }
    >
      {defs.length === 0 ? <p className="ps-hint">无参数，直接预览效果。</p> : null}
      {defs.map((def) => (
        <SliderRow
          key={def.key}
          def={def}
          value={params[def.key]}
          onChange={(v) => setParams((p) => ({ ...p, [def.key]: v }))}
        />
      ))}
      {!layer ? <p className="ps-hint">没有可处理的图层。</p> : <p className="ps-hint">滑杆实时预览，仅作用于当前图层与选区。</p>}
    </Modal>
  );
}

const SHORTCUTS: Array<[string, string]> = [
  ['Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y', '撤销 / 重做'],
  ['Ctrl+S', '保存工程 JSON'],
  ['Ctrl+N', '新建文档'],
  ['Ctrl+A', '全部选择'],
  ['Ctrl+0 / Ctrl+= / Ctrl+-', '100% / 放大 / 缩小'],
  ['V / M / B / E / G / T / P / I / H / Z', '移动 / 选框 / 画笔 / 橡皮 / 油漆桶 / 文字 / 钢笔 / 吸管 / 抓手 / 缩放'],
  ['D / X', '默认前后景色 / 交换前后景色'],
  ['Delete', '清除选区内容'],
  ['Esc', '取消选择 / 取消钢笔与文字 / 关闭对话框'],
  ['+ / -', '放大 / 缩小'],
  ['Shift+拖拽', '选框与形状约束比例，直线吸附 45°'],
  ['Alt+单击(吸管/缩放)', '吸取背景色 / 缩小'],
  ['Enter 或双击(钢笔)', '闭合路径'],
];

function HelpDialog(): JSX.Element {
  return (
    <Modal
      title="快捷键一览"
      footer={<button type="button" className="ps-btn primary" onClick={closeDialog}>关闭</button>}
    >
      <table className="ps-help-table">
        <tbody>
          {SHORTCUTS.map(([k, v]) => (
            <tr key={k}>
              <td className="ps-help-key">{k}</td>
              <td>{v}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Modal>
  );
}

export default function Dialogs(): JSX.Element | null {
  const dlg = ui.dialog;
  if (!dlg) return null;
  switch (dlg.type) {
    case 'new': return <NewDialog />;
    case 'jpeg': return <JpegDialog />;
    case 'stroke': return <StrokeDialog />;
    case 'imageSize': return <SizeDialog kind="imageSize" />;
    case 'canvasSize': return <SizeDialog kind="canvasSize" />;
    case 'filter': {
      const kind: FilterKind = dlg.kind;
      return (
        <PreviewDialog
          key={`filter-${kind}`}
          defs={FILTER_DEFS[kind]}
          title={`滤镜：${FILTER_NAMES[kind]}`}
          compute={(p, src) => runFilter(kind, p, src)}
          commitName={FILTER_NAMES[kind]}
        />
      );
    }
    case 'adjust': {
      const kind: AdjustKind = dlg.kind;
      return (
        <PreviewDialog
          key={`adjust-${kind}`}
          defs={ADJUST_DEFS[kind]}
          title={`调整：${ADJUST_NAMES[kind]}`}
          compute={(p, src) => runAdjust(kind, p, src)}
          commitName={ADJUST_NAMES[kind]}
        />
      );
    }
    case 'help': return <HelpDialog />;
    default: return null;
  }
}