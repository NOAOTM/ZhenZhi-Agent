import { Suspense } from 'react';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function PolishPage() {
  return (
    <Suspense>
      <Workspace config={MODULES.polish} />
    </Suspense>
  );
}