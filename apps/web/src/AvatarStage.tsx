import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { AvatarAdapterError, createLive2DAvatarController } from "@pda/live2d-adapter";
import type {
  AvatarControllerState,
  AvatarErrorCode,
  AvatarGazeTarget,
  AvatarModelSource,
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
import { resolveCharacterDisplayName } from "./avatarModels";
import {
  AVATAR_ZOOM_STEP,
  clampAvatarViewport,
  clearStoredAvatarViewport,
  panAvatarViewport,
  readStoredAvatarViewport,
  resolveEffectiveAvatarViewport,
  writeStoredAvatarViewport,
  zoomAvatarViewport,
} from "./avatarView";
import type { StoredAvatarViewport } from "./avatarView";
import { ResetViewIcon, ZoomInIcon, ZoomOutIcon } from "./ui/icons";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

const ERROR_COPY_KEYS: Record<AvatarErrorCode, MessageKey> = {
  WEBGL_UNAVAILABLE: "avatar.error.webglUnavailable",
  MANIFEST_INVALID: "avatar.error.manifestInvalid",
  ASSET_LOAD_FAILED: "avatar.error.assetLoadFailed",
  LICENSE_NOT_PERMITTED: "avatar.error.licenseNotPermitted",
  RENDER_FAILED: "avatar.error.renderFailed",
};

function modelKey(model: AvatarModelSource): string {
  return `${model.id}|${model.rigUrl}`;
}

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

interface DragState {
  readonly pointerId: number;
  readonly startX: number;
  readonly startY: number;
  readonly base: StoredAvatarViewport;
}

type SwapState =
  | { readonly status: "idle" }
  | { readonly status: "loading"; readonly targetId: string; readonly targetKey: string }
  | {
      readonly status: "error";
      readonly targetId: string;
      readonly targetKey: string;
      readonly code: AvatarErrorCode;
      readonly message: string | null;
    };

export function AvatarStage({
  character,
  motionState,
  personaName,
  expressionPlan = null,
  expressionIntensity = 1,
  voiceAvailable = true,
  externalGaze = null,
}: AvatarStageProps) {
  const { t, locale } = useI18n();
  const { selectedModel: legacyModel, reducedMotion } = useAvatarPreferences();
  const selectedModel = useMemo(
    () => (character ? resolveCharacterAvatarModel(character) : legacyModel),
    [character, legacyModel],
  );
  const selectedKey = modelKey(selectedModel);
  const selectedModelRef = useRef(selectedModel);
  selectedModelRef.current = selectedModel;
  const [reloadNonce, setReloadNonce] = useState(0);
  const [swapRetryNonce, setSwapRetryNonce] = useState(0);
  const [activeSlot, setActiveSlot] = useState<"a" | "b">("a");
  const [activeModelKey, setActiveModelKey] = useState(selectedKey);
  const [activeModelId, setActiveModelId] = useState(selectedModel.id);
  const [activeModelName, setActiveModelName] = useState(selectedModel.name);
  const [swapState, setSwapState] = useState<SwapState>({ status: "idle" });
  const [storedViewport, setStoredViewport] = useState<StoredAvatarViewport | null>(() =>
    readStoredAvatarViewport(),
  );
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 });
  const [dragging, setDragging] = useState(false);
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

  const primaryCanvasRef = useRef<HTMLCanvasElement>(null);
  const secondaryCanvasRef = useRef<HTMLCanvasElement>(null);
  const renderAreaRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const controllerRef = useRef<Live2DAvatarController | null>(null);
  const activeControllerRef = useRef<Live2DAvatarController | null>(null);
  const candidateControllerRef = useRef<Live2DAvatarController | null>(null);
  const mountedRef = useRef(true);
  const reducedMotionRef = useRef(reducedMotion);
  reducedMotionRef.current = reducedMotion;
  const pointerActiveRef = useRef(false);
  const storedViewportRef = useRef<StoredAvatarViewport | null>(storedViewport);
  const dragRef = useRef<DragState | null>(null);
  const initialRequestRef = useRef<{ key: string; nonce: number } | null>(null);
  const effectiveViewport = useMemo(
    () => resolveEffectiveAvatarViewport(stageSize.width, stageSize.height, storedViewport),
    [stageSize.width, stageSize.height, storedViewport],
  );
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

  function createController(canvas: HTMLCanvasElement | null): Live2DAvatarController {
    const controller = createLive2DAvatarController(canvas, {
      reducedMotion: reducedMotionRef.current,
      autoPlay: true,
      resolveViewport: (target) => {
        const rect = target?.getBoundingClientRect();
        return resolveEffectiveAvatarViewport(
          rect?.width ?? 0,
          rect?.height ?? 0,
          storedViewportRef.current,
        ).viewport;
      },
    });
    controller.subscribe((next) => {
      if (controllerRef.current === controller) setAvatarState(next);
    });
    return controller;
  }

  function applyCanvasSizes(width: number, height: number) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const pixelWidth = Math.max(1, Math.round(width * dpr));
    const pixelHeight = Math.max(1, Math.round(height * dpr));
    for (const canvas of [primaryCanvasRef.current, secondaryCanvasRef.current]) {
      if (!canvas) continue;
      if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
        canvas.width = pixelWidth;
        canvas.height = pixelHeight;
      }
    }
  }

  useEffect(() => {
    mountedRef.current = true;
    const canvas = primaryCanvasRef.current;
    if (!canvas) return;
    const controller = createController(canvas);
    controllerRef.current = controller;
    activeControllerRef.current = controller;
    setAvatarState(controller.getState());
    if (activeCueRef.current) applyCue(controller, activeCueRef.current);

    return () => {
      mountedRef.current = false;
      candidateControllerRef.current?.dispose();
      candidateControllerRef.current = null;
      controllerRef.current?.dispose();
      controllerRef.current = null;
      activeControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const area = renderAreaRef.current;
    if (!area) return;

    const syncCanvasSize = () => {
      const rect = area.getBoundingClientRect();
      applyCanvasSizes(rect.width, rect.height);
      setStageSize((prev) =>
        prev.width === rect.width && prev.height === rect.height
          ? prev
          : { width: rect.width, height: rect.height },
      );
    };

    syncCanvasSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncCanvasSize);
    observer.observe(area);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const area = renderAreaRef.current;
    if (!area) return;
    const rect = area.getBoundingClientRect();
    applyCanvasSizes(rect.width, rect.height);
  }, [activeSlot]);

  const isReady = avatarState.status === "ready";

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller) return;
    const targetModel = selectedModelRef.current;
    if (isReady) {
      if (selectedKey === activeModelKey) {
        if (activeModelId !== targetModel.id) setActiveModelId(targetModel.id);
        if (activeModelName !== targetModel.name) setActiveModelName(targetModel.name);
        setSwapState((previous) =>
          previous.status === "idle" ? previous : { status: "idle" },
        );
      }
      return;
    }
    const request = initialRequestRef.current;
    const sameRequest = request?.key === selectedKey && request?.nonce === reloadNonce;
    if (avatarState.status === "error" && sameRequest) return;
    initialRequestRef.current = { key: selectedKey, nonce: reloadNonce };
    setActiveModelKey(selectedKey);
    setActiveModelId(targetModel.id);
    setActiveModelName(targetModel.name);
    setSwapState({ status: "idle" });
    const abort = new AbortController();
    void controller.load(targetModel, { signal: abort.signal }).catch(() => {
      // Error state is emitted through controller.subscribe().
    });
    return () => abort.abort();
  }, [selectedKey, reloadNonce, isReady, activeModelKey]);

  useEffect(() => {
    if (!isReady || selectedKey === activeModelKey) return;
    const targetModel = selectedModelRef.current;
    const targetKey = selectedKey;
    const otherSlot = activeSlot === "a" ? "b" : "a";
    const candidateCanvas =
      otherSlot === "a" ? primaryCanvasRef.current : secondaryCanvasRef.current;
    if (!candidateCanvas) return;
    const abort = new AbortController();
    let cancelled = false;
    let candidate: Live2DAvatarController | null = null;

    const failCandidate = (code: AvatarErrorCode, message: string | null) => {
      candidate?.dispose();
      if (candidate && candidateControllerRef.current === candidate) {
        candidateControllerRef.current = null;
      }
      candidate = null;
      if (!mountedRef.current) return;
      setSwapState({
        status: "error",
        targetId: targetModel.id,
        targetKey,
        code,
        message,
      });
    };

    setSwapState({ status: "loading", targetId: targetModel.id, targetKey });
    const activeCandidate = createController(candidateCanvas);
    candidate = activeCandidate;
    candidateControllerRef.current = activeCandidate;
    void activeCandidate.load(targetModel, { signal: abort.signal }).then(
      () => {
        if (cancelled || abort.signal.aborted) return;
        const nextState = activeCandidate.getState();
        if (nextState.status !== "ready") {
          failCandidate(
            nextState.errorCode ?? "ASSET_LOAD_FAILED",
            nextState.errorMessage,
          );
          return;
        }
        const previous = controllerRef.current;
        controllerRef.current = activeCandidate;
        activeControllerRef.current = activeCandidate;
        if (candidateControllerRef.current === activeCandidate) {
          candidateControllerRef.current = null;
        }
        activeCandidate.setReducedMotion(reducedMotionRef.current);
        if (activeCueRef.current) applyCue(activeCandidate, activeCueRef.current);
        else restorePlan(activeCandidate);
        const fallback = reducedPlanRef.current?.gaze ?? { x: 0, y: 0 };
        activeCandidate.setGaze(
          resolveAvatarGaze(
            reducedMotionRef.current,
            externalGazeRef.current,
            fallback,
          ),
        );
        setAvatarState(activeCandidate.getState());
        setActiveSlot(otherSlot);
        setActiveModelKey(targetKey);
        setActiveModelId(targetModel.id);
        setActiveModelName(targetModel.name);
        setSwapState({ status: "idle" });
        if (previous && previous !== activeCandidate) previous.dispose();
      },
      (error: unknown) => {
        if (cancelled || abort.signal.aborted) return;
        if (error instanceof AvatarAdapterError) {
          failCandidate(error.code, error.message);
        } else {
          failCandidate(
            "ASSET_LOAD_FAILED",
            error instanceof Error ? error.message : null,
          );
        }
      },
    );

    return () => {
      cancelled = true;
      abort.abort();
      if (candidate && candidateControllerRef.current === candidate) {
        candidate.dispose();
        candidateControllerRef.current = null;
      }
    };
  }, [isReady, selectedKey, activeModelKey, swapRetryNonce, activeSlot]);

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

  function updateStoredViewport(next: StoredAvatarViewport | null) {
    storedViewportRef.current = next;
    setStoredViewport(next);
  }

  function currentBaseViewport(rect?: DOMRect): StoredAvatarViewport {
    const fallbackRect = stageRef.current?.getBoundingClientRect();
    const width =
      rect && rect.width > 0 ? rect.width : (fallbackRect?.width ?? stageSize.width);
    const height =
      rect && rect.height > 0 ? rect.height : (fallbackRect?.height ?? stageSize.height);
    return clampAvatarViewport(
      resolveEffectiveAvatarViewport(width, height, storedViewportRef.current).viewport,
    );
  }

  function handlePointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || reducedMotion || avatarState.status !== "ready") return;
    const target = event.target as Element | null;
    if (target?.closest?.(".avatar-viewport-controls")) return;
    if (target?.closest?.(".avatar-swap-error")) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      base: currentBaseViewport(rect),
    };
    pointerActiveRef.current = true;
    setDragging(true);
    controllerRef.current?.setGaze(reducedPlanRef.current?.gaze ?? { x: 0, y: 0 });
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // Pointer capture may be unavailable in synthetic environments.
    }
  }

  function handlePointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (drag) {
      if (drag.pointerId !== event.pointerId) return;
      const rect = event.currentTarget.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const deltaX = ((event.clientX - drag.startX) / rect.width) * 2;
      const deltaY = -((event.clientY - drag.startY) / rect.height) * 2;
      updateStoredViewport(panAvatarViewport(drag.base, deltaX, deltaY));
      return;
    }
    if (reducedMotion) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    pointerActiveRef.current = true;
    const nx = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = -(((event.clientY - rect.top) / rect.height) * 2 - 1);
    controllerRef.current?.setGaze({ x: nx, y: ny });
  }

  function handlePointerEnd(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;
    setDragging(false);
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      // Ignore capture release failures.
    }
    const finalViewport = storedViewportRef.current;
    if (finalViewport) {
      writeStoredAvatarViewport(finalViewport);
    }
    pointerActiveRef.current = false;
    const fallback = reducedPlanRef.current?.gaze ?? { x: 0, y: 0 };
    controllerRef.current?.setGaze(resolveAvatarGaze(reducedMotion, externalGazeRef.current, fallback));
  }

  function handlePointerLeave() {
    if (dragRef.current) return;
    pointerActiveRef.current = false;
    controllerRef.current?.setGaze(reducedPlanRef.current?.gaze ?? { x: 0, y: 0 });
  }

  function applyZoom(factor: number) {
    const next = writeStoredAvatarViewport(
      zoomAvatarViewport(currentBaseViewport(), factor),
    );
    updateStoredViewport(next);
  }

  function resetViewport() {
    clearStoredAvatarViewport();
    updateStoredViewport(null);
  }

  const errorText = avatarState.errorCode
    ? t(ERROR_COPY_KEYS[avatarState.errorCode])
    : null;
  const appliedIntensity = reducedPlan
    ? effectiveExpressionIntensity(reducedPlan, expressionIntensity)
    : avatarState.expressionIntensity;
  const appliedViewport = effectiveViewport.viewport;
  const pendingModel =
    swapState.status === "loading" || swapState.status === "error"
      ? swapState.targetId
      : undefined;
  const swapErrorCode = swapState.status === "error" ? swapState.code : undefined;
  const avatarErrorCode =
    swapErrorCode ?? (avatarState.status === "error" ? avatarState.errorCode ?? undefined : undefined);
  const activeModelDisplayName = resolveCharacterDisplayName(activeModelName, {
    modelId: activeModelId,
    locale,
  });
  const selectedModelDisplayName = resolveCharacterDisplayName(
    selectedModel.name,
    { modelId: selectedModel.id, locale },
  );
  const canvasLabel = t("avatar.canvas.label", {
    persona: personaName,
    model: activeModelDisplayName,
  });

  return (
    <section
      className="avatar-pane"
      aria-label={t("avatar.stage.aria")}
      data-avatar-status={avatarState.status}
      data-avatar-model={activeModelId}
      data-avatar-pending-model={pendingModel}
      data-avatar-error={avatarErrorCode}
      data-avatar-expression={avatarState.expression}
      data-expression-intensity={String(appliedIntensity)}
      data-voice-available={String(voiceAvailable)}
      data-character-id={character?.id}
      data-bundle-version={character?.version}
      data-reduced-motion={String(reducedMotion)}
      data-avatar-zoom={String(appliedViewport?.zoom ?? 1)}
      data-avatar-pan-x={String(appliedViewport?.panX ?? 0)}
      data-avatar-pan-y={String(appliedViewport?.panY ?? 0)}
      data-avatar-viewport-source={effectiveViewport.source}
    >
      <div
        ref={stageRef}
        className="avatar-stage"
        data-dragging={String(dragging)}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        onPointerLeave={handlePointerLeave}
      >
        <div ref={renderAreaRef} className="avatar-render-area">
          <canvas
            ref={primaryCanvasRef}
            className={activeSlot === "a" ? "avatar-canvas" : "avatar-canvas-candidate"}
            {...(activeSlot === "a"
              ? { role: "img", "aria-label": canvasLabel }
              : { "aria-hidden": true })}
          />
          <canvas
            ref={secondaryCanvasRef}
            className={activeSlot === "b" ? "avatar-canvas" : "avatar-canvas-candidate"}
            {...(activeSlot === "b"
              ? { role: "img", "aria-label": canvasLabel }
              : { "aria-hidden": true })}
          />

          {avatarState.status === "loading" && (
            <div className="avatar-overlay" aria-live="polite">
              <p>{t("avatar.loading")}</p>
            </div>
          )}

          {avatarState.status === "error" && (
            <div
              className="avatar-overlay avatar-error"
              role="alert"
              data-error-code={avatarState.errorCode ?? undefined}
            >
              {selectedModel.avatarUrl && (
                <img
                  className="avatar-fallback-portrait"
                  src={selectedModel.avatarUrl}
                  alt={t("avatar.fallbackPortraitAlt", {
                    name: selectedModelDisplayName,
                  })}
                />
              )}
              <p className="avatar-error-title">{t("avatar.error.title")}</p>
              <p className="avatar-error-detail">{errorText}</p>
              <button type="button" onClick={() => setReloadNonce((n) => n + 1)}>
                {t("avatar.error.reload")}
              </button>
            </div>
          )}

          {avatarState.status === "ready" && swapState.status === "loading" && (
            <div
              className="avatar-swap-status"
              role="status"
              style={{
                position: "absolute",
                left: 12,
                top: 12,
                zIndex: 2,
                padding: "4px 8px",
                borderRadius: 8,
                border: "1px solid var(--color-border)",
                background: "var(--color-overlay-bg)",
                color: "var(--color-text)",
                fontSize: 12,
                pointerEvents: "none",
              }}
            >
              {t("avatar.swap.loading")}
            </div>
          )}

          {avatarState.status === "ready" && swapState.status === "error" && (
            <div
              className="avatar-swap-error"
              role="alert"
              data-error-code={swapState.code}
            >
              <span>
                {t(ERROR_COPY_KEYS[swapState.code] ?? "avatar.swap.error")}
              </span>
              <button
                type="button"
                onClick={() => setSwapRetryNonce((n) => n + 1)}
              >
                {t("avatar.swap.retry")}
              </button>
            </div>
          )}

          {avatarState.status === "ready" && (
            <div className="avatar-viewport-controls" role="group" aria-label={t("avatar.viewport.groupAria")}>
              <button
                type="button"
                className="avatar-viewport-control"
                aria-label={t("avatar.viewport.zoomOut")}
                onClick={() => applyZoom(1 / AVATAR_ZOOM_STEP)}
              >
                <ZoomOutIcon />
              </button>
              <button
                type="button"
                className="avatar-viewport-control"
                aria-label={t("avatar.viewport.zoomIn")}
                onClick={() => applyZoom(AVATAR_ZOOM_STEP)}
              >
                <ZoomInIcon />
              </button>
              <button
                type="button"
                className="avatar-viewport-control"
                aria-label={t("avatar.viewport.reset")}
                onClick={resetViewport}
              >
                <ResetViewIcon />
              </button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
