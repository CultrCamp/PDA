import {
  EXPRESSION_PRESETS,
  Live2DPhysicsEngine,
  Live2DWebGLRenderer,
  createDefaultParams,
  createDefaultPhysicsConfig,
  createDefaultRenderOptions,
  parseRigManifest,
  resolveRigAssetUrl,
} from "banana-live2d-player";
import type {
  CharacterId,
  CharacterRenderConfig,
  ParamId,
  ParamValues,
  RigManifest,
} from "banana-live2d-player";
import { clamp, resolveLipSync, sampleMotionState } from "./motion.ts";
import type { ResolvedLipSync } from "./motion.ts";
import { mergeRenderOptions } from "./framing.ts";
import { assertPermittedModelSource } from "./policy.ts";
import { AvatarAdapterError } from "./types.ts";
import type {
  AvatarControllerState,
  AvatarErrorCode,
  AvatarExpressionId,
  AvatarFrameSnapshot,
  AvatarGazeTarget,
  AvatarModelSource,
  AvatarMotionState,
  AvatarRenderConfig,
  AvatarRendererPort,
  LipSyncInput,
  Live2DAvatarController,
  Live2DAvatarControllerOptions,
} from "./types.ts";

function isAbortError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true;
  return error instanceof Error && error.name === "AbortError";
}

function toVendorRenderConfig(config?: AvatarRenderConfig): CharacterRenderConfig | undefined {
  if (!config?.bangsShadow) return undefined;
  return {
    bangsShadow: {
      alpha: config.bangsShadow.alpha,
      offsetY: config.bangsShadow.offsetY,
    },
  };
}

function defaultRendererFactory(canvas: HTMLCanvasElement | null): AvatarRendererPort {
  if (!canvas) {
    throw new AvatarAdapterError("WEBGL_UNAVAILABLE", "Canvas element is required for WebGL2 rendering.");
  }
  let webglRenderer: Live2DWebGLRenderer;
  try {
    webglRenderer = new Live2DWebGLRenderer(canvas);
  } catch (error) {
    throw new AvatarAdapterError(
      "WEBGL_UNAVAILABLE",
      error instanceof Error ? error.message : "Failed to initialize WebGL2 renderer.",
      error,
    );
  }

  const baseRenderOptions = createDefaultRenderOptions();
  return {
    loadRig(manifest, renderConfig, signal) {
      return webglRenderer.loadRig(
        manifest as RigManifest,
        toVendorRenderConfig(renderConfig),
        signal,
      );
    },
    updatePartState(partStates) {
      webglRenderer.updatePartState(partStates);
    },
    render(params, options) {
      const renderOpts = mergeRenderOptions(
        baseRenderOptions,
        options.viewport,
        options.timeSec,
      );
      webglRenderer.render(params as ParamValues, renderOpts);
    },
    dispose() {
      webglRenderer.dispose();
    },
  };
}

function blendChannels(
  current: Partial<Record<ParamId, number>>,
  target: Partial<Record<ParamId, number>>,
  alpha: number,
  restForKey: (key: ParamId) => number,
  apply: (key: ParamId, value: number) => void,
): void {
  const keys = new Set<ParamId>([
    ...(Object.keys(current) as ParamId[]),
    ...(Object.keys(target) as ParamId[]),
  ]);
  for (const key of keys) {
    const restVal = restForKey(key);
    const cur = current[key] ?? restVal;
    const goal = target[key] ?? restVal;
    const next = cur + (goal - cur) * alpha;
    if (target[key] === undefined && Math.abs(next - restVal) < 1e-3) {
      delete current[key];
    } else {
      current[key] = next;
      apply(key, next);
    }
  }
}

export function createLive2DAvatarController(
  canvas: HTMLCanvasElement | null,
  options: Live2DAvatarControllerOptions = {},
): Live2DAvatarController {
  const fetchImpl = options.fetch ?? globalThis.fetch;
  const rendererFactory = options.rendererFactory ?? defaultRendererFactory;
  const resolveViewport = options.resolveViewport;
  const autoPlay = options.autoPlay ?? true;

  let renderer: AvatarRendererPort | null = null;
  const physics = new Live2DPhysicsEngine();
  const basePhysicsConfig = createDefaultPhysicsConfig();

  let state: AvatarControllerState = {
    status: "idle",
    modelId: null,
    modelName: null,
    attribution: null,
    license: null,
    expression: "neutral",
    expressionIntensity: 1,
    motion: "idle",
    reducedMotion: options.reducedMotion ?? false,
    playing: false,
    errorCode: null,
    errorMessage: null,
  };

  let latestParams: ParamValues = createDefaultParams();
  let expressionMap = new Map<string, Partial<Record<ParamId, number>>>();
  let expressionTarget: Partial<Record<ParamId, number>> = {};
  let expressionCurrent: Partial<Record<ParamId, number>> = {};
  let gazeTargetX = 0;
  let gazeTargetY = 0;
  let gazeSmoothX = 0;
  let gazeSmoothY = 0;
  let motionCurrent: Partial<Record<ParamId, number>> = {};
  let motionClockSec = 0;
  let activeLipSync: ResolvedLipSync | null = null;
  let loadSeq = 0;
  let activeLoadAbort: AbortController | null = null;
  let rafId: number | null = null;
  let lastFrameMs: number | null = null;
  let disposed = false;

  const validParamKeys = new Set<string>(Object.keys(createDefaultParams()));

  function buildExpressionMap(
    source?: AvatarModelSource,
  ): Map<string, Partial<Record<ParamId, number>>> {
    const map = new Map<string, Partial<Record<ParamId, number>>>();
    for (const preset of EXPRESSION_PRESETS) {
      map.set(preset.id, preset.params);
      if (preset.id === "default") {
        map.set("neutral", preset.params);
      }
    }
    if (source?.expressions) {
      for (const expr of source.expressions) {
        const filtered: Partial<Record<ParamId, number>> = {};
        for (const [key, val] of Object.entries(expr.params)) {
          if (validParamKeys.has(key) && typeof val === "number" && Number.isFinite(val)) {
            filtered[key as ParamId] = val;
          }
        }
        map.set(expr.id, filtered);
      }
    }
    return map;
  }

  expressionMap = buildExpressionMap();

  const listeners = new Set<(next: AvatarControllerState) => void>();

  function emit(patch: Partial<AvatarControllerState>): void {
    state = { ...state, ...patch };
    for (const listener of listeners) {
      listener(state);
    }
  }

  function fail(code: AvatarErrorCode, message: string, cause?: unknown): AvatarAdapterError {
    const err = new AvatarAdapterError(code, message, cause);
    emit({
      status: "error",
      playing: false,
      errorCode: err.code,
      errorMessage: err.message,
    });
    return err;
  }

  function recordAdapterError(error: AvatarAdapterError): AvatarAdapterError {
    emit({
      status: "error",
      playing: false,
      errorCode: error.code,
      errorMessage: error.message,
    });
    return error;
  }

  function ensureRenderer(): AvatarRendererPort {
    if (renderer) return renderer;
    try {
      renderer = rendererFactory(canvas);
      return renderer;
    } catch (error) {
      if (error instanceof AvatarAdapterError) {
        throw recordAdapterError(error);
      }
      throw fail(
        "WEBGL_UNAVAILABLE",
        error instanceof Error ? error.message : "WebGL2 renderer initialization failed.",
        error,
      );
    }
  }

  function stopLoop(): void {
    if (rafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafId);
    }
    rafId = null;
    lastFrameMs = null;
  }

  const tickRaf = (nowMs: number): void => {
    if (disposed || !state.playing) return;
    const dt = lastFrameMs === null ? 1 / 60 : (nowMs - lastFrameMs) / 1000;
    lastFrameMs = nowMs;
    step(dt, nowMs / 1000);
    if (!disposed && state.playing && typeof requestAnimationFrame === "function") {
      rafId = requestAnimationFrame(tickRaf);
    }
  };

  function play(): void {
    if (disposed || state.status !== "ready" || state.playing) return;
    emit({ playing: true });
    if (typeof requestAnimationFrame === "function") {
      lastFrameMs = null;
      rafId = requestAnimationFrame(tickRaf);
    }
  }

  function pause(): void {
    if (disposed) return;
    stopLoop();
    if (state.playing) {
      emit({ playing: false });
    }
  }

  async function load(
    source: AvatarModelSource,
    loadOptions?: { signal?: AbortSignal },
  ): Promise<void> {
    if (disposed) return;

    try {
      assertPermittedModelSource(source);
    } catch (error) {
      const adapterErr =
        error instanceof AvatarAdapterError
          ? error
          : new AvatarAdapterError("LICENSE_NOT_PERMITTED", String(error), error);
      throw recordAdapterError(adapterErr);
    }

    activeLoadAbort?.abort();
    const internalAbort = new AbortController();
    activeLoadAbort = internalAbort;
    const seq = ++loadSeq;

    const externalSignal = loadOptions?.signal;
    const onExternalAbort = () => internalAbort.abort();
    if (externalSignal) {
      if (externalSignal.aborted) {
        internalAbort.abort();
      } else {
        externalSignal.addEventListener("abort", onExternalAbort, { once: true });
      }
    }

    const isStale = () => disposed || seq !== loadSeq || internalAbort.signal.aborted;

    stopLoop();
    emit({
      status: "loading",
      modelId: source.id,
      modelName: source.name,
      attribution: source.attribution,
      license: source.license,
      playing: false,
      errorCode: null,
      errorMessage: null,
    });

    try {
      const activeRenderer = ensureRenderer();
      if (isStale()) return;

      if (typeof fetchImpl !== "function") {
        throw fail("ASSET_LOAD_FAILED", "fetch implementation is not available.");
      }

      let rawJson: unknown;
      try {
        const response = await fetchImpl(source.rigUrl, { signal: internalAbort.signal });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status} while loading ${source.rigUrl}`);
        }
        rawJson = (await response.json()) as unknown;
      } catch (error) {
        if (isStale() || isAbortError(error, internalAbort.signal)) return;
        throw fail(
          "ASSET_LOAD_FAILED",
          error instanceof Error ? error.message : "Failed to fetch rig manifest.",
          error,
        );
      }

      if (isStale()) return;

      let manifest: RigManifest;
      try {
        const parsed = parseRigManifest(rawJson, source.id as CharacterId);
        manifest = {
          ...parsed,
          parts: parsed.parts.map((part) => ({
            ...part,
            src: resolveRigAssetUrl(part.src, source.rigUrl),
          })),
        };
      } catch (error) {
        throw fail(
          "MANIFEST_INVALID",
          error instanceof Error ? error.message : "Rig manifest validation failed.",
          error,
        );
      }

      if (isStale()) return;

      try {
        await activeRenderer.loadRig(manifest, source.renderConfig, internalAbort.signal);
      } catch (error) {
        if (isStale() || isAbortError(error, internalAbort.signal)) return;
        throw fail(
          "ASSET_LOAD_FAILED",
          error instanceof Error ? error.message : "Failed to load model textures into WebGL.",
          error,
        );
      }

      if (isStale()) return;

      const partStates: Record<string, { visible: boolean; opacity: number }> = {};
      for (const part of manifest.parts) {
        partStates[part.id] = { visible: part.visible, opacity: part.opacity };
      }
      activeRenderer.updatePartState(partStates);
      physics.setChains(manifest.physics, manifest.physicsFps);
      physics.reset();
      expressionMap = buildExpressionMap(source);
      expressionTarget = {};
      expressionCurrent = {};

      emit({
        status: "ready",
        expression: "neutral",
        expressionIntensity: 1,
        errorCode: null,
        errorMessage: null,
      });

      if (autoPlay) {
        play();
      }
    } finally {
      if (externalSignal) {
        externalSignal.removeEventListener("abort", onExternalAbort);
      }
      if (activeLoadAbort === internalAbort) {
        activeLoadAbort = null;
      }
    }
  }

  function step(dtSec: number, nowSec?: number): AvatarFrameSnapshot {
    if (disposed || state.status !== "ready" || !renderer) {
      return {
        rendered: false,
        params: { ...latestParams },
        reducedMotion: state.reducedMotion,
        expression: state.expression,
        motion: state.motion,
      };
    }

    const dt = Number.isFinite(dtSec) ? Math.max(0, Math.min(dtSec, 0.1)) : 0;
    motionClockSec += dt;
    const base = createDefaultParams();
    const working: ParamValues = { ...base };
    const reduced = state.reducedMotion;

    if (reduced) {
      gazeSmoothX = 0;
      gazeSmoothY = 0;
      motionCurrent = {};
    } else {
      const gazeAlpha = dt > 0 ? 1 - Math.exp(-8 * dt) : 1;
      gazeSmoothX += (gazeTargetX - gazeSmoothX) * gazeAlpha;
      gazeSmoothY += (gazeTargetY - gazeSmoothY) * gazeAlpha;
      if (Math.abs(gazeSmoothX) > 1e-4 || Math.abs(gazeSmoothY) > 1e-4) {
        working.ParamAngleX += gazeSmoothX * 22;
        working.ParamAngleY += gazeSmoothY * 18;
        working.ParamAngleZ += -gazeSmoothX * 4;
        working.ParamEyeBallX += gazeSmoothX * 0.75;
        working.ParamEyeBallY += gazeSmoothY * 0.65;
        working.ParamBodyAngleX += gazeSmoothX * 6;
      }

      const motionTarget = sampleMotionState(state.motion, nowSec ?? motionClockSec);
      const motionAlpha = dt > 0 ? 1 - Math.exp(-7 * dt) : 1;
      blendChannels(
        motionCurrent,
        motionTarget,
        motionAlpha,
        () => 0,
        (key, value) => {
          working[key] = working[key] + value;
        },
      );
    }

    const exprAlpha = reduced || dt <= 0 ? 1 : 1 - Math.exp(-10 * dt);
    blendChannels(
      expressionCurrent,
      expressionTarget,
      exprAlpha,
      (key) => base[key],
      (key, value) => {
        working[key] = value;
      },
    );

    if (activeLipSync) {
      working.ParamMouthOpenY = activeLipSync.open;
      working.ParamMouthForm = activeLipSync.form;
      working.ParamMouthFunnel = activeLipSync.funnel;
      working.ParamMouthPucker = activeLipSync.pucker;
    }

    working.ParamAngleX = clamp(working.ParamAngleX, -30, 30);
    working.ParamAngleY = clamp(working.ParamAngleY, -30, 30);
    working.ParamAngleZ = clamp(working.ParamAngleZ, -30, 30);
    working.ParamEyeBallX = clamp(working.ParamEyeBallX, -1, 1);
    working.ParamEyeBallY = clamp(working.ParamEyeBallY, -1, 1);

    const solved = reduced
      ? working
      : physics.update(dt, working, basePhysicsConfig, basePhysicsConfig.autoBlink);
    latestParams = { ...solved };
    const frameTimeSec = reduced ? 0 : nowSec;
    const viewport = resolveViewport?.(canvas);
    const frameOptions = {
      ...(frameTimeSec !== undefined ? { timeSec: frameTimeSec } : {}),
      ...(viewport !== undefined ? { viewport } : {}),
    };
    try {
      renderer.render(solved, frameOptions);
    } catch (error) {
      fail(
        "RENDER_FAILED",
        error instanceof Error ? error.message : "WebGL render frame failed.",
        error,
      );
      stopLoop();
      return {
        rendered: false,
        params: { ...latestParams },
        reducedMotion: state.reducedMotion,
        expression: state.expression,
        motion: state.motion,
      };
    }

    return {
      rendered: true,
      params: { ...latestParams },
      reducedMotion: state.reducedMotion,
      expression: state.expression,
      motion: state.motion,
    };
  }

  function setExpression(expressionId: AvatarExpressionId, intensity = 1): boolean {
    if (disposed) return false;
    const resolved = expressionMap.get(expressionId);
    if (!resolved) return false;

    const clampedIntensity = Number.isFinite(intensity) ? Math.max(0, Math.min(1, intensity)) : 1;
    const normalizedId: AvatarExpressionId = expressionId === "default" ? "neutral" : expressionId;
    if (normalizedId === "neutral" || clampedIntensity === 0) {
      expressionTarget = {};
    } else {
      const base = createDefaultParams();
      const scaled: Partial<Record<ParamId, number>> = {};
      for (const [rawKey, rawVal] of Object.entries(resolved)) {
        if (typeof rawVal !== "number" || !Number.isFinite(rawVal)) continue;
        const key = rawKey as ParamId;
        const restVal = base[key];
        scaled[key] = restVal + (rawVal - restVal) * clampedIntensity;
      }
      expressionTarget = scaled;
    }

    emit({
      expression: normalizedId,
      expressionIntensity: clampedIntensity,
    });
    return true;
  }

  function setGaze(target: AvatarGazeTarget): void {
    if (disposed) return;
    gazeTargetX = clamp(target.x, -1, 1);
    gazeTargetY = clamp(target.y, -1, 1);
  }

  function setMotion(motion: AvatarMotionState): void {
    if (disposed || state.motion === motion) return;
    emit({ motion });
  }

  function setLipSync(input: LipSyncInput | null): void {
    if (disposed) return;
    activeLipSync = resolveLipSync(input);
  }

  function setReducedMotion(enabled: boolean): void {
    if (disposed || state.reducedMotion === enabled) return;
    if (enabled) {
      physics.reset();
    }
    emit({ reducedMotion: enabled });
  }

  function getState(): AvatarControllerState {
    return state;
  }

  function subscribe(listener: (next: AvatarControllerState) => void): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    loadSeq += 1;
    stopLoop();
    activeLoadAbort?.abort();
    activeLoadAbort = null;
    renderer?.dispose();
    renderer = null;
    emit({
      status: "disposed",
      playing: false,
    });
    listeners.clear();
  }

  return {
    load,
    step,
    play,
    pause,
    setExpression,
    setGaze,
    setMotion,
    setLipSync,
    setReducedMotion,
    getState,
    subscribe,
    dispose,
  };
}
