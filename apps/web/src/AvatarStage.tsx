import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { createLive2DAvatarController } from "@pda/live2d-adapter";
import type {
  AvatarControllerState,
  AvatarErrorCode,
  AvatarGazeTarget,
  AvatarMotionState,
  Live2DAvatarController,
} from "@pda/live2d-adapter";
import { effectiveExpressionIntensity, reduceExpressionPlan } from "./emotion.ts";
import type { ExpressionPlan } from "./emotion.ts";
import { subscribeLipSync } from "./lipSync.ts";
import { subscribeSpeechCue } from "./speechSync.ts";
import type { SpeechDirectionCue } from "./speechSync.ts";
import { useAvatarPreferences } from "./useAvatarPreferences";
import type { CharacterBundle } from "./characters";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import { resolveAvatarViewport } from "./avatarView";

const ERROR_COPY: Record<AvatarErrorCode, string> = {
  WEBGL_UNAVAILABLE: "이 브라우저에서 WebGL2 아바타 렌더를 시작할 수 없습니다. 텍스트 대화는 계속 사용할 수 있습니다.",
  MANIFEST_INVALID: "아바타 리깅 파일 형식을 확인할 수 없습니다.",
  ASSET_LOAD_FAILED: "아바타 모델 파일을 불러오지 못했습니다.",
  LICENSE_NOT_PERMITTED: "모델 경로 또는 라이선스·출처 정보가 올바르지 않아 아바타를 불러올 수 없습니다. 모델 경로와 라이선스·출처를 확인해 주세요.",
  RENDER_FAILED: "아바타 화면을 그리는 중 오류가 발생했습니다.",
};

export interface AvatarStageProps {
  readonly character?: CharacterBundle | null;
  readonly motionState: AvatarMotionState;
  readonly personaName: string;
  readonly expressionPlan?: ExpressionPlan | null;
  readonly expressionIntensity?: number;
  readonly voiceAvailable?: boolean;
  readonly externalGaze?: AvatarGazeTarget | null;
}

export function resolveAvatarGaze(
  reducedMotion: boolean,
  externalGaze: AvatarGazeTarget | null | undefined,
  reducedPlanGaze: AvatarGazeTarget,
): AvatarGazeTarget {
  if (!reducedMotion && externalGaze) return externalGaze;
  return reducedPlanGaze;
}

export function AvatarStage({
  character,
  motionState,
  personaName,
  expressionPlan = null,
  expressionIntensity = 1,
  voiceAvailable = true,
  externalGaze = null,
}: AvatarStageProps) {
  const { selectedModel: legacyModel, reducedMotion } = useAvatarPreferences();
  const selectedModel = useMemo(
    () => (character ? resolveCharacterAvatarModel(character) : legacyModel),
    [character, legacyModel],
  );
  const [reloadNonce, setReloadNonce] = useState(0);
  const [avatarState, setAvatarState] = useState<AvatarControllerState>({
    status: "idle",
    modelId: selectedModel.id,
    modelName: selectedModel.name,
    attribution: selectedModel.attribution,
    license: selectedModel.license,
    expression: "neutral",
    expressionIntensity: 1,
    motion: "idle",
    reducedMotion,
    playing: false,
    errorCode: null,
    errorMessage: null,
  });

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const controllerRef = useRef<Live2DAvatarController | null>(null);
  const initialReducedRef = useRef(reducedMotion);
  const pointerActiveRef = useRef(false);
  const reducedPlan = useMemo(
    () =>
      expressionPlan
        ? reduceExpressionPlan(expressionPlan, {
            voiceAvailable,
            motionAvailable: !reducedMotion,
          })
        : null,
    [expressionPlan, voiceAvailable, reducedMotion],
  );
  const reducedPlanRef = useRef<ExpressionPlan | null>(reducedPlan);
  reducedPlanRef.current = reducedPlan;
  const externalGazeRef = useRef<AvatarGazeTarget | null>(externalGaze ?? null);
  externalGazeRef.current = externalGaze ?? null;
  const expressionIntensityRef = useRef(expressionIntensity);
  expressionIntensityRef.current = expressionIntensity;
  const motionStateRef = useRef(motionState);
  motionStateRef.current = motionState;
  const activeCueRef = useRef<SpeechDirectionCue | null>(null);

  function applyCue(controller: Live2DAvatarController, cue: SpeechDirectionCue) {
    const intensity = Math.max(
      0,
      Math.min(1, cue.intensity * expressionIntensityRef.current),
    );
    controller.setExpression(cue.expression, intensity);
    controller.setMotion(cue.motion);
  }

  function restorePlan(controller: Live2DAvatarController) {
    const plan = reducedPlanRef.current;
    if (plan) {
      controller.setExpression(
        plan.expression,
        effectiveExpressionIntensity(plan, expressionIntensityRef.current),
      );
    }
    controller.setMotion(motionStateRef.current);
  }

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const controller = createLive2DAvatarController(canvas, {
      reducedMotion: initialReducedRef.current,
      autoPlay: true,
      resolveViewport: (target) =>
        target ? resolveAvatarViewport(target.width, target.height) : undefined,
    });
    controllerRef.current = controller;
    const unsubscribe = controller.subscribe((next) => setAvatarState(next));
    setAvatarState(controller.getState());
    if (activeCueRef.current) applyCue(controller, activeCueRef.current);

    return () => {
      unsubscribe();
      controller.dispose();
      controllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const stage = stageRef.current;
    const canvas = canvasRef.current;
    if (!stage || !canvas) return;

    const syncCanvasSize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const width = Math.max(1, Math.round(rect.width * dpr));
      const height = Math.max(1, Math.round(rect.height * dpr));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
    };

    syncCanvasSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncCanvasSize);
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller) return;
    const abort = new AbortController();
    void controller.load(selectedModel, { signal: abort.signal }).catch(() => {
      // Error state is emitted through controller.subscribe().
    });
    return () => abort.abort();
  }, [selectedModel, reloadNonce]);

  useEffect(() => {
    controllerRef.current?.setReducedMotion(reducedMotion);
  }, [reducedMotion]);

  useEffect(() => {
    if (activeCueRef.current) return;
    controllerRef.current?.setMotion(motionState);
  }, [motionState]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller || !reducedPlan || activeCueRef.current) return;
    controller.setExpression(
      reducedPlan.expression,
      effectiveExpressionIntensity(reducedPlan, expressionIntensity),
    );
    if (!pointerActiveRef.current) {
      controller.setGaze(resolveAvatarGaze(reducedMotion, externalGazeRef.current, reducedPlan.gaze));
    }
  }, [reducedPlan, expressionIntensity, avatarState.status, reducedMotion]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller || pointerActiveRef.current) return;
    const fallback = reducedPlanRef.current?.gaze ?? { x: 0, y: 0 };
    controller.setGaze(resolveAvatarGaze(reducedMotion, externalGaze, fallback));
  }, [externalGaze, reducedMotion, avatarState.status]);

  useEffect(() => {
    const unsubscribe = subscribeLipSync((input) => {
      controllerRef.current?.setLipSync(input);
    });
    return () => {
      unsubscribe();
      controllerRef.current?.setLipSync(null);
    };
  }, []);

  useEffect(() => {
    const unsubscribe = subscribeSpeechCue((cue) => {
      activeCueRef.current = cue;
      const controller = controllerRef.current;
      if (!controller) return;
      if (cue) applyCue(controller, cue);
      else restorePlan(controller);
    });
    return () => {
      unsubscribe();
      activeCueRef.current = null;
    };
  }, []);

  function handlePointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    if (reducedMotion) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    pointerActiveRef.current = true;
    const nx = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = -(((event.clientY - rect.top) / rect.height) * 2 - 1);
    controllerRef.current?.setGaze({ x: nx, y: ny });
  }

  function handlePointerLeave() {
    pointerActiveRef.current = false;
    const fallback = reducedPlanRef.current?.gaze ?? { x: 0, y: 0 };
    controllerRef.current?.setGaze(resolveAvatarGaze(reducedMotion, externalGazeRef.current, fallback));
  }

  const errorText = avatarState.errorCode ? ERROR_COPY[avatarState.errorCode] : null;
  const appliedIntensity = reducedPlan
    ? effectiveExpressionIntensity(reducedPlan, expressionIntensity)
    : avatarState.expressionIntensity;

  return (
    <section
      className="avatar-pane"
      aria-label="Live2D 아바타"
      data-avatar-status={avatarState.status}
      data-avatar-model={selectedModel.id}
      data-avatar-expression={avatarState.expression}
      data-expression-intensity={String(appliedIntensity)}
      data-voice-available={String(voiceAvailable)}
      data-character-id={character?.id}
      data-bundle-version={character?.version}
      data-reduced-motion={String(reducedMotion)}
    >
      <div
        ref={stageRef}
        className="avatar-stage"
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
      >
        <div className="avatar-render-area">
          <canvas
            ref={canvasRef}
            className="avatar-canvas"
            role="img"
            aria-label={`${personaName} 아바타 (${selectedModel.name})`}
          />

          {avatarState.status === "loading" && (
            <div className="avatar-overlay" aria-live="polite">
              <p>아바타 불러오는 중…</p>
            </div>
          )}

          {avatarState.status === "error" && (
            <div className="avatar-overlay avatar-error" role="alert">
              {selectedModel.avatarUrl && (
                <img
                  className="avatar-fallback-portrait"
                  src={selectedModel.avatarUrl}
                  alt={`${selectedModel.name} 대체 초상화`}
                />
              )}
              <p className="avatar-error-title">아바타 초기화에 실패했습니다</p>
              <p className="avatar-error-detail">{errorText}</p>
              {avatarState.errorCode && (
                <code className="avatar-error-code">{avatarState.errorCode}</code>
              )}
              <button type="button" onClick={() => setReloadNonce((n) => n + 1)}>
                아바타 다시 불러오기
              </button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
