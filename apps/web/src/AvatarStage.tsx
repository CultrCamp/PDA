import { useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, ReactNode } from "react";
import { createLive2DAvatarController } from "@pda/live2d-adapter";
import type {
  AvatarControllerState,
  AvatarErrorCode,
  AvatarExpressionId,
  AvatarModelSource,
  AvatarMotionState,
  Live2DAvatarController,
} from "@pda/live2d-adapter";
import { EXPRESSION_OPTIONS, USER_AVATAR_MODELS } from "./avatarModels";
import { useAutoHideChrome } from "./useAutoHideChrome";

const ERROR_COPY: Record<AvatarErrorCode, string> = {
  WEBGL_UNAVAILABLE: "이 브라우저에서 WebGL2 아바타 렌더를 시작할 수 없습니다. 텍스트 대화는 계속 사용할 수 있습니다.",
  MANIFEST_INVALID: "아바타 리깅 파일 형식을 확인할 수 없습니다.",
  ASSET_LOAD_FAILED: "아바타 모델 파일을 불러오지 못했습니다.",
  LICENSE_NOT_PERMITTED: "허용되지 않은 아바타 모델은 불러올 수 없습니다.",
  RENDER_FAILED: "아바타 화면을 그리는 중 오류가 발생했습니다.",
};

function readInitialReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export interface AvatarStageProps {
  readonly overlayControls?: ReactNode;
  readonly motionState: AvatarMotionState;
  readonly personaName: string;
  readonly captionAbove?: ReactNode;
  readonly captionBelow?: ReactNode;
  readonly captionsHidden?: boolean;
}

export function AvatarStage({ overlayControls, motionState, personaName, captionAbove, captionBelow, captionsHidden = false }: AvatarStageProps) {
  const controlsChrome = useAutoHideChrome("bottom");
  const [selectedId, setSelectedId] = useState<string>(USER_AVATAR_MODELS[0].id);
  const [reducedMotion, setReducedMotion] = useState<boolean>(readInitialReducedMotion);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [avatarState, setAvatarState] = useState<AvatarControllerState>({
    status: "idle",
    modelId: USER_AVATAR_MODELS[0].id,
    modelName: USER_AVATAR_MODELS[0].name,
    attribution: USER_AVATAR_MODELS[0].attribution,
    license: USER_AVATAR_MODELS[0].license,
    expression: "neutral",
    expressionIntensity: 1,
    motion: "idle",
    reducedMotion: readInitialReducedMotion(),
    playing: false,
    errorCode: null,
    errorMessage: null,
  });

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const controllerRef = useRef<Live2DAvatarController | null>(null);
  const initialReducedRef = useRef(reducedMotion);

  const selectedModel: AvatarModelSource =
    USER_AVATAR_MODELS.find((model) => model.id === selectedId) ?? USER_AVATAR_MODELS[0];

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (event: MediaQueryListEvent) => setReducedMotion(event.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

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

  function handlePointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    if (reducedMotion) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = -(((event.clientY - rect.top) / rect.height) * 2 - 1);
    controllerRef.current?.setGaze({ x: nx, y: ny });
  }

  function handlePointerLeave() {
    controllerRef.current?.setGaze({ x: 0, y: 0 });
  }

  function selectExpression(expressionId: AvatarExpressionId) {
    controllerRef.current?.setExpression(expressionId, 1);
  }

  const errorText = avatarState.errorCode ? ERROR_COPY[avatarState.errorCode] : null;

  return (
    <section
      className="avatar-pane"
      aria-label="Live2D 아바타"
      data-avatar-status={avatarState.status}
      data-avatar-model={selectedModel.id}
      data-reduced-motion={String(reducedMotion)}
    >
      <div
        ref={stageRef}
        className="avatar-stage"
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
      >
        <div id="caption-above" className="caption-above" aria-hidden={captionsHidden} data-hidden={captionsHidden}>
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
        <div id="caption-below" className="caption-below" aria-hidden={captionsHidden} data-hidden={captionsHidden}>
          {captionBelow}
        </div>
      </div>

      <div
        className="chrome-collapse"
        data-chrome="bottom"
        data-shown={controlsChrome.shown}
        ref={controlsChrome.wrapperRef}
      >
        <div className="avatar-controls" ref={controlsChrome.contentRef}>
          <div className="avatar-control-row">
            <div className="avatar-model-switcher" role="group" aria-label="허용된 아바타 모델">
              {USER_AVATAR_MODELS.map((model) => (
                <button
                  key={model.id}
                  type="button"
                  className="chip"
                  aria-pressed={selectedModel.id === model.id}
                  onClick={() => setSelectedId(model.id)}
                >
                  {model.name}
                </button>
              ))}
            </div>

            <button
              type="button"
              className="chip"
              aria-pressed={reducedMotion}
              onClick={() => setReducedMotion((previous) => !previous)}
            >
              {reducedMotion ? "모션 감소 켜짐" : "모션 감소"}
            </button>
          </div>

          <div className="avatar-expressions" role="group" aria-label="기본 표정">
            {EXPRESSION_OPTIONS.map((option) => (
              <button
                key={option.id}
                type="button"
                className="chip chip-sm"
                aria-pressed={avatarState.expression === option.id}
                disabled={avatarState.status !== "ready"}
                onClick={() => selectExpression(option.id)}
              >
                {option.label}
              </button>
            ))}
          </div>

          <p className="avatar-attribution">
            {selectedModel.name} · {selectedModel.attribution} · {selectedModel.license}
          </p>
        </div>
      </div>
    </section>
  );
}
