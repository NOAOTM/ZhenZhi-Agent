import { Suspense } from 'react';
import { TranslateEnhance } from '@/components/EnhancePanels';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';

export default function TranslatePage() {
  return (
    <Suspense><TranslateEnhance />
      <Workspace config={MODULES.translate} />
    </Suspense>
  );
}