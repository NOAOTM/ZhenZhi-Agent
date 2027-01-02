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
import ImageStudio from '@/components/skills/ImageStudio';
import { LiteraturePanel, NewsPanel, FoodPanel, Chart2DPanel, CoursePanel, ImageEnhance, PptEditor } from '@/components/EnhancePanels';

const PsHost = dynamic(() => import('@/components/ps/PsHost'), {
  ssr: false,
  loading: () => <div className="skill-page"><div className="skill-title">正在加载图像编辑器……</div></div>,
});

export default function SkillPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;

  switch (id) {
    case 'lit-guide': return <div><PptEditor initial={[{title:'文献讲解',body:'在下方生成讲解后，把标题与要点填到这里，选模板在线改字并重新导出。'},{title:'核心结论',body:''},{title:'讨论与展望',body:''}]} /><SkillRunner kind="lit-guide" /></div>;
    case 'food': return <div><FoodPanel /><FoodFeed /></div>;
    case 'inspiration': return <div><NewsPanel /></div>;
    case 'data-chart': return <div><Chart2DPanel /><DataChart /></div>;
    case 'library': return <div><LiteraturePanel /><h3 style={{margin:'18px 0 6px'}}>我的文献（上传管理）</h3><Library /></div>;
    case 'today-class': return <div><CoursePanel /><TodayClass /></div>;
    case 'image-studio': return <div><ImageEnhance /><ImageStudio /></div>;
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