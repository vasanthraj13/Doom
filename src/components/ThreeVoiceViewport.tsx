import { useEffect, useRef, useState } from 'react';
import { mountThreeVoiceScene, VoiceSceneController } from '../lib/threeVoiceScene';
import type { AssistantStatus } from '../types';

interface ThreeVoiceViewportProps {
  status: AssistantStatus;
  getLevels: () => { input: number; output: number };
  resetSignal: number;
}

export function ThreeVoiceViewport({
  status,
  getLevels,
  resetSignal,
}: ThreeVoiceViewportProps) {
  const mountRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<VoiceSceneController | null>(null);
  const [contextLost, setContextLost] = useState(false);

  const getLevelsRef = useRef(getLevels);
  getLevelsRef.current = getLevels;

  useEffect(() => {
    const container = mountRef.current;
    if (!container) return;

    const controller = mountThreeVoiceScene(
      container,
      () => setContextLost(true),
      () => setContextLost(false)
    );
    controller.setLevelGetter(() => getLevelsRef.current());
    controllerRef.current = controller;

    return () => {
      controller.dispose();
      controllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    controllerRef.current?.setStatus(status);
  }, [status]);

  useEffect(() => {
    if (resetSignal > 0) {
      controllerRef.current?.resetCamera();
    }
  }, [resetSignal]);

  return (
    <div className="relative h-full w-full overflow-hidden bg-[#020805]">
      <div ref={mountRef} className="h-full w-full" />
      {contextLost && (
        <div className="absolute inset-0 z-20 flex items-center justify-center bg-[#020805]/95 p-6 text-center">
          <div className="hud-frame max-w-sm rounded-lg p-6">
            <h2 className="font-display text-base font-semibold text-emerald-100">
              3D Context Interrupted
            </h2>
            <p className="mt-2 text-xs text-slate-400">
              WebGL context was temporarily suspended by the browser. Voice audio remains active and graphics will resume automatically.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
