import { Suspense } from 'react';
import { ChatEnhance } from '@/components/EnhancePanels';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function AgentPage() {
  return (
    <Suspense><section style={{border:"1px solid #dbe4f0",borderRadius:14,padding:16,margin:14,background:"#fbfdff"}}><h2>免费普惠 · 面向校内大学生与校外人员</h2><p>ZhenZhi-Agent 免费开放，不做付费墙，方便学习和生活：文献、图表、课程、美食与灵感一站搞定。商业前景在于用户规模与机构采用——先让更多人用起来，再与学校/机构合作落地。</p></section><ChatEnhance />
      <Workspace config={MODULES.agent} />
    </Suspense>
  );
}