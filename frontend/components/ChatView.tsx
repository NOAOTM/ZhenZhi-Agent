'use client';

import React, { useEffect, useRef, useState } from 'react';
import { ChatMessage } from '@/lib/api';
import { Icon } from './Icons';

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

export default function ChatView({ messages, streaming }: { messages: ChatMessage[]; streaming: boolean }) {
  const bottomRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages]);

  return (
    <div className="chat-view">
      {messages.map((m, i) => {
        const isLast = i === messages.length - 1;
        const live = streaming && isLast && m.role === 'assistant';
        return (
          <div key={i} className={`msg ${m.role}`}>
            {m.role === 'assistant' && m.reasoning ? (
              <ReasoningBox text={m.reasoning} live={live && !m.content} />
            ) : null}
            <div className={`msg-bubble ${live ? 'streaming-cursor' : ''}`}>
              {m.content || (live ? '正在等待模型响应…' : '')}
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