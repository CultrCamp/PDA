import type { Plugin } from "vite";

function hashVersion(input: string): string {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < input.length; i += 1) {
    const ch = input.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return `${(h2 >>> 0).toString(16).padStart(8, "0")}${(h1 >>> 0).toString(16).padStart(8, "0")}`;
}

export function renderServiceWorker(version: string, precacheUrls: readonly string[]): string {
  return `/* PDA Static-Shell-Only Service Worker (ADR-007 / NFR-02).
 * Sensitive /api/* and /health/* responses and any Cache-Control: no-store
 * responses are strictly bypassed and never written to Cache Storage.
 */
const CACHE_VERSION = ${JSON.stringify(version)};
const CACHE_PREFIX = "pda-shell-";
const SHELL_CACHE = CACHE_PREFIX + CACHE_VERSION;
const PRECACHE_URLS = ${JSON.stringify(precacheUrls)};

function isCacheableShellPath(pathname) {
  if (
    pathname.startsWith("/api/") ||
    pathname.startsWith("/health/") ||
    pathname === "/sw.js"
  ) {
    return false;
  }
  return (
    pathname === "/" ||
    pathname === "/index.html" ||
    pathname === "/manifest.webmanifest" ||
    pathname.startsWith("/assets/") ||
    pathname.startsWith("/icons/")
  );
}

function isCacheableResponse(response) {
  if (!response || !response.ok || response.status !== 200) return false;
  if (response.type && response.type !== "basic") return false;
  const cacheControl = (response.headers.get("cache-control") || "").toLowerCase();
  if (cacheControl.includes("no-store") || cacheControl.includes("private")) {
    return false;
  }
  return true;
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then(async (cache) => {
        await Promise.all(
          PRECACHE_URLS.map(async (url) => {
            try {
              const response = await fetch(new Request(url, { cache: "reload" }));
              if (isCacheableResponse(response)) {
                await cache.put(url, response.clone());
              }
            } catch {
              // Ignore optional asset precache errors when offline during install.
            }
          }),
        );
      })
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== SHELL_CACHE)
            .map((staleKey) => caches.delete(staleKey)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

// Web Push payloads are generic (notification id + severity + deep link only;
// never summary text). Tapping a notification opens an allowlisted same-origin
// path; anything else falls back to the inbox.
function safeDeepLink(value) {
  if (typeof value !== "string" || value.length === 0 || value.length > 2048) return "/app/inbox";
  if (!value.startsWith("/") || value.startsWith("//")) return "/app/inbox";
  if (value.includes("\\\\") || /[\\u0000-\\u001f\\u007f]/.test(value)) return "/app/inbox";
  const pathPart = value.split(/[?#]/, 1)[0];
  if (pathPart !== "/app" && !pathPart.startsWith("/app/")) return "/app/inbox";
  if (pathPart.split("/").some((segment) => segment === "." || segment === "..")) return "/app/inbox";
  let decoded;
  try {
    decoded = decodeURIComponent(pathPart);
  } catch {
    return "/app/inbox";
  }
  if (decoded.split("/").some((segment) => segment === "." || segment === "..")) return "/app/inbox";
  return value;
}

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = {};
  }
  if (!data || data.type !== "pda.notification") return;
  const severity = typeof data.severity === "string" ? data.severity : "NORMAL";
  const notificationId = typeof data.notification_id === "string" ? data.notification_id : "";
  const deepLink = safeDeepLink(data.deep_link);
  const title =
    severity === "CRITICAL"
      ? "긴급 알림"
      : severity === "HIGH"
        ? "중요 알림"
        : "새 알림";
  const body =
    severity === "CRITICAL"
      ? "긴급 알림이 도착했습니다. 앱을 열어 확인해 주세요."
      : "새 알림이 도착했습니다. 인박스에서 확인해 주세요.";
  event.waitUntil(
    self.registration
      .showNotification(title, {
        body,
        tag: notificationId || undefined,
        data: { notification_id: notificationId, deep_link: deepLink },
        requireInteraction: severity === "CRITICAL",
      })
      .catch(() => {
        // Permission may have been revoked; the durable inbox remains the source of truth.
      }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const target = safeDeepLink(data.deep_link);
  event.waitUntil(
    (async () => {
      const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const client of clients) {
        if (new URL(client.url).origin !== self.location.origin) continue;
        client.navigate(target).catch(() => {});
        return client.focus();
      }
      return self.clients.openWindow(target);
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Never intercept or cache API, health, or Service Worker script requests.
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/health/") ||
    url.pathname === "/sw.js"
  ) {
    return;
  }

  // SPA navigation requests: network-first, falling back to cached static shell.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (isCacheableResponse(response)) {
            const copy = response.clone();
            caches.open(SHELL_CACHE).then((cache) => cache.put("/index.html", copy));
          }
          return response;
        })
        .catch(async () => {
          const cached =
            (await caches.match("/index.html", { cacheName: SHELL_CACHE })) ||
            (await caches.match("/", { cacheName: SHELL_CACHE }));
          if (cached) return cached;
          return new Response("오프라인 상태입니다. 네트워크 연결 후 다시 시도해 주세요.", {
            status: 503,
            headers: {
              "Content-Type": "text/plain; charset=utf-8",
              "Cache-Control": "no-store",
            },
          });
        }),
    );
    return;
  }

  // Static shell assets only: cache-first with safe cache write.
  if (!isCacheableShellPath(url.pathname)) return;

  event.respondWith(
    caches.match(request, { cacheName: SHELL_CACHE }).then((cached) => {
      if (cached) return cached;
      return fetch(request).then((response) => {
        if (isCacheableResponse(response)) {
          const copy = response.clone();
          caches.open(SHELL_CACHE).then((cache) => cache.put(request, copy));
        }
        return response;
      });
    }),
  );
});
`;
}

const BASE_SHELL_URLS = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon.svg",
] as const;

export function pdaServiceWorkerPlugin(): Plugin {
  return {
    name: "pda-service-worker",
    configureServer(server) {
      server.middlewares.use("/sw.js", (_req, res) => {
        res.setHeader("Content-Type", "application/javascript; charset=utf-8");
        res.setHeader("Cache-Control", "no-store");
        res.setHeader("Service-Worker-Allowed", "/");
        res.end(renderServiceWorker("dev-shell", BASE_SHELL_URLS));
      });
    },
    generateBundle(_options, bundle) {
      // Precache the entry chunk, its static imports, and stylesheets. Lazy
      // chunks (for example Mermaid diagrams) are cached on demand by the
      // runtime fetch handler so install does not download the whole diagram
      // catalog.
      const staticChunks = new Set<string>();
      const collectStatic = (fileName: string) => {
        if (staticChunks.has(fileName)) return;
        const entry = bundle[fileName];
        if (!entry || entry.type !== "chunk") return;
        staticChunks.add(fileName);
        for (const imported of entry.imports) collectStatic(imported);
      };
      for (const [fileName, entry] of Object.entries(bundle)) {
        if (entry.type === "chunk" && entry.isEntry) collectStatic(fileName);
      }
      const builtAssets = Object.keys(bundle)
        .filter((fileName) => {
          if (/^assets\/.*\.css$/.test(fileName)) return true;
          return /^assets\/.*\.js$/.test(fileName) && staticChunks.has(fileName);
        })
        .sort()
        .map((fileName) => `/${fileName}`);
      const precacheUrls = [...BASE_SHELL_URLS, ...builtAssets];
      const fingerprint = builtAssets
        .map((assetPath) => {
          const entry = bundle[assetPath.slice(1)];
          if (!entry) return assetPath;
          const length =
            entry.type === "chunk"
              ? entry.code.length
              : typeof entry.source === "string"
                ? entry.source.length
                : entry.source.byteLength;
          return `${assetPath}:${length}`;
        })
        .join("|");
      const version = hashVersion(fingerprint || "static-shell");
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: renderServiceWorker(version, precacheUrls),
      });
    },
  };
}
