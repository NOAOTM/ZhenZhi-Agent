'use client';

import React, { useState } from 'react';
import dynamic from 'next/dynamic';
import './pshost.css';

const PsEditor = dynamic(() => import('./PsEditor'), {
  ssr: false,
  loading: () => <div className="pshost-loading">正在加载内置编辑器……</div>,
});

type Renderer = '' | '?webgl' | '?cpu';

export default function PsHost() {
  const [tab, setTab] = useState<'craft' | 'builtin'>('craft');
  const [renderer, setRenderer] = useState<Renderer>('');
  const [loaded, setLoaded] = useState(false);

  return (
    <div className="pshost-root">
      <div className="pshost-bar">
        <span className="pshost-title">我的PS · PhotoCraft Web v0.23.1</span>
        <div className="pshost-tabs">
          <button type="button" className={`pshost-tab${tab === 'craft' ? ' on' : ''}`} onClick={() => setTab('craft')}>
            PhotoCraft
          </button>
          <button type="button" className={`pshost-tab${tab === 'builtin' ? ' on' : ''}`} onClick={() => setTab('builtin')}>
            内置轻量编辑器
          </button>
        </div>
        {tab === 'craft' && (
          <label className="pshost-renderer">
            <span>渲染</span>
            <select
              value={renderer}
              onChange={e => { setRenderer(e.target.value as Renderer); setLoaded(false); }}
            >
              <option value="">自动（WebGPU 优先）</option>
              <option value="?webgl">WebGL2</option>
              <option value="?cpu">CPU 兼容</option>
            </select>
          </label>
        )}
        <span className="pshost-hint">
          {tab === 'craft' ? '点击画布后快捷键生效；保存/导出为浏览器下载' : '工程自动保存在本浏览器'}
        </span>
      </div>
      {tab === 'craft' ? (
        <div className="pshost-frame-wrap">
          {!loaded && <div className="pshost-loading">正在加载 PhotoCraft（约 16MB，首次稍慢）……</div>}
          <iframe
            key={renderer}
            className="pshost-frame"
            src={`/photocraft/index.html${renderer}`}
            title="PhotoCraft 图像编辑器"
            allow="fullscreen; clipboard-read; clipboard-write"
            allowFullScreen
            onLoad={() => setLoaded(true)}
          />
        </div>
      ) : (
        <div className="pshost-builtin">
          <PsEditor />
        </div>
      )}
    </div>
  );
}