import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import type { CaptureKind } from "./capabilities.ts";
import {
  CaptureController,
  type CaptureFrameOutcome,
  type CaptureFrameRequest,
  type CaptureMediaDevices,
  type CaptureStatus,
  type CaptureStopReason,
  type CaptureVideo,
} from "./controller.ts";
import { LocalFaceTracker, type GazePoint } from "./faceTracker.ts";

export type UseCaptureControllerOptions = {
  videoRef: RefObject<HTMLVideoElement | null>;
  conversationId?: string | null;
  chatMode?: string | null;
  reducedMotion?: boolean;
  onGazeChange?: (gaze: GazePoint | null) => void;
};

export type UseCaptureControllerResult = {
  status: CaptureStatus;
  kind: CaptureKind | null;
  maskSensitiveAreas: boolean;
  setMaskSensitiveAreas: (enabled: boolean) => void;
  start: (kind: CaptureKind) => Promise<CaptureStatus>;
  stop: (reason?: CaptureStopReason) => void;
  captureFrameForTurn: (request: CaptureFrameRequest) => Promise<CaptureFrameOutcome>;
};

export function useCaptureController({
  videoRef,
  conversationId,
  chatMode,
  reducedMotion = false,
  onGazeChange,
}: UseCaptureControllerOptions): UseCaptureControllerResult {
  const [status, setStatus] = useState<CaptureStatus>("idle");
  const [kind, setKind] = useState<CaptureKind | null>(null);
  const [maskSensitiveAreas, setMaskSensitiveAreasState] = useState(true);

  const controllerRef = useRef<CaptureController | null>(null);
  const onGazeChangeRef = useRef(onGazeChange);
  onGazeChangeRef.current = onGazeChange;
  const reducedMotionRef = useRef(reducedMotion);
  reducedMotionRef.current = reducedMotion;
  const maskSensitiveAreasRef = useRef(maskSensitiveAreas);
  maskSensitiveAreasRef.current = maskSensitiveAreas;

  const ensureController = useCallback((): CaptureController | null => {
    if (controllerRef.current) return controllerRef.current;
    const video = videoRef.current;
    if (!video) return null;
    if (typeof navigator === "undefined" || !navigator.mediaDevices) return null;

    const tracker = new LocalFaceTracker({ reducedMotion: reducedMotionRef.current });
    const controller = new CaptureController({
      mediaDevices: navigator.mediaDevices as unknown as CaptureMediaDevices,
      video: video as unknown as CaptureVideo,
      faceTracker: tracker,
      maskSensitiveBars: maskSensitiveAreasRef.current,
      reducedMotion: reducedMotionRef.current,
      onStatusChange: (next) => {
        setStatus(next);
        setKind(controllerRef.current?.kind ?? null);
      },
      onGazeChange: (gaze) => onGazeChangeRef.current?.(gaze),
    });
    controllerRef.current = controller;
    return controller;
  }, [videoRef]);

  const start = useCallback(
    async (nextKind: CaptureKind): Promise<CaptureStatus> => {
      const controller = ensureController();
      if (!controller) {
        setStatus("unsupported");
        setKind(null);
        return "unsupported";
      }
      setKind(nextKind);
      const result = await controller.start(nextKind);
      setStatus(result);
      setKind(controller.kind);
      return result;
    },
    [ensureController],
  );

  const stop = useCallback((reason: CaptureStopReason = "user") => {
    controllerRef.current?.stop(reason);
  }, []);

  const setMaskSensitiveAreas = useCallback((enabled: boolean) => {
    maskSensitiveAreasRef.current = enabled;
    setMaskSensitiveAreasState(enabled);
    controllerRef.current?.setMaskSensitiveBars(enabled);
  }, []);

  const captureFrameForTurn = useCallback(
    (request: CaptureFrameRequest): Promise<CaptureFrameOutcome> => {
      const controller = controllerRef.current;
      if (!controller) return Promise.resolve({ ok: false, reason: "inactive" });
      return controller.captureFrameForTurn(request);
    },
    [],
  );

  useEffect(() => {
    if (typeof document === "undefined" || typeof window === "undefined") return;
    const onVisibility = () => {
      if (document.hidden || document.visibilityState === "hidden") {
        stop("hidden");
      }
    };
    const onOffline = () => stop("offline");
    const onPageHide = () => stop("pagehide");
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("offline", onOffline);
    window.addEventListener("pagehide", onPageHide);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("pagehide", onPageHide);
      controllerRef.current?.stop("unmount");
    };
  }, [stop]);

  const previousConversation = useRef(conversationId);
  useEffect(() => {
    if (previousConversation.current === conversationId) return;
    previousConversation.current = conversationId;
    stop("conversation_changed");
  }, [conversationId, stop]);

  const previousChatMode = useRef(chatMode);
  useEffect(() => {
    if (previousChatMode.current === chatMode) return;
    previousChatMode.current = chatMode;
    stop("chat_mode_changed");
  }, [chatMode, stop]);

  useEffect(() => {
    reducedMotionRef.current = reducedMotion;
    controllerRef.current?.setReducedMotion(reducedMotion);
  }, [reducedMotion]);

  return {
    status,
    kind,
    maskSensitiveAreas,
    setMaskSensitiveAreas,
    start,
    stop,
    captureFrameForTurn,
  };
}
