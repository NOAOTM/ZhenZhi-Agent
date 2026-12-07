'use client';

import React, { useEffect, useRef, useState } from 'react';
import { ChatMessage } from '@/lib/api';
import BlogMarkdown, { hasMermaidFence } from './skills/blogMarkdown';
import { Icon } from './Icons';

/** 深度联网分析报告的正文里固定带这一节，据此把该条消息按 Markdown 渲染 */
const isReport = (t: string) => /(^|\n)#{2,3}\s*论证逻辑图/.test(t || '');

/**
 * 科研绘图出图后，后端会把 ![说明](/api/images/xxx.png) 追加进正文并落库。
 * 看到本地图就整条按 Markdown 渲染，否则历史消息里的图只会是一行纯文本。
 */
const hasLocalImage = (t: string) => /!\[[^\]]*\]\(\/api\/(images|artifacts)\//.test(t || '');

function ReasoningBox({ text, live }: { text: string; live: boolean }) {
  const [open, setOpen] = useState(false);
  // 实时思考由右下角悬浮窗承载，这里的折叠框不再自动展开，只在用户点开时展示
  useEffect(() => { if (!live) setOpen(false); }, [live]);
  if (!text) return null;
  return (
    <details className="reasoning-box" open={open} onToggle={e => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>
        <Icon name="sparkle" size={12} />
        {live ? '思考中……（点击展开，或看右下角思考浮窗）' : '思考过程（点击展开）'}
      </summary>
      <div className="reasoning-content">{text}</div>
    </details>
  );
}

export default function ChatView({ messages, streaming, reportLive }: {
  messages: ChatMessage[]; streaming: boolean; reportLive?: boolean;
}) {
  const bottomRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages]);

  return (
    <div className="chat-view">
      {messages.map((m, i) => {
        const isLast = i === messages.length - 1;
        const live = streaming && isLast && m.role === 'assistant';
        const asMd = m.role === 'assistant' && !!m.content
          && (isReport(m.content) || hasLocalImage(m.content) || hasMermaidFence(m.content)
              || (isLast && !!reportLive));
        return (
          <div key={i} className={`msg ${m.role}`}>
            {m.role === 'assistant' && m.reasoning ? (
              <ReasoningBox text={m.reasoning} live={live && !m.content} />
            ) : null}
            <div className={`msg-bubble ${live ? 'streaming-cursor' : ''} ${asMd ? 'is-md' : ''}`}>
              {asMd
                ? <BlogMarkdown text={m.content} streaming={live} />
                : (m.content || (live ? '正在等待模型响应…' : ''))}
            </div>
            {m.role === 'assistant' && !live && (m.model || m.status) ? (
              <div className="msg-meta">
                {m.model ? <span>模型 · {m.model}</span> : null}
                {m.status === 'mock' ? <span className="mock-tag">降级兜底</span> : null}
              </div>
            ) : null}
          </div>
        );
      })}
      <div ref={bottomRef} />
    </div>
  );
}