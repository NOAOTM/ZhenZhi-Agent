'use client';

import React, { useEffect, useState } from 'react';
import DOMPurify from 'dompurify';

/**
 * Mermaid 逻辑图渲染。mermaid 包很大，所以只在真正出现图示时才动态 import，主包不受影响。
 * 渲染失败（语法错误 / 无 DOM）一律退回代码块，绝不因为一张图挂掉整篇报告。
 * securityLevel 必须是 strict：报告正文与图源码都来自模型输出。
 */
let mermaidSeq = 0;
let mermaidInit = false;

/** 修模型最常见的 Mermaid 语法错误：全角符号、未加引号的特殊字符标签、click 指令。 */
export function sanitizeMermaid(raw: string): string {
  let code = (raw || '').trim()
    .replace(/^```[a-zA-Z]*\s*/, '').replace(/\s*```$/, '')
    .replace(/；/g, ';').replace(/【/g, '[').replace(/】/g, ']')
    .replace(/—>|→/g, '-->');
  code = code.split('\n')
    .filter(l => !/^\s*(%%|click\s)/.test(l))
    .join('\n');
  code = code.replace(/\b([A-Za-z][\w-]*)\[([^\[\]]+)\]/g, (_m, id, label) => {
    const clean = String(label).trim().replace(/^"|"$/g, '')
      .replace(/"/g, "'").replace(/;/g, '，');
    return `${id}["${clean}"]`;
  });
  return code;
}

type State = { svg: string } | { error: string } | null;

export default function MermaidBlock({ code, caption }: { code: string; caption?: string }) {
  const [state, setState] = useState<State>(null);
  const src = sanitizeMermaid(code);

  useEffect(() => {
    let alive = true;
    if (!src) { setState({ error: '图示为空' }); return undefined; }
    setState(null);
    import('mermaid')
      .then(mod => {
        const mermaid = mod.default;
        if (!mermaidInit) {
          mermaid.initialize({
            startOnLoad: false,
            securityLevel: 'strict',
            theme: 'neutral',
            flowchart: { curve: 'basis', htmlLabels: false },
          });
          mermaidInit = true;
        }
        return mermaid.render(`keyan-mmd-${(mermaidSeq += 1)}`, src)
          .catch(() => {
            // 二次修复：去掉标签里的括号内容再试一次
            const retry = src.replace(/\["([^"]*)"\]/g,
              (_m, l) => `["${String(l).replace(/[(（][^)）]*[)）]/g, '')}"]`);
            if (retry === src) throw new Error('渲染失败');
            return mermaid.render(`keyan-mmd-${(mermaidSeq += 1)}`, retry);
          });
      })
      .then(res => { if (alive) setState({ svg: res.svg }); })
      .catch(err => { if (alive) setState({ error: (err as Error)?.message || '渲染失败' }); });
    return () => { alive = false; };
  }, [src]);

  if (state && 'error' in state) {
    return (
      <div className="mmd-block is-fallback">
        <div className="mmd-err">逻辑图未能渲染（{state.error.slice(0, 90)}），以下为 Mermaid 源码：</div>
        <pre className="mmd-code">{src}</pre>
      </div>
    );
  }
  if (!state) return <div className="mmd-block is-loading">正在绘制逻辑图……</div>;
  return (
    <div className="mmd-block">
      {caption && <div className="mmd-caption">{caption}</div>}
      <div className="mmd-svg" dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(state.svg, { USE_PROFILES: { svg: true, svgFilters: true } }) }} />
    </div>
  );
}
