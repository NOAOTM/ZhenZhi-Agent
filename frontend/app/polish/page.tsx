import { Suspense } from 'react';
import { PolishEnhance } from '@/components/EnhancePanels';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function PolishPage() {
  return (
    <Suspense><PolishEnhance />
      <Workspace config={MODULES.polish} />
    </Suspense>
  );
}