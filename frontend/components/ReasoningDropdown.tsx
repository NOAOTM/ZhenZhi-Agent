'use client';

import React, { useRef, useState } from 'react';
import { REASONING_LEVELS } from '@/lib/modules';
import { Icon } from './Icons';
import Pop from './Pop';

export default function ReasoningDropdown({ level, onChange }: { level: string; onChange: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const current = REASONING_LEVELS.find(l => l.id === level) || REASONING_LEVELS[2];

  return (
    <div className="pop-anchor" ref={ref}>
      <button className="chip" type="button" onClick={() => setOpen(o => !o)}>
        <Icon name="agent" size={14} /> 推理 · {current.label}
        <Icon name="chevron" size={12} />
      </button>
      <Pop anchorRef={ref} open={open} onClose={() => setOpen(false)}>
        <div className="reason-title"><Icon name="agent" size={16} /> 选择推理强度</div>
        <div className="reason-grid">
          {REASONING_LEVELS.map(l => (
            <button
              key={l.id}
              type="button"
              className={`reason-opt ${l.id === level ? 'selected' : ''}`}
              onClick={() => { onChange(l.id); setOpen(false); }}
            >
              <div className="reason-label">{l.label}</div>
              <div className="reason-desc">{l.desc}</div>
              {l.id === level && <span className="reason-check"><Icon name="check" size={14} /></span>}
            </button>
          ))}
        </div>
      </Pop>
    </div>
  );
}