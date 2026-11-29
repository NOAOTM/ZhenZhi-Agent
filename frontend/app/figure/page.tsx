import { Suspense } from 'react';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function FigurePage() {
  return (
    <Suspense>
      <Workspace config={MODULES.figure} />
    </Suspense>
  );
}