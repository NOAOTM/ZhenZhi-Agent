import { Suspense } from 'react';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function AgentPage() {
  return (
    <Suspense>
      <Workspace config={MODULES.agent} />
    </Suspense>
  );
}