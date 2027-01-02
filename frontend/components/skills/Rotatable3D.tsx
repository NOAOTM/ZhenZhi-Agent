'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';

export interface Point3D { x: number; y: number; z: number }

/**
 * 可旋转 3D 散点图：纯 Canvas 投影（无 three.js 依赖，包体不膨胀）。
 * 拖拽旋转（yaw/pitch）、滚轮缩放、双击复位；点按深度排序绘制，颜色随 Z 值。
 */
export default function Rotatable3D({ points, mode, labels }: {
  points: Point3D[]; mode?: string;
  labels: { x: string; y: string; z: string };
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [view, setView] = useState({ yaw: -0.9, pitch: 0.45, zoom: 1 });
  const drag = useRef<{ px: number; py: number } | null>(null);

  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas || !points.length) return;
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 640;
    const h = 420;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const norm = (vals: number[]) => {
      const min = Math.min(...vals);
      const span = Math.max(...vals) - min || 1;
      return (v: number) => ((v - min) / span) * 2 - 1;
    };
    const nx = norm(points.map(p => p.x));
    const ny = norm(points.map(p => p.y));
    const nz = norm(points.map(p => p.z));
    const cy = Math.cos(view.yaw), sy = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);
    const scale = Math.min(w, h) * 0.36 * view.zoom;
    const project = (p: Point3D) => {
      const x = nx(p.x), y = ny(p.y), z = nz(p.z);
      const rx = x * cy - z * sy;
      const rz = x * sy + z * cy;
      const ry = y * cp - rz * sp;
      const depth = y * sp + rz * cp;
      return { sx: w / 2 + rx * scale, sy: h / 2 - ry * scale, depth, z, x: p.x, y: p.y };
    };

    // 坐标轴（原点为数据中心，轴向随旋转）
    const origin = project({ x: points[0].x, y: points[0].y, z: points[0].z });
    void origin;
    const axis = (to: Point3D, label: string, color: string) => {
      const mid = (vals: number[]) => (Math.min(...vals) + Math.max(...vals)) / 2;
      const from = project({
        x: mid(points.map(p => p.x)), y: mid(points.map(p => p.y)),
        z: mid(points.map(p => p.z)),
      });
      const end = project(to);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(from.sx, from.sy); ctx.lineTo(end.sx, end.sy); ctx.stroke();
      ctx.fillStyle = color;
      ctx.font = '12px sans-serif';
      ctx.fillText(label, end.sx + 4, end.sy - 4);
    };
    const max = (k: 'x' | 'y' | 'z') => Math.max(...points.map(p => p[k]));
    const mid = (k: 'x' | 'y' | 'z') =>
      (Math.min(...points.map(p => p[k])) + max(k)) / 2;
    axis({ x: max('x'), y: mid('y'), z: mid('z') }, labels.x, '#3b82f6');
    axis({ x: mid('x'), y: max('y'), z: mid('z') }, labels.y, '#2e7d5b');
    axis({ x: mid('x'), y: mid('y'), z: max('z') }, labels.z, '#b85c79');

    const projected = points.map(project).sort((a, b) => a.depth - b.depth);
    const ordered = points.map(project);
    ctx.lineWidth = 1.6;
    if (mode === 'line3d' && ordered.length > 1) { ctx.strokeStyle = '#7c3aed'; ctx.beginPath(); ordered.forEach((q,i)=> i?ctx.lineTo(q.sx,q.sy):ctx.moveTo(q.sx,q.sy)); ctx.stroke(); }
    if (mode === 'bar3d') { ordered.forEach(q=>{ const base=project({x:q.x,y:q.y,z:-1}); ctx.strokeStyle='rgba(124,58,237,0.75)'; ctx.lineWidth=7; ctx.beginPath(); ctx.moveTo(base.sx,base.sy); ctx.lineTo(q.sx,q.sy); ctx.stroke(); }); ctx.lineWidth=1.6; }
    if (mode === 'surface3d' || mode === 'contour3d') { const ux=Array.from(new Set(ordered.map(q=>q.x))).sort((a,b)=>a-b); const uy=Array.from(new Set(ordered.map(q=>q.y))).sort((a,b)=>a-b); const at=(x:number,y:number)=>ordered.find(q=>q.x===x&&q.y===y); ctx.strokeStyle= mode==='contour3d' ? 'rgba(14,165,233,0.8)' : 'rgba(124,58,237,0.45)'; ux.forEach(x=>{ctx.beginPath(); uy.forEach((y,i)=>{const q=at(x,y); if(q) i?ctx.lineTo(q.sx,q.sy):ctx.moveTo(q.sx,q.sy);}); ctx.stroke();}); uy.forEach(y=>{ctx.beginPath(); ux.forEach((x,i)=>{const q=at(x,y); if(q) i?ctx.lineTo(q.sx,q.sy):ctx.moveTo(q.sx,q.sy);}); ctx.stroke();}); }
    for (const p of projected) {
      const t = (p.z + 1) / 2;
      ctx.fillStyle = `hsl(${260 - t * 180}, 65%, ${38 + t * 18}%)`;
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, 3.4, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.fillStyle = '#6b7280';
    ctx.font = '12px sans-serif';
    ctx.fillText('拖拽旋转 · 滚轮缩放 · 双击复位', 10, h - 10);
  }, [points, labels, view, mode]);

  useEffect(draw, [draw]);

  return (
    <canvas
      ref={canvasRef}
      style={{
        width: '100%', height: 420, display: 'block', cursor: 'grab',
        border: '1px solid var(--color-border)', borderRadius: 'var(--radius-md)',
        touchAction: 'none',
      }}
      onPointerDown={e => {
        drag.current = { px: e.clientX, py: e.clientY };
        (e.target as HTMLElement).setPointerCapture(e.pointerId);
      }}
      onPointerMove={e => {
        if (!drag.current) return;
        const dx = e.clientX - drag.current.px;
        const dy = e.clientY - drag.current.py;
        drag.current = { px: e.clientX, py: e.clientY };
        setView(v => ({
          ...v,
          yaw: v.yaw + dx * 0.01,
          pitch: Math.max(-1.4, Math.min(1.4, v.pitch + dy * 0.01)),
        }));
      }}
      onPointerUp={() => { drag.current = null; }}
      onWheel={e => setView(v => ({
        ...v, zoom: Math.max(0.4, Math.min(3, v.zoom * (e.deltaY < 0 ? 1.1 : 0.9))),
      }))}
      onDoubleClick={() => setView({ yaw: -0.9, pitch: 0.45, zoom: 1 })}
    />
  );
}
