'use client';

import React, { useEffect, useState } from 'react';

/**
 * Mermaid 逻辑图渲染。mermaid 包很大，所以只在真正出现图示时才动态 import，主包不受影响。
 * 渲染失败（语法错误 / 无 DOM）一律退回代码块，绝不因为一张图挂掉整篇报告。
 * securityLevel 必须是 strict：报告正文与图源码都来自模型输出。
 */
let mermaidSeq = 0;
let mermaidInit = false;

type State = { svg: string } | { error: string } | null;

export default function MermaidBlock({ code, caption, pending }: {
  code: string; caption?: string; pending?: boolean;
}) {
  const [state, setState] = useState<State>(null);
  const src = (code || '').trim();

  useEffect(() => {
    let alive = true;
    // 流式途中围栏还没闭合：半截源码必然语法报错，渲染一次就闪一次错误框，索性等着
    if (pending) return undefined;
    if (!src) { setState({ error: '图示为空' }); return undefined; }
    setState(null);
    const domId = `keyan-mmd-${(mermaidSeq += 1)}`;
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
        return mermaid.render(domId, src);
      })
      .then(res => { if (alive) setState({ svg: res.svg }); })
      .catch(err => {
        // mermaid 渲染失败会往 body 里塞一个临时节点，不清理就是每挂一张图留一个垃圾
        document.getElementById(domId)?.remove();
        if (alive) setState({ error: (err as Error)?.message || '渲染失败' });
      });
    return () => { alive = false; };
  }, [src, pending]);

  if (pending) return <div className="mmd-block is-loading">图表生成中……</div>;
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
      <div className="mmd-svg" dangerouslySetInnerHTML={{ __html: state.svg }} />
    </div>
  );
}
