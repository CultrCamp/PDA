import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, ReactNode } from "react";
import { createLive2DAvatarController } from "@pda/live2d-adapter";
import type {
  AvatarControllerState,
  AvatarErrorCode,
  AvatarMotionState,
  Live2DAvatarController,
} from "@pda/live2d-adapter";
import { effectiveExpressionIntensity, reduceExpressionPlan } from "./emotion.ts";
import type { ExpressionPlan } from "./emotion.ts";
import { subscribeLipSync } from "./lipSync.ts";
import { useAvatarPreferences } from "./useAvatarPreferences";
import type { CharacterBundle } from "./characters";
import { getAvatarModelById } from "./avatarPreferences";

const ERROR_COPY: Record<AvatarErrorCode, string> = {
  WEBGL_UNAVAILABLE: "이 브라우저에서 WebGL2 아바타 렌더를 시작할 수 없습니다. 텍스트 대화는 계속 사용할 수 있습니다.",
  MANIFEST_INVALID: "아바타 리깅 파일 형식을 확인할 수 없습니다.",
  ASSET_LOAD_FAILED: "아바타 모델 파일을 불러오지 못했습니다.",
  LICENSE_NOT_PERMITTED: "허용되지 않은 아바타 모델은 불러올 수 없습니다.",
  RENDER_FAILED: "아바타 화면을 그리는 중 오류가 발생했습니다.",
};

export interface AvatarStageProps {
  readonly character?: CharacterBundle | null;
  readonly overlayControls?: ReactNode;
  readonly motionState: AvatarMotionState;
  readonly personaName: string;
  readonly captionAbove?: ReactNode;
  readonly captionBelow?: ReactNode;
  readonly expressionPlan?: ExpressionPlan | null;
  readonly expressionIntensity?: number;
  readonly voiceAvailable?: boolean;
}

export function AvatarStage({
  character,
  overlayControls,
  motionState,
  personaName,
  captionAbove,
  captionBelow,
  expressionPlan = null,
  expressionIntensity = 1,
  voiceAvailable = true,
}: AvatarStageProps) {
  const { selectedModel: legacyModel, reducedMotion } = useAvatarPreferences();
  const model = character ? getAvatarModelById(character.live2d.model_id) : legacyModel;
  const selectedModel = useMemo(() => character ? { ...model, rigUrl: character.live2d.rig_path } : model,
    [model, character?.live2d.rig_path]);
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

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const controller = createLive2DAvatarController(canvas, {
      reducedMotion: initialReducedRef.current,
      autoPlay: true,
    });
    controllerRef.current = controller;
    const unsubscribe = controller.subscribe((next) => setAvatarState(next));
    setAvatarState(controller.getState());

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
    controllerRef.current?.setMotion(motionState);
  }, [motionState]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller || !reducedPlan) return;
    controller.setExpression(
      reducedPlan.expression,
      effectiveExpressionIntensity(reducedPlan, expressionIntensity),
    );
    if (!pointerActiveRef.current) {
      controller.setGaze(reducedPlan.gaze);
    }
  }, [reducedPlan, expressionIntensity, avatarState.status]);

  useEffect(() => {
    const unsubscribe = subscribeLipSync((input) => {
      controllerRef.current?.setLipSync(input);
    });
    return () => {
      unsubscribe();
      controllerRef.current?.setLipSync(null);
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
    controllerRef.current?.setGaze(reducedPlanRef.current?.gaze ?? { x: 0, y: 0 });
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
        <div id="caption-above" className="caption-above">
          {captionAbove}
        </div>
        <div className="avatar-render-area">
          {overlayControls}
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
        <div id="caption-below" className="caption-below">
          {captionBelow}
        </div>
      </div>
    </section>
  );
}
