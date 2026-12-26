export type CaptureKind = "camera" | "screen";

export type CaptureUnsupportedReason =
  | "insecure_context"
  | "user_media_unavailable"
  | "display_media_unavailable"
  | "mobile_screen_share_unsupported";

export type CaptureSupport =
  | { supported: true }
  | { supported: false; reason: CaptureUnsupportedReason };

export type FaceDetectorSupport = "native" | "fallback";

export type CaptureCapabilities = {
  camera: CaptureSupport;
  screen: CaptureSupport;
  faceDetector: FaceDetectorSupport;
};

export type CaptureEnvironment = {
  isSecureContext: boolean;
  mediaDevices?: {
    getUserMedia?: unknown;
    getDisplayMedia?: unknown;
  } | null;
  userAgentDataMobile?: boolean;
  userAgent?: string;
  coarsePointer?: boolean;
  viewportWidth?: number;
  FaceDetector?: unknown;
};

const MOBILE_USER_AGENT =
  /Android|iPhone|iPad|iPod|Mobile|Windows Phone|IEMobile|Opera Mini|BlackBerry/i;

const SUPPORTED: CaptureSupport = { supported: true };

export function detectCaptureCapabilities(env: CaptureEnvironment): CaptureCapabilities {
  const faceDetector: FaceDetectorSupport =
    typeof env.FaceDetector === "function" ? "native" : "fallback";

  if (!env.isSecureContext) {
    return {
      camera: { supported: false, reason: "insecure_context" },
      screen: { supported: false, reason: "insecure_context" },
      faceDetector,
    };
  }

  const camera: CaptureSupport =
    typeof env.mediaDevices?.getUserMedia === "function"
      ? SUPPORTED
      : { supported: false, reason: "user_media_unavailable" };

  const mobile = isMobileEnvironment(env);
  let screen: CaptureSupport;
  if (typeof env.mediaDevices?.getDisplayMedia === "function") {
    screen = SUPPORTED;
  } else if (mobile) {
    screen = { supported: false, reason: "mobile_screen_share_unsupported" };
  } else {
    screen = { supported: false, reason: "display_media_unavailable" };
  }

  return { camera, screen, faceDetector };
}

function isMobileEnvironment(env: CaptureEnvironment): boolean {
  if (env.userAgentDataMobile === true) return true;
  if (typeof env.userAgent === "string" && MOBILE_USER_AGENT.test(env.userAgent)) return true;
  return env.coarsePointer === true && typeof env.viewportWidth === "number" && env.viewportWidth <= 900;
}
