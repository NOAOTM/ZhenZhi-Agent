import { Suspense } from 'react';
import Workspace from '@/components/Workspace';
import { MODULES } from '@/lib/modules';
import FigureBoard from '@/components/FigureBoard';

export default function FigurePage() {
  return (
    <Suspense>
      <><Workspace config={MODULES.figure} /><FigureBoard /></>
    </Suspense>
  );
}