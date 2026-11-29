import { Suspense } from 'react';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function TranslatePage() {
  return (
    <Suspense>
      <Workspace config={MODULES.translate} />
    </Suspense>
  );
}