import assert from "node:assert/strict";
import test from "node:test";
import { detectCaptureCapabilities } from "../src/capture/capabilities.ts";

const mediaDevices = {
  getUserMedia: () => Promise.reject(new Error("unused")),
  getDisplayMedia: () => Promise.reject(new Error("unused")),
};

const cameraOnlyMediaDevices = {
  getUserMedia: () => Promise.reject(new Error("unused")),
};

test("insecure contexts report both capture kinds unsupported", () => {
  const result = detectCaptureCapabilities({
    isSecureContext: false,
    mediaDevices,
    FaceDetector: class {},
  });
  assert.deepEqual(result.camera, { supported: false, reason: "insecure_context" });
  assert.deepEqual(result.screen, { supported: false, reason: "insecure_context" });
  assert.equal(result.faceDetector, "native");
});

test("desktop secure contexts support camera and screen with native face detector", () => {
  const result = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices,
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0 Safari/537.36",
    coarsePointer: false,
    viewportWidth: 1440,
    FaceDetector: class {},
  });
  assert.deepEqual(result.camera, { supported: true });
  assert.deepEqual(result.screen, { supported: true });
  assert.equal(result.faceDetector, "native");
});

test("missing media device APIs report the matching reason", () => {
  const result = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices: {},
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (X11; Linux x86_64) Firefox/131.0",
    coarsePointer: false,
    viewportWidth: 1280,
  });
  assert.deepEqual(result.camera, { supported: false, reason: "user_media_unavailable" });
  assert.deepEqual(result.screen, { supported: false, reason: "display_media_unavailable" });
  assert.equal(result.faceDetector, "fallback");
});

test("screen sharing is unsupported on mobile devices when getDisplayMedia is missing", () => {
  const fromClientHint = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices: cameraOnlyMediaDevices,
    userAgentDataMobile: true,
    userAgent: "Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0",
    coarsePointer: false,
    viewportWidth: 1280,
  });
  assert.deepEqual(fromClientHint.camera, { supported: true });
  assert.deepEqual(fromClientHint.screen, {
    supported: false,
    reason: "mobile_screen_share_unsupported",
  });

  for (const userAgent of [
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15",
    "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36",
  ]) {
    const result = detectCaptureCapabilities({
      isSecureContext: true,
      mediaDevices: cameraOnlyMediaDevices,
      userAgentDataMobile: false,
      userAgent,
      coarsePointer: false,
      viewportWidth: 1280,
    });
    assert.deepEqual(result.screen, {
      supported: false,
      reason: "mobile_screen_share_unsupported",
    });
  }
});

test("screen sharing is supported on mobile devices when getDisplayMedia is available", () => {
  const result = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices,
    userAgentDataMobile: true,
    userAgent:
      "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36",
    coarsePointer: true,
    viewportWidth: 390,
  });
  assert.deepEqual(result.camera, { supported: true });
  assert.deepEqual(result.screen, { supported: true });
});

test("coarse pointer with a narrow viewport counts as mobile", () => {
  const narrow = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices: cameraOnlyMediaDevices,
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15",
    coarsePointer: true,
    viewportWidth: 900,
  });
  assert.deepEqual(narrow.screen, {
    supported: false,
    reason: "mobile_screen_share_unsupported",
  });

  const wide = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices,
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15",
    coarsePointer: true,
    viewportWidth: 901,
  });
  assert.deepEqual(wide.screen, { supported: true });

  const fine = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices,
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15",
    coarsePointer: false,
    viewportWidth: 600,
  });
  assert.deepEqual(fine.screen, { supported: true });
});

test("missing FaceDetector falls back without disabling capture", () => {
  const result = detectCaptureCapabilities({
    isSecureContext: true,
    mediaDevices,
    userAgentDataMobile: false,
    userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0",
    coarsePointer: false,
    viewportWidth: 1440,
  });
  assert.equal(result.faceDetector, "fallback");
  assert.deepEqual(result.camera, { supported: true });
  assert.deepEqual(result.screen, { supported: true });
});
