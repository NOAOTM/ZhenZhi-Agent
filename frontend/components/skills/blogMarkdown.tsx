'use client';

import React, { useState } from 'react';
import { artifactUrl } from '@/lib/api';
import MermaidBlock from '../MermaidBlock';

/**
 * 只渲染后端自己产出的本地图（sd-cpp 出图 / matplotlib 图表）。
 * 正文里的 data:、javascript:、任意远程地址一律不当图，
 * 否则一次提示词注入就能让聊天窗加载外部资源。
 */
const LOCAL_ASSET = /^\/api\/(images|artifacts)\//;
const SAFE_HREF = /^(https?:\/\/|\/api\/(images|artifacts)\/)/;

function renderInline(text: string, keyBase: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^[\]]+\]\([^)\s]+\))/g);
  return parts.filter(Boolean).map((part, i) => {
    const key = `${keyBase}-${i}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={key} className="blog-md-code">{part.slice(1, -1)}</code>;
    }
    const link = /^\[([^[\]]+)\]\(([^)\s]+)\)$/.exec(part);
    if (link && SAFE_HREF.test(link[2])) {
      const local = LOCAL_ASSET.test(link[2]);
      return (
        <a key={key} href={local ? artifactUrl(link[2]) : link[2]}
           download={local ? true : undefined} target="_blank" rel="noopener noreferrer">
          {link[1]}
        </a>
      );
    }
    return <React.Fragment key={key}>{part}</React.Fragment>;
  });
}

/** 生图结果必须渲染成图片并给下载入口，不能退化成一行文本或代码块 */
function FigureImage({ alt, src }: { alt: string; src: string }) {
  const href = artifactUrl(src);
  // 产物有保留期，图被清掉时必须显式告诉用户，而不是留一个浏览器破图标
  const [broken, setBroken] = useState(false);
  return (
    <figure className="blog-md-fig">
      {broken ? (
        <div className="blog-md-fig-broken">图片加载失败：服务端该 PNG 可能已被清理，请重新生成。</div>
      ) : (
        <img src={href} alt={alt || 'AI 生成结果'} loading="lazy" onError={() => setBroken(true)} />
      )}
      <figcaption>
        <span>{alt || 'AI 生成结果'}</span>
        {!broken && <a href={href} download>保存到本地</a>}
      </figcaption>
    </figure>
  );
}

export default function BlogMarkdown({ text }: { text: string }) {
  const lines = (text || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: React.ReactNode[] = [];
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let key = 0;

  const flushPara = () => {
    if (para.length) {
      const joined = para.join(' ');
      blocks.push(<p key={`b${key++}`}>{renderInline(joined, `p${key}`)}</p>);
      para = [];
    }
  };
  const flushList = () => {
    if (list) {
      const items = list.items.map((it, i) => <li key={i}>{renderInline(it, `li${key}-${i}`)}</li>);
      blocks.push(list.ordered ? <ol key={`b${key++}`}>{items}</ol> : <ul key={`b${key++}`}>{items}</ul>);
      list = null;
    }
  };

  for (let i = 0; i < lines.length; i += 1) {
    const raw = lines[i];
    const trimmed = raw.trim();
    const fence = /^```([A-Za-z0-9_-]*)\s*$/.exec(trimmed);
    if (fence) {
      flushPara(); flushList();
      const lang = (fence[1] || '').toLowerCase();
      const body: string[] = [];
      let j = i + 1;
      for (; j < lines.length; j += 1) {
        if (lines[j].trim() === '```') break;
        body.push(lines[j]);
      }
      i = j;                                   // 未闭合时吃到文末，不会把围栏当正文渲染
      const code = body.join('\n');
      if (lang === 'mermaid') blocks.push(<MermaidBlock key={`b${key++}`} code={code} />);
      else blocks.push(<pre key={`b${key++}`} className="blog-md-pre">{code}</pre>);
      continue;
    }
    if (!trimmed) { flushPara(); flushList(); continue; }
    // 独占一行且指向本地产物的图片语法才当图渲染
    const img = /^!\[([^\]]*)\]\(([^)\s]+)\)$/.exec(trimmed);
    if (img && LOCAL_ASSET.test(img[2])) {
      flushPara(); flushList();
      blocks.push(<FigureImage key={`b${key++}`} alt={img[1]} src={img[2]} />);
      continue;
    }
    const h3 = /^###\s+(.*)$/.exec(trimmed);
    const h2 = /^##\s+(.*)$/.exec(trimmed);
    const h1 = /^#\s+(.*)$/.exec(trimmed);
    const ul = /^[-*]\s+(.*)$/.exec(trimmed);
    const ol = /^\d+[.、)]\s*(.*)$/.exec(trimmed);
    if (h3) { flushPara(); flushList(); blocks.push(<h3 key={`b${key++}`}>{renderInline(h3[1], `h${key}`)}</h3>); continue; }
    if (h2) { flushPara(); flushList(); blocks.push(<h2 key={`b${key++}`}>{renderInline(h2[1], `h${key}`)}</h2>); continue; }
    if (h1) { flushPara(); flushList(); blocks.push(<h2 key={`b${key++}`}>{renderInline(h1[1], `h${key}`)}</h2>); continue; }
    if (ul) {
      flushPara();
      if (!list || list.ordered) { flushList(); list = { ordered: false, items: [] }; }
      list.items.push(ul[1]);
      continue;
    }
    if (ol) {
      flushPara();
      if (!list || !list.ordered) { flushList(); list = { ordered: true, items: [] }; }
      list.items.push(ol[1]);
      continue;
    }
    flushList();
    para.push(trimmed);
  }
  flushPara();
  flushList();

  return <div className="blog-md">{blocks}</div>;
}
