'use client';

import React from 'react';
import Link from 'next/link';
import dynamic from 'next/dynamic';
import { useParams } from 'next/navigation';
import { MORE_SKILLS } from '@/lib/modules';
import { Icon } from '@/components/Icons';
import SkillRunner from '@/components/skills/SkillRunner';
import DataChart from '@/components/skills/DataChart';
import Library from '@/components/skills/Library';
import TodayClass from '@/components/skills/TodayClass';
import KnowledgeBlog from '@/components/skills/KnowledgeBlog';
import FoodFeed from '@/components/skills/FoodFeed';
import InspirationLab from '@/components/skills/InspirationLab';
import ImageStudio from '@/components/skills/ImageStudio';
import Surface3D from '@/components/skills/Surface3D';

const PsHost = dynamic(() => import('@/components/ps/PsHost'), {
  ssr: false,
  loading: () => <div className="skill-page"><div className="skill-title">正在加载图像编辑器……</div></div>,
});

export default function SkillPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;

  switch (id) {
    case 'lit-guide': return <SkillRunner kind="lit-guide" />;
    case 'knowledge-front': return <KnowledgeBlog />;
    case 'food': return <FoodFeed />;
    case 'inspiration': return <InspirationLab />;
    case 'data-chart': return <DataChart />;
    case 'library': return <Library />;
    case 'today-class': return <TodayClass />;
    case 'image-studio': return <ImageStudio />;
    case 'surface-3d': return <Surface3D />;
    case 'my-ps': return <PsHost />;
  }

  const skill = MORE_SKILLS.find(s => s.id === id);
  return (
    <div className="skill-page">
      <span className="skill-icon"><Icon name="sparkle" size={28} /></span>
      <div className="skill-title">{skill?.label || '未知技能'}</div>
      <div className="skill-desc">未找到该技能对应的功能页。</div>
      <Link href="/" className="skill-back"><Icon name="arrow" size={14} /> 返回 Agent</Link>
    </div>
  );
}