import { spawn, spawnSync } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");

const LLM_MODEL = "synthetic-chat";
const VISION_MODEL = "synthetic-vision";

type E2ETrackRecord = {
  track: MediaStreamTrack;
  stops: number;
};

type E2EState = {
  stats: {
    getUserMedia: number;
    getDisplayMedia: number;
    stoppedTracks: number;
  };
  records: E2ETrackRecord[];
};

type Harness = {
  origin: string;
  providerEndpoint: string;
  providerId: string;
  workdir: string;
  context: BrowserContext;
};

type HarnessMeta = {
  origin: string;
  providerEndpoint: string;
  workdir: string;
  setupToken: string;
};

/** Test-only media double injected before page scripts; product code stays untouched. */
function installCaptureMediaMocks(): void {
  const state: E2EState = {
    stats: { getUserMedia: 0, getDisplayMedia: 0, stoppedTracks: 0 },
    records: [],
  };
  Object.defineProperty(window, "__captureE2E", {
    value: state,
    configurable: true,
  });

  const mode = () => {
    const value = (window as unknown as { __pdaCaptureE2EMode?: unknown })
      .__pdaCaptureE2EMode;
    return typeof value === "string" ? value : "allow";
  };

  const makeStream = (): MediaStream => {
    const canvas = document.createElement("canvas");
    canvas.width = 320;
    canvas.height = 240;
    const context = canvas.getContext("2d");
    let frame = 0;
    const draw = () => {
      if (!context) return;
      frame += 1;
      context.fillStyle = frame % 2 === 0 ? "#204060" : "#402060";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.fillStyle = "#f0c040";
      context.beginPath();
      context.arc(160 + (frame % 5), 120, 40, 0, Math.PI * 2);
      context.fill();
    };
    draw();
    const timer = window.setInterval(draw, 100);
    const stream = canvas.captureStream(10);
    for (const track of stream.getTracks()) {
      const record: E2ETrackRecord = { track, stops: 0 };
      state.records.push(record);
      const originalStop = track.stop.bind(track);
      track.stop = () => {
        record.stops += 1;
        state.stats.stoppedTracks += 1;
        window.clearInterval(timer);
        originalStop();
      };
    }
    return stream;
  };

  const mediaDevices = navigator.mediaDevices;
  if (!mediaDevices) {
    throw new Error("mediaDevices is unavailable in the capture E2E browser");
  }
  Object.defineProperty(mediaDevices, "getUserMedia", {
    configurable: true,
    writable: true,
    value: async () => {
      state.stats.getUserMedia += 1;
      if (mode() === "deny-camera") {
        throw new DOMException("Permission denied", "NotAllowedError");
      }
      return makeStream();
    },
  });
  const displayMediaMock = async () => {
    state.stats.getDisplayMedia += 1;
    if (mode() === "deny-screen") {
      throw new DOMException("Permission denied", "NotAllowedError");
    }
    return makeStream();
  };
  Object.defineProperty(mediaDevices, "getDisplayMedia", {
    configurable: true,
    get: () => {
      const unsupported = (
        window as unknown as { __pdaCaptureE2ENoDisplayMedia?: unknown }
      ).__pdaCaptureE2ENoDisplayMedia;
      return unsupported === true ? undefined : displayMediaMock;
    },
  });
}

function redactLogs(lines: string[]): string {
  return lines
    .join("\n")
    .replace(/setup_token=\S+/g, "setup_token=<redacted>");
}

async function startHarnessServer(): Promise<{
  child: ChildProcess;
  meta: HarnessMeta;
}> {
  const child = spawn("uv", ["run", "--locked", "python", "tests/capture_e2e_server.py"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      UV_CACHE_DIR: path.join(REPO_ROOT, ".uv-cache"),
      PYTHONUNBUFFERED: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const logs: string[] = [];
  let origin = "";
  let providerEndpoint = "";
  let workdir = "";
  let setupToken = "";
  let ready = false;
  let buffer = "";
  let settled = false;

  const metaReady = new Promise<HarnessMeta>((resolve, reject) => {
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`capture E2E server timed out:\n${redactLogs(logs)}`));
    }, 120_000);

    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error(`${message}\n${redactLogs(logs)}`));
    };

    const finish = () => {
      if (settled || !ready || !origin || !providerEndpoint || !workdir || !setupToken) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      resolve({ origin, providerEndpoint, workdir, setupToken });
    };

    const handleLine = (raw: string) => {
      const line = raw.replace(/\r$/, "");
      logs.push(line);
      if (logs.length > 300) logs.shift();
      if (line.startsWith("capture_e2e_origin=")) {
        origin = line.slice("capture_e2e_origin=".length);
      } else if (line.startsWith("capture_e2e_provider=")) {
        providerEndpoint = line.slice("capture_e2e_provider=".length);
      } else if (line.startsWith("capture_e2e_workdir=")) {
        workdir = line.slice("capture_e2e_workdir=".length);
      } else if (line.startsWith("setup_token=")) {
        setupToken = line.slice("setup_token=".length);
      } else if (line === "capture_e2e_ready=1") {
        ready = true;
      } else if (line.startsWith("capture_e2e_error=")) {
        fail(line);
        return;
      } else if (line.startsWith("capture_e2e_server_exit=")) {
        fail(line);
        return;
      }
      finish();
    };

    const onData = (chunk: string) => {
      buffer += chunk;
      let newline = buffer.indexOf("\n");
      while (newline >= 0) {
        const line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        handleLine(line);
        newline = buffer.indexOf("\n");
      }
    };

    child.stdout?.setEncoding("utf8");
    child.stderr?.setEncoding("utf8");
    child.stdout?.on("data", onData);
    child.stderr?.on("data", onData);
    child.once("error", (error) => fail(`capture E2E server failed to spawn: ${error.message}`));
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(`capture E2E server exited before ready (code=${code}, signal=${signal})`);
      }
    });
  });

  const meta = await metaReady;
  return { child, meta };
}

function stopHarnessServer(child: ChildProcess, workdir: string): void {
  if (child.pid !== undefined) {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
        stdio: "ignore",
      });
    } else {
      child.kill("SIGTERM");
    }
  }
  if (workdir) {
    try {
      rmSync(workdir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    } catch {
      // Best-effort temp cleanup after the server tree exits.
    }
  }
}

async function registerOwnerAndProvider(
  context: BrowserContext,
  meta: HarnessMeta,
): Promise<string> {
  const page = await context.newPage();
  try {
    await page.goto(`${meta.origin}/setup`);
    await expect(page.getByRole("heading", { name: "최초 소유자 등록" })).toBeVisible({
      timeout: 30_000,
    });
    const cdp = await context.newCDPSession(page);
    await cdp.send("WebAuthn.enable");
    await cdp.send("WebAuthn.addVirtualAuthenticator", {
      options: {
        protocol: "ctap2",
        transport: "internal",
        hasResidentKey: true,
        hasUserVerification: true,
        isUserVerified: true,
        automaticPresenceSimulation: true,
      },
    });
    await page.getByLabel("Setup Token", { exact: true }).fill(meta.setupToken);
    await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();
    await expect(page.getByRole("heading", { name: "초기 설정" })).toBeVisible({
      timeout: 30_000,
    });
    const provider = await page.evaluate(
      async ({ endpoint, llmModel, visionModel }) => {
        const csrf =
          document.cookie
            .split("; ")
            .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
            ?.split("=")[1] ?? "";
        const response = await fetch("/api/v1/providers", {
          method: "POST",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
          },
          body: JSON.stringify({
            provider_key: "capture-e2e",
            adapter_type: "openai_compatible",
            endpoint,
            capabilities: ["llm", "vision"],
            capability_models: { llm: llmModel, vision: visionModel },
            api_key: "synthetic-provider-key-not-a-real-secret",
            timeout_seconds: 10,
            is_default: true,
            enabled: true,
          }),
        });
        if (!response.ok) {
          throw new Error(
            `provider create failed: ${response.status} ${await response.text()}`,
          );
        }
        return (await response.json()) as { id: string };
      },
      {
        endpoint: meta.providerEndpoint,
        llmModel: LLM_MODEL,
        visionModel: VISION_MODEL,
      },
    );
    return provider.id;
  } finally {
    await page.close();
  }
}

const test = base.extend<Record<string, never>, { harness: Harness }>({
  harness: [
    async ({ browser }, use) => {
      const { child, meta } = await startHarnessServer();
      let context: BrowserContext | undefined;
      try {
        context = await browser.newContext({
          ignoreHTTPSErrors: true,
          viewport: { width: 1280, height: 860 },
        });
        await context.addInitScript(installCaptureMediaMocks);
        const providerId = await registerOwnerAndProvider(context, meta);
        await use({
          origin: meta.origin,
          providerEndpoint: meta.providerEndpoint,
          providerId,
          workdir: meta.workdir,
          context,
        });
      } finally {
        await context?.close().catch(() => {});
        stopHarnessServer(child, meta.workdir);
      }
    },
    { scope: "worker" },
  ],
});

async function openApp(
  harness: Harness,
  options: {
    mode?: string;
    mobile?: boolean;
    viewport?: { width: number; height: number };
  } = {},
): Promise<Page> {
  const page = await harness.context.newPage();
  if (options.viewport) await page.setViewportSize(options.viewport);
  if (options.mode) {
    await page.addInitScript((mode) => {
      (window as unknown as { __pdaCaptureE2EMode?: string }).__pdaCaptureE2EMode =
        mode;
    }, options.mode);
  }
  if (options.mobile) {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "userAgent", {
        configurable: true,
        get: () =>
          "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
      });
      Object.defineProperty(navigator, "userAgentData", {
        configurable: true,
        get: () => ({ mobile: true }),
      });
      // Real mobile browsers do not expose getDisplayMedia; hide the desktop test double.
      Object.defineProperty(window, "__pdaCaptureE2ENoDisplayMedia", {
        configurable: true,
        writable: true,
        value: true,
      });
    });
  }
  const capabilities = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/vision/capabilities" &&
      response.request().method() === "GET",
    { timeout: 20_000 },
  );
  await page.goto(`${harness.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 20_000 });
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
    timeout: 20_000,
  });
  await capabilities;
  await page.waitForTimeout(50);
  return page;
}

async function readCaptureState(page: Page): Promise<{
  getUserMedia: number;
  getDisplayMedia: number;
  stoppedTracks: number;
  hasStream: boolean;
  trackStops: number[];
  trackStates: string[];
}> {
  return page.evaluate(() => {
    const state = (window as unknown as { __captureE2E: E2EState }).__captureE2E;
    const video = document.querySelector<HTMLVideoElement>(".capture-video");
    return {
      getUserMedia: state.stats.getUserMedia,
      getDisplayMedia: state.stats.getDisplayMedia,
      stoppedTracks: state.stats.stoppedTracks,
      hasStream: Boolean(video?.srcObject),
      trackStops: state.records.map((record) => record.stops),
      trackStates: state.records.map((record) => record.track.readyState),
    };
  });
}

async function waitForVideoFrames(page: Page): Promise<void> {
  await page.waitForFunction(
    () => {
      const video = document.querySelector<HTMLVideoElement>(".capture-video");
      return (
        video !== null &&
        video.srcObject !== null &&
        video.videoWidth > 0 &&
        video.videoHeight > 0
      );
    },
    undefined,
    { timeout: 10_000 },
  );
}

async function emitLatestTrackEnded(page: Page): Promise<void> {
  await page.evaluate(() => {
    const state = (window as unknown as { __captureE2E: E2EState }).__captureE2E;
    const record = state.records[state.records.length - 1];
    if (!record) throw new Error("no capture track to end");
    record.track.dispatchEvent(new Event("ended"));
  });
}

async function setVisibility(
  page: Page,
  next: "hidden" | "visible",
): Promise<void> {
  await page.evaluate((visibility) => {
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => visibility === "hidden",
    });
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => visibility,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  }, next);
}

async function sendAndAwaitReply(page: Page, text: string): Promise<void> {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
  await expect(page.getByRole("region", { name: "내 발화" })).toHaveText(text, {
    timeout: 15_000,
  });
  await expect(page.getByRole("region", { name: "에이전트 응답" })).toContainText(
    "확인 응답입니다.",
    { timeout: 20_000 },
  );
  await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final", {
    timeout: 20_000,
  });
}

function trackFramePosts(page: Page): {
  requests: Array<Record<string, unknown> | null>;
  statuses: number[];
} {
  const requests: Array<Record<string, unknown> | null> = [];
  const statuses: number[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname === "/api/v1/vision/frames"
    ) {
      let payload: Record<string, unknown> | null = null;
      try {
        payload = request.postDataJSON() as Record<string, unknown>;
      } catch {
        payload = null;
      }
      requests.push(payload);
    }
  });
  page.on("response", (response) => {
    if (
      response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/v1/vision/frames"
    ) {
      statuses.push(response.status());
    }
  });
  return { requests, statuses };
}

async function patchProvider(
  page: Page,
  providerId: string,
  body: Record<string, unknown>,
): Promise<void> {
  await page.evaluate(
    async ({ id, patch }) => {
      const csrf =
        document.cookie
          .split("; ")
          .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
          ?.split("=")[1] ?? "";
      const response = await fetch(`/api/v1/providers/${id}`, {
        method: "PATCH",
        cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify(patch),
      });
      if (!response.ok) {
        throw new Error(
          `provider patch failed: ${response.status} ${await response.text()}`,
        );
      }
    },
    { id: providerId, patch: body },
  );
}

test("loads without auto-starting capture and shows no test-mode wording", async ({
  harness,
}) => {
  const page = await openApp(harness);
  try {
    const state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(0);
    expect(state.getDisplayMedia).toBe(0);
    expect(state.stoppedTracks).toBe(0);
    expect(state.hasStream).toBe(false);
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(
      page.getByRole("button", { name: "화면 공유", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText(
      /테스트\s*모드|시험\s*모드|test\s*mode/i,
    );
  } finally {
    await page.close();
  }
});

test("shows inline permission denial and keeps text input and send working", async ({
  harness,
}) => {
  const page = await openApp(harness, { mode: "deny-camera" });
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    const alert = page.locator('.composer-capture-alert[role="alert"]');
    await expect(alert).toBeVisible();
    await expect(alert).toHaveText("권한 거부됨");
    await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled();
    await sendAndAwaitReply(page, "권한 거부 후 텍스트 전송");
    const state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(1);
    expect(state.stoppedTracks).toBe(0);
    expect(state.hasStream).toBe(false);
  } finally {
    await page.close();
  }
});

test("explicit camera and screen activation show active state and persistent stop", async ({
  harness,
}) => {
  const page = await openApp(harness);
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    const cameraStop = page.getByRole("button", { name: "카메라 중지" });
    await expect(cameraStop).toBeVisible();
    await expect(cameraStop).toHaveAttribute("aria-pressed", "true");
    await expect(cameraStop).toContainText("중지");
    await expect(page.locator(".composer-capture-caption")).toHaveText("카메라 활성");
    await expect(page.locator(".composer-capture-caption")).toHaveAttribute(
      "data-active",
      "true",
    );
    let state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(1);
    expect(state.getDisplayMedia).toBe(0);
    expect(state.hasStream).toBe(true);
    await expect(page.getByRole("checkbox", { name: "민감영역 가림" })).toHaveCount(0);

    await cameraStop.click();
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("카메라 종료됨");
    state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(1);
    expect(state.hasStream).toBe(false);

    await page.getByRole("button", { name: "화면 공유", exact: true }).click();
    const screenStop = page.getByRole("button", { name: "화면 공유 중지" });
    await expect(screenStop).toBeVisible();
    await expect(screenStop).toHaveAttribute("aria-pressed", "true");
    await expect(screenStop).toContainText("중지");
    await expect(page.locator(".composer-capture-caption")).toHaveText("화면 공유 중");
    const maskToggle = page.getByRole("checkbox", { name: "민감영역 가림" });
    await expect(maskToggle).toBeVisible();
    await expect(maskToggle).toBeChecked();
    await maskToggle.uncheck();
    await expect(maskToggle).not.toBeChecked();
    await maskToggle.check();
    await expect(maskToggle).toBeChecked();
    state = await readCaptureState(page);
    expect(state.getDisplayMedia).toBe(1);
    expect(state.hasStream).toBe(true);

    await screenStop.click();
    await expect(
      page.getByRole("button", { name: "화면 공유", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("공유 종료됨");
    await expect(maskToggle).toHaveCount(0);
    state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(2);
    expect(state.hasStream).toBe(false);
  } finally {
    await page.close();
  }
});

test("active capture posts one frame per turn and falls back to text when Vision fails", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await waitForVideoFrames(page);
    expect(frames.requests).toHaveLength(0);

    await sendAndAwaitReply(page, "카메라 프레임 분석");
    await expect(page.locator(".chat-composer .notice[role='alert']")).toHaveText(
      "프레임 분석 실패 · 텍스트만 전송",
    );
    expect(frames.requests).toHaveLength(1);
    expect(frames.statuses).toEqual([502]);
    const payload = frames.requests[0];
    expect(payload).not.toBeNull();
    expect(payload?.schema_version).toBe(1);
    expect(payload?.source).toBe("camera");
    expect(payload?.frame_seq).toBe(1);
    expect(typeof payload?.capture_session_id).toBe("string");
    expect(typeof payload?.conversation_id).toBe("string");
    expect(typeof payload?.turn_idempotency_key).toBe("string");
    expect(["image/webp", "image/jpeg"]).toContain(payload?.mime);
    expect(String(payload?.image_base64 ?? "").length).toBeGreaterThan(0);

    await page.waitForTimeout(700);
    expect(frames.requests).toHaveLength(1);
  } finally {
    await page.close();
  }
});

test("stop button ends capture immediately and later turns send no frames", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toBeVisible();
    await page.getByRole("button", { name: "카메라 중지" }).click();
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("카메라 종료됨");
    let state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(1);
    expect(state.hasStream).toBe(false);

    await sendAndAwaitReply(page, "중지 후 텍스트 전송");
    await page.waitForTimeout(300);
    expect(frames.requests).toHaveLength(0);

    await setVisibility(page, "hidden");
    await setVisibility(page, "visible");
    await page.waitForTimeout(300);
    state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(1);
    expect(state.hasStream).toBe(false);
  } finally {
    await page.close();
  }
});

test("track ended stops capture immediately and later turns send no frames", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await emitLatestTrackEnded(page);
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("카메라 종료됨");
    const state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(1);
    expect(state.hasStream).toBe(false);

    await sendAndAwaitReply(page, "트랙 종료 후 텍스트 전송");
    await page.waitForTimeout(300);
    expect(frames.requests).toHaveLength(0);
  } finally {
    await page.close();
  }
});

test("visibility hidden stops capture and returning visible does not restart", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await page.getByRole("button", { name: "화면 공유", exact: true }).click();
    await expect(page.getByRole("button", { name: "화면 공유 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await setVisibility(page, "hidden");
    await expect(
      page.getByRole("button", { name: "화면 공유", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("공유 종료됨");
    let state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(1);
    expect(state.hasStream).toBe(false);

    await setVisibility(page, "visible");
    await page.waitForTimeout(300);
    state = await readCaptureState(page);
    expect(state.getDisplayMedia).toBe(1);
    expect(state.hasStream).toBe(false);

    await sendAndAwaitReply(page, "숨김 복귀 후 텍스트 전송");
    await page.waitForTimeout(300);
    expect(frames.requests).toHaveLength(0);
  } finally {
    await page.close();
  }
});

test("SFW switch stops capture immediately and returning to Normal does not restart", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await page.getByRole("button", { name: "SFW", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".composer-capture-caption")).toHaveText("카메라 종료됨");
    let state = await readCaptureState(page);
    expect(state.stoppedTracks).toBeGreaterThanOrEqual(1);
    expect(state.hasStream).toBe(false);

    await page.getByRole("button", { name: "Normal", exact: true }).click();
    await page.waitForTimeout(300);
    state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(1);
    expect(state.hasStream).toBe(false);

    await sendAndAwaitReply(page, "SFW 복귀 후 텍스트 전송");
    await page.waitForTimeout(300);
    expect(frames.requests).toHaveLength(0);
  } finally {
    await page.close();
  }
});

test("mobile viewport disables screen share with a reason and keeps text input", async ({
  harness,
}) => {
  const page = await openApp(harness, {
    mobile: true,
    viewport: { width: 390, height: 844 },
  });
  try {
    const screenButton = page.getByRole("button", {
      name: "화면 공유",
      exact: true,
    });
    await expect(screenButton).toBeDisabled();
    await expect(screenButton).toHaveAttribute(
      "aria-describedby",
      "capture-screen-reason",
    );
    await expect(page.locator("#capture-screen-reason")).toHaveText(
      "이 기기에서는 화면 공유를 지원하지 않습니다",
    );
    await expect(screenButton).toHaveAccessibleDescription(
      "이 기기에서는 화면 공유를 지원하지 않습니다",
    );
    await expect(
      page.getByRole("button", { name: "카메라", exact: true }),
    ).toBeEnabled();
    const state = await readCaptureState(page);
    expect(state.getUserMedia).toBe(0);
    expect(state.getDisplayMedia).toBe(0);
    await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled();
    await sendAndAwaitReply(page, "모바일 텍스트 입력 유지");
  } finally {
    await page.close();
  }
});

test("unconfigured Vision shows fallback notice and sends text without frame POST", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await patchProvider(page, harness.providerId, {
      capabilities: ["llm"],
      capability_models: { llm: LLM_MODEL },
    });
    const capabilities = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/vision/capabilities" &&
        response.request().method() === "GET",
      { timeout: 20_000 },
    );
    await page.reload();
    const response = await capabilities;
    expect(await response.json()).toEqual({ available: false });
    await expect(page.getByRole("status")).toHaveText("정상 · WS", {
      timeout: 20_000,
    });
    await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
      timeout: 20_000,
    });
    await page.waitForTimeout(100);

    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await sendAndAwaitReply(page, "Vision 미설정 텍스트 전송");
    await expect(page.locator(".chat-composer .notice[role='alert']")).toHaveText(
      "Vision 미설정 · 텍스트만 전송",
    );
    await page.waitForTimeout(300);
    expect(frames.requests).toHaveLength(0);
  } finally {
    await page.close();
  }
});

test("enabling Vision after load takes effect without reload", async ({ harness }) => {
  const page = await openApp(harness);
  const frames = trackFramePosts(page);
  try {
    await patchProvider(page, harness.providerId, {
      capabilities: ["llm"],
      capability_models: { llm: LLM_MODEL },
    });
    const disabledCapabilities = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/vision/capabilities" &&
        response.request().method() === "GET",
      { timeout: 20_000 },
    );
    await page.reload();
    const disabledResponse = await disabledCapabilities;
    expect(await disabledResponse.json()).toEqual({ available: false });
    await expect(page.getByRole("status")).toHaveText("정상 · WS", {
      timeout: 20_000,
    });
    await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
      timeout: 20_000,
    });

    await patchProvider(page, harness.providerId, {
      capabilities: ["llm", "vision"],
      capability_models: { llm: LLM_MODEL, vision: VISION_MODEL },
    });
    await page.getByRole("button", { name: "카메라", exact: true }).click();
    await expect(page.getByRole("button", { name: "카메라 중지" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await waitForVideoFrames(page);
    await sendAndAwaitReply(page, "Vision 활성화 후 즉시 전송");
    await expect(page.locator(".chat-composer .notice[role='alert']")).toHaveText(
      "프레임 분석 실패 · 텍스트만 전송",
    );
    expect(frames.requests).toHaveLength(1);
    expect(frames.statuses).toEqual([502]);
  } finally {
    await page.close();
  }
});
