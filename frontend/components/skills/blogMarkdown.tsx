'use client';

import React from 'react';
import MermaidBlock from '../MermaidBlock';

function renderInline(text: string, keyBase: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.filter(Boolean).map((part, i) => {
    const key = `${keyBase}-${i}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={key} className="blog-md-code">{part.slice(1, -1)}</code>;
    }
    return <React.Fragment key={key}>{part}</React.Fragment>;
  });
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
      const closed = j < lines.length;
      i = j;                                   // 未闭合时吃到文末，不会把围栏当正文渲染
      const code = body.join('\n');
      if (lang === 'mermaid' && !closed) {
        // 流式输出中图还没写完，先占位，避免拿半截语法渲染报错
        blocks.push(<div key={`b${key++}`} className="mmd-block is-loading">正在绘制逻辑图……</div>);
      } else if (lang === 'mermaid') blocks.push(<MermaidBlock key={`b${key++}`} code={code} />);
      else blocks.push(<pre key={`b${key++}`} className="blog-md-pre">{code}</pre>);
      continue;
    }
    if (!trimmed) { flushPara(); flushList(); continue; }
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