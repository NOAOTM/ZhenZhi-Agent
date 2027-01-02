import { Suspense } from 'react';
import { DiagramPanel } from '@/components/EnhancePanels';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';
import FigureBoard from '@/components/FigureBoard';

export default function FigurePage() {
  return (
    <Suspense><DiagramPanel />
      <><Workspace config={MODULES.figure} /><FigureBoard /></>
    </Suspense>
  );
}