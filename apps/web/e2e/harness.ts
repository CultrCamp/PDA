import { spawn, spawnSync } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import type { BrowserContext } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");

export type Harness = {
  origin: string;
  providerEndpoint: string;
  providerId: string;
  workdir: string;
  context: BrowserContext;
  controlUrl?: string;
};

export type HarnessMeta = {
  origin: string;
  providerEndpoint: string;
  workdir: string;
  setupToken: string;
  controlUrl: string;
};

export type ProviderSetup = {
  readonly providerKey: string;
  readonly capabilities: readonly string[];
  readonly capabilityModels: Readonly<Record<string, string>>;
};

function redactLogs(lines: string[]): string {
  return lines
    .join("\n")
    .replace(/setup_token=\S+/g, "setup_token=<redacted>");
}

export async function startHarnessServer(
  script = "tests/capture_e2e_server.py",
  markerPrefix = "capture_e2e",
  args: string[] = [],
): Promise<{
  child: ChildProcess;
  meta: HarnessMeta;
}> {
  const child = spawn("uv", ["run", "--locked", "python", script, ...args], {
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
  let controlUrl = "";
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
      resolve({ origin, providerEndpoint, workdir, setupToken, controlUrl });
    };

    const handleLine = (raw: string) => {
      const line = raw.replace(/\r$/, "");
      logs.push(line);
      if (logs.length > 300) logs.shift();
      if (line.startsWith(`${markerPrefix}_origin=`)) {
        origin = line.slice(`${markerPrefix}_origin=`.length);
      } else if (line.startsWith(`${markerPrefix}_provider=`)) {
        providerEndpoint = line.slice(`${markerPrefix}_provider=`.length);
      } else if (line.startsWith(`${markerPrefix}_control=`)) {
        controlUrl = line.slice(`${markerPrefix}_control=`.length);
      } else if (line.startsWith(`${markerPrefix}_workdir=`)) {
        workdir = line.slice(`${markerPrefix}_workdir=`.length);
      } else if (line.startsWith("setup_token=")) {
        setupToken = line.slice("setup_token=".length);
      } else if (line === `${markerPrefix}_ready=1`) {
        ready = true;
      } else if (line.startsWith(`${markerPrefix}_error=`)) {
        fail(line);
        return;
      } else if (line.startsWith(`${markerPrefix}_server_exit=`)) {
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
    child.once("error", (error) =>
      fail(`capture E2E server failed to spawn: ${error.message}`),
    );
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(`capture E2E server exited before ready (code=${code}, signal=${signal})`);
      }
    });
  });

  const meta = await metaReady;
  return { child, meta };
}

export function stopHarnessServer(child: ChildProcess, workdir: string): void {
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

export async function registerOwnerAndProvider(
  context: BrowserContext,
  meta: HarnessMeta,
  setup: ProviderSetup,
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
      async ({ endpoint, providerKey, capabilities, capabilityModels }) => {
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
            provider_key: providerKey,
            adapter_type: "openai_compatible",
            endpoint,
            capabilities,
            capability_models: capabilityModels,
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
        providerKey: setup.providerKey,
        capabilities: [...setup.capabilities],
        capabilityModels: { ...setup.capabilityModels },
      },
    );
    return provider.id;
  } finally {
    await page.close();
  }
}
