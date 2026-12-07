'use client';
/**
 * 我的PS —— 菜单栏(全部菜单项均已接线)。
 */
import { useEffect, useRef, useState } from 'react';
import {
  getDoc, openDialog, saveProject, openProject, openImageFile, exportPNG,
  undo, redo, deselect, selectAll, addLayer, pushHistory, duplicateLayer, deleteLayer,
  mergeDown, flatten, moveLayer, setZoom, fitZoom, bump, bumpView,
  ui, toolOpts, notify, setSelection,
} from './store';
import type { FilterKind } from './store';
import { fillSelection, clearContent, transformDoc, FILTER_NAMES } from './render';
import { zoomBy, getScrollEl } from './tools';

interface MenuItem { label: string; shortcut?: string; run: () => void }
interface Menu { label: string; items: MenuItem[] }

/**
 * 文件选择器不设 accept 白名单：任何文件都能选，能不能用交给打开逻辑判定。
 * 非图像回「无法打开图像文件」、非法工程回「工程文件格式无效」，
 * 比在系统对话框里把文件直接藏起来更让用户明白发生了什么。
 */
function pickFile(cb: (f: File) => void): void {
  const input = document.createElement('input');
  input.type = 'file';
  input.style.display = 'none';
  input.addEventListener('change', () => {
    const f = input.files && input.files[0];
    if (f) cb(f);
    input.remove();
  });
  document.body.appendChild(input);
  input.click();
}

function buildMenus(): Menu[] {
  const filterKinds = Object.keys(FILTER_NAMES) as FilterKind[];
  return [
    {
      label: '文件(F)',
      items: [
        { label: '新建…', shortcut: 'Ctrl+N', run: () => openDialog({ type: 'new' }) },
        { label: '打开图像…', run: () => pickFile((f) => void openImageFile(f)) },
        { label: '保存工程', shortcut: 'Ctrl+S', run: saveProject },
        { label: '打开工程…', run: () => pickFile((f) => void openProject(f)) },
        { label: '导出 PNG', run: exportPNG },
        { label: '导出 JPEG…', run: () => openDialog({ type: 'jpeg' }) },
      ],
    },
    {
      label: '编辑(E)',
      items: [
        { label: '撤销', shortcut: 'Ctrl+Z', run: undo },
        { label: '重做', shortcut: 'Ctrl+Shift+Z', run: redo },
        { label: '填充前景色', run: () => fillSelection(getDoc().fg) },
        { label: '描边选区…', run: () => openDialog({ type: 'stroke' }) },
        { label: '清除内容', shortcut: 'Delete', run: clearContent },
        { label: '取消选择', shortcut: 'Esc', run: deselect },
      ],
    },
    {
      label: '图像(I)',
      items: [
        { label: '图像大小…', run: () => openDialog({ type: 'imageSize' }) },
        { label: '画布大小…', run: () => openDialog({ type: 'canvasSize' }) },
        { label: '顺时针 90°', run: () => transformDoc('cw', '顺时针旋转90°') },
        { label: '逆时针 90°', run: () => transformDoc('ccw', '逆时针旋转90°') },
        { label: '旋转 180°', run: () => transformDoc('180', '旋转180°') },
        { label: '水平翻转', run: () => transformDoc('h', '水平翻转') },
        { label: '垂直翻转', run: () => transformDoc('v', '垂直翻转') },
      ],
    },
    {
      label: '图层(L)',
      items: [
        { label: '新建图层', run: () => { addLayer(); pushHistory('新建图层'); } },
        { label: '复制图层', run: duplicateLayer },
        { label: '删除图层', run: deleteLayer },
        { label: '向下合并', run: mergeDown },
        { label: '拼合图像', run: flatten },
        { label: '上移一层', run: () => moveLayer(1) },
        { label: '下移一层', run: () => moveLayer(-1) },
      ],
    },
    {
      label: '文字(Y)',
      items: [
        { label: '放置文字', shortcut: 'T', run: () => { ui.tool = 'text'; bumpView(); } },
        { label: '切换加粗', run: () => { toolOpts.textBold = !toolOpts.textBold; bumpView(); notify(toolOpts.textBold ? '文字已加粗' : '文字已取消加粗'); } },
        { label: '增大字号', run: () => { toolOpts.textSize = Math.min(300, toolOpts.textSize + 4); bumpView(); } },
        { label: '减小字号', run: () => { toolOpts.textSize = Math.max(6, toolOpts.textSize - 4); bumpView(); } },
      ],
    },
    {
      label: '选择(S)',
      items: [
        { label: '全部选择', shortcut: 'Ctrl+A', run: selectAll },
        { label: '取消选择', shortcut: 'Esc', run: deselect },
        {
          label: '载入路径选区',
          run: () => {
            const d = getDoc();
            const p = d.paths.find((it) => it.id === d.activePathId) ?? d.paths[d.paths.length - 1];
            if (!p) { notify('暂无路径，请先用钢笔绘制'); return; }
            setSelection({ kind: 'path', points: p.points }, true, '载入路径选区');
          },
        },
      ],
    },
    {
      label: '滤镜(T)',
      items: filterKinds.map((k) => ({
        label: `${FILTER_NAMES[k]}…`,
        run: () => openDialog({ type: 'filter', kind: k }),
      })),
    },
    {
      label: '视图(V)',
      items: [
        { label: '放大', shortcut: '+', run: () => zoomBy(1.25) },
        { label: '缩小', shortcut: '-', run: () => zoomBy(0.8) },
        { label: '100%', run: () => setZoom(1) },
        {
          label: '适合窗口',
          run: () => {
            const el = getScrollEl();
            if (el) fitZoom(el.clientWidth, el.clientHeight);
          },
        },
        {
          label: '显示网格',
          run: () => {
            const d = getDoc();
            d.showGrid = !d.showGrid;
            bump();
          },
        },
      ],
    },
    {
      label: '帮助(H)',
      items: [{ label: '快捷键一览…', run: () => openDialog({ type: 'help' }) }],
    },
  ];
}

export default function MenuBar(): JSX.Element {
  const [open, setOpen] = useState<number | null>(null);
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (open === null) return;
    const h = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(null);
    };
    window.addEventListener('mousedown', h);
    return () => window.removeEventListener('mousedown', h);
  }, [open]);
  const menus = buildMenus();
  return (
    <div className="ps-menubar" ref={ref}>
      {menus.map((m, i) => (
        <div className="ps-menu" key={m.label}>
          <button
            type="button"
            className={`ps-menu-btn${open === i ? ' on' : ''}`}
            onClick={() => setOpen(open === i ? null : i)}
            onMouseEnter={() => { if (open !== null) setOpen(i); }}
          >
            {m.label}
          </button>
          {open === i && (
            <div className="ps-dropdown">
              {m.items.map((it) => (
                <button
                  type="button"
                  key={it.label}
                  className="ps-dropdown-item"
                  onClick={() => { setOpen(null); it.run(); }}
                >
                  <span>{it.label}</span>
                  {it.shortcut ? <span className="ps-shortcut">{it.shortcut}</span> : null}
                </button>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}