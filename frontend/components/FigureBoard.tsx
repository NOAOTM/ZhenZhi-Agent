'use client';
import React from 'react';
import dynamic from 'next/dynamic';
import '@excalidraw/excalidraw/index.css';
/** Excalidraw (MIT) 手绘白板，figure 板块画机制图/草图。 */
const Excalidraw = dynamic(
  () => import('@excalidraw/excalidraw').then(m => m.Excalidraw),
  { ssr: false, loading: () => <div>正在加载白板……</div> });
export default function FigureBoard() {
  return (
    <section style={{ height: 520, margin: 16 }}>
      <h2>机制图白板（Excalidraw）</h2>
      <Excalidraw langCode="zh-CN" />
    </section>
  );
}
