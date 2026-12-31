import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type ServerTimezoneView = { timezone: string; version: number };
type ServerTimezoneFieldError = { field: string; code: string; message: string };
type ServerTimezoneState = {
  status: string;
  timezone: string | null;
  version: number | null;
  error: string | null;
};

type ServerTimezoneRequestErrorInstance = Error & {
  code: string;
  status: number;
  fields: ServerTimezoneFieldError[];
  fieldMessage: (field: string) => string | undefined;
};

type SetupStatus = {
  completed: boolean;
  schema_version: number;
  config_file: string;
  config_error: string | null;
  provider_ready: boolean;
  server: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    postgres: {
      host: string;
      port: number;
      database: string;
      username: string;
      has_password: boolean;
      sslmode: string | null;
    };
    redis: {
      host: string;
      port: number;
      database: number;
      username: string | null;
      has_password: boolean;
      tls: boolean;
    } | null;
  };
};

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

const formatModule = await vite.ssrLoadModule("/src/serverTimezoneFormat.ts");
const apiModule = await vite.ssrLoadModule("/src/serverTimezoneApi.ts");
const contextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const selectModule = await vite.ssrLoadModule("/src/TimezoneSelect.tsx");
const sectionModule = await vite.ssrLoadModule("/src/ServerTimezoneSection.tsx");
const settingsModule = await vite.ssrLoadModule("/src/ServerSettings.tsx");

type DisplayTimezoneState = {
  status: "idle" | "loading" | "ready" | "error" | "unavailable";
  timezone: string | null;
};

const {
  utcOffsetLabel,
  SERVER_TIME_PLACEHOLDER,
  resolveDisplayTimezone,
  isTimezoneUnconfirmed,
  formatDateTimeInZone,
  formatTimeInZone,
  formatIsoDateInZone,
} = formatModule as {
  utcOffsetLabel: (timeZone: string, instant?: Date) => string | null;
  SERVER_TIME_PLACEHOLDER: string;
  resolveDisplayTimezone: (
    state: DisplayTimezoneState,
    browserTimezone?: string | null,
  ) => string | null;
  isTimezoneUnconfirmed: (state: DisplayTimezoneState) => boolean;
  formatDateTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string;
  formatTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string;
  formatIsoDateInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string | null;
};

const { readServerTimezone, updateServerTimezone, ServerTimezoneRequestError } =
  apiModule as {
    readServerTimezone: (signal?: AbortSignal) => Promise<ServerTimezoneView>;
    updateServerTimezone: (input: {
      timezone: string;
      expected_version: number;
    }) => Promise<ServerTimezoneView>;
    ServerTimezoneRequestError: new (
      code: string,
      message: string,
      status: number,
      fields?: ServerTimezoneFieldError[],
    ) => ServerTimezoneRequestErrorInstance;
  };

const {
  initialServerTimezoneState,
  serverTimezoneReducer,
  ServerTimezoneProvider,
  useServerTimezone,
  useDisplayTimezone,
} = contextModule as {
  initialServerTimezoneState: (
    mode: "authenticated" | "unavailable",
  ) => ServerTimezoneState;
  serverTimezoneReducer: (
    state: ServerTimezoneState,
    action: Record<string, unknown>,
  ) => ServerTimezoneState;
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    children: React.ReactNode;
    initialState?: ServerTimezoneState;
  }>;
  useServerTimezone: () => unknown;
  useDisplayTimezone: () => string | null;
};

const { TimezoneSelect } = selectModule as {
  TimezoneSelect: React.ComponentType<{
    id: string;
    value: string;
    onChange: (value: string) => void;
    required?: boolean;
    disabled?: boolean;
    invalid?: boolean;
    describedBy?: string;
  }>;
};

const {
  ServerTimezoneSectionView,
  INVALID_TIMEZONE_MESSAGE,
  CONFLICT_MESSAGE,
  LOAD_FALLBACK_MESSAGE,
  SAVE_FALLBACK_MESSAGE,
  NETWORK_MESSAGE,
  AUTH_MESSAGE,
} = sectionModule as {
  ServerTimezoneSectionView: React.ComponentType<{
    state: ServerTimezoneState;
    onSaved: (view: ServerTimezoneView) => void;
    onRefresh: () => Promise<ServerTimezoneView | null>;
  }>;
  INVALID_TIMEZONE_MESSAGE: string;
  CONFLICT_MESSAGE: string;
  LOAD_FALLBACK_MESSAGE: string;
  SAVE_FALLBACK_MESSAGE: string;
  NETWORK_MESSAGE: string;
  AUTH_MESSAGE: string;
};

const { ServerSettings } = settingsModule as {
  ServerSettings: React.ComponentType<{
    status: SetupStatus | null | undefined;
    onRefresh: () => Promise<void>;
  }>;
};

type FetchCall = { url: string; init: RequestInit | undefined };

async function withFetch<T>(
  handler: (
    url: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response,
  run: (calls: FetchCall[]) => Promise<T>,
): Promise<T> {
  const original = globalThis.fetch;
  const calls: FetchCall[] = [];
  globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : (input as { url: string }).url;
    calls.push({ url, init });
    return handler(url, init);
  }) as typeof fetch;
  try {
    return await run(calls);
  } finally {
    globalThis.fetch = original;
  }
}

function stubCookie(cookie: string): () => void {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    writable: true,
    value: { cookie },
  });
  return () => {
    if (descriptor) {
      Object.defineProperty(globalThis, "document", descriptor);
    } else {
      delete (globalThis as { document?: unknown }).document;
    }
  };
}

test("utcOffsetLabel formats offsets like the backend resolver", () => {
  const winter = new Date("2026-01-15T00:00:00Z");
  const summer = new Date("2026-07-15T00:00:00Z");
  assert.equal(utcOffsetLabel("UTC", winter), "UTC+0");
  assert.equal(utcOffsetLabel("Asia/Seoul", winter), "UTC+9");
  assert.equal(utcOffsetLabel("Asia/Kolkata", winter), "UTC+5:30");
  assert.equal(utcOffsetLabel("Asia/Kathmandu", winter), "UTC+5:45");
  assert.equal(utcOffsetLabel("Asia/Dubai", winter), "UTC+4");
  assert.equal(utcOffsetLabel("America/New_York", winter), "UTC-5");
  assert.equal(utcOffsetLabel("America/New_York", summer), "UTC-4");
});

test("utcOffsetLabel rejects invalid inputs and unsupported labels", () => {
  assert.equal(utcOffsetLabel("", new Date()), null);
  assert.equal(utcOffsetLabel("   ", new Date()), null);
  assert.equal(utcOffsetLabel(123 as unknown as string, new Date()), null);
  assert.equal(utcOffsetLabel(null as unknown as string, new Date()), null);
  assert.equal(utcOffsetLabel("Mars/Phobos", new Date()), null);
  assert.equal(utcOffsetLabel("Asia/Seoul", new Date(Number.NaN)), null);
});

test("utcOffsetLabel normalizes unicode minus and rejects non-offset labels", () => {
  const original = Intl.DateTimeFormat;
  const stub = (label: string) =>
    function DateTimeFormat() {
      return {
        formatToParts: () => [{ type: "timeZoneName", value: label }],
      };
    };
  try {
    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: stub("GMT\u22125"),
    });
    assert.equal(
      utcOffsetLabel("America/New_York", new Date("2026-01-15T00:00:00Z")),
      "UTC-5",
    );

    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: stub("KST"),
    });
    assert.equal(utcOffsetLabel("Asia/Seoul"), null);

    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: stub("UTC"),
    });
    assert.equal(utcOffsetLabel("UTC"), "UTC+0");
  } finally {
    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: original,
    });
  }
});

test("SERVER_TIME_PLACEHOLDER is the dash placeholder", () => {
  assert.equal(SERVER_TIME_PLACEHOLDER, "-");
});

test("resolveDisplayTimezone uses only the server timezone outside unavailable mode", () => {
  assert.equal(
    resolveDisplayTimezone({ status: "ready", timezone: "Asia/Seoul" }, "America/New_York"),
    "Asia/Seoul",
  );
  assert.equal(
    resolveDisplayTimezone(
      { status: "loading", timezone: "Asia/Seoul" },
      "America/New_York",
    ),
    "Asia/Seoul",
  );
  assert.equal(
    resolveDisplayTimezone(
      { status: "error", timezone: "  Asia/Seoul  " },
      "America/New_York",
    ),
    "Asia/Seoul",
  );
  assert.equal(
    resolveDisplayTimezone(
      { status: "ready", timezone: "Mars/Phobos" },
      "America/New_York",
    ),
    null,
  );
  for (const status of ["idle", "loading", "error"] as const) {
    assert.equal(
      resolveDisplayTimezone({ status, timezone: null }, "America/New_York"),
      null,
      `status ${status} must not fall back to the browser timezone`,
    );
  }
});

test("isTimezoneUnconfirmed distinguishes pending/error lookups from a known or unavailable zone", () => {
  assert.equal(isTimezoneUnconfirmed({ status: "idle", timezone: null }), true);
  assert.equal(isTimezoneUnconfirmed({ status: "loading", timezone: null }), true);
  assert.equal(isTimezoneUnconfirmed({ status: "error", timezone: null }), true);
  assert.equal(isTimezoneUnconfirmed({ status: "error", timezone: "Asia/Seoul" }), false);
  assert.equal(isTimezoneUnconfirmed({ status: "ready", timezone: "Asia/Seoul" }), false);
  assert.equal(isTimezoneUnconfirmed({ status: "ready", timezone: "Mars/Phobos" }), true);
  // Unavailable mode has an explicit neutral display timezone, not an unconfirmed state.
  assert.equal(isTimezoneUnconfirmed({ status: "unavailable", timezone: null }), false);
});

test("timezone lookup failure recovers after retry", () => {
  const failed = serverTimezoneReducer(initialServerTimezoneState("authenticated"), {
    type: "failed",
    message: "서버에 연결할 수 없습니다.",
  });
  assert.equal(failed.status, "error");
  const retrying = serverTimezoneReducer(failed, { type: "loading" });
  assert.equal(retrying.status, "loading");
  assert.equal(retrying.error, null);
  const recovered = serverTimezoneReducer(retrying, {
    type: "loaded",
    view: { timezone: "Asia/Seoul", version: 1 },
  });
  assert.deepEqual(recovered, {
    status: "ready",
    timezone: "Asia/Seoul",
    version: 1,
    error: null,
  });
});

test("resolveDisplayTimezone falls back to browser or UTC only when unavailable", () => {
  assert.equal(
    resolveDisplayTimezone(
      { status: "unavailable", timezone: null },
      "America/New_York",
    ),
    "America/New_York",
  );
  assert.equal(
    resolveDisplayTimezone(
      { status: "unavailable", timezone: "Asia/Seoul" },
      "  America/New_York  ",
    ),
    "America/New_York",
  );
  assert.equal(
    resolveDisplayTimezone(
      { status: "unavailable", timezone: null },
      "Mars/Phobos",
    ),
    "UTC",
  );
  assert.equal(
    resolveDisplayTimezone({ status: "unavailable", timezone: null }, null),
    "UTC",
  );
  assert.equal(
    resolveDisplayTimezone({ status: "unavailable", timezone: null }, "   "),
    "UTC",
  );
});

test("formatDateTimeInZone and formatTimeInZone format in the explicit timezone", () => {
  const instant = "2026-06-15T18:30:00Z";
  const date = new Date(instant);

  const seoulDate = formatDateTimeInZone(instant, "Asia/Seoul");
  const newYorkDate = formatDateTimeInZone(instant, "America/New_York");
  assert.equal(
    seoulDate,
    new Intl.DateTimeFormat("ko-KR", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    newYorkDate,
    new Intl.DateTimeFormat("ko-KR", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "America/New_York",
    }).format(date),
  );
  assert.notEqual(seoulDate, newYorkDate);

  const seoulTime = formatTimeInZone(instant, "Asia/Seoul");
  const newYorkTime = formatTimeInZone(instant, "America/New_York");
  assert.equal(
    seoulTime,
    new Intl.DateTimeFormat("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    newYorkTime,
    new Intl.DateTimeFormat("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "America/New_York",
    }).format(date),
  );
  assert.notEqual(seoulTime, newYorkTime);
});

test("formatDateTimeInZone and formatTimeInZone return the placeholder for invalid inputs", () => {
  for (const format of [formatDateTimeInZone, formatTimeInZone]) {
    assert.equal(format(null, "Asia/Seoul"), SERVER_TIME_PLACEHOLDER);
    assert.equal(format(undefined, "Asia/Seoul"), SERVER_TIME_PLACEHOLDER);
    assert.equal(format("", "Asia/Seoul"), SERVER_TIME_PLACEHOLDER);
    assert.equal(format("not-a-date", "Asia/Seoul"), SERVER_TIME_PLACEHOLDER);
    assert.equal(format("2026-06-15T18:30:00Z", null), SERVER_TIME_PLACEHOLDER);
    assert.equal(format("2026-06-15T18:30:00Z", undefined), SERVER_TIME_PLACEHOLDER);
    assert.equal(format("2026-06-15T18:30:00Z", ""), SERVER_TIME_PLACEHOLDER);
    assert.equal(
      format("2026-06-15T18:30:00Z", "Mars/Phobos"),
      SERVER_TIME_PLACEHOLDER,
    );
  }
});

test("formatIsoDateInZone returns the calendar date in the explicit timezone", () => {
  const instant = "2027-01-23T02:00:00Z";
  assert.equal(formatIsoDateInZone(instant, "Asia/Seoul"), "2027-01-23");
  assert.equal(formatIsoDateInZone(instant, "America/New_York"), "2027-01-22");
  assert.equal(formatIsoDateInZone(null, "Asia/Seoul"), null);
  assert.equal(formatIsoDateInZone(undefined, "Asia/Seoul"), null);
  assert.equal(formatIsoDateInZone("", "Asia/Seoul"), null);
  assert.equal(formatIsoDateInZone("not-a-date", "Asia/Seoul"), null);
  assert.equal(formatIsoDateInZone(instant, null), null);
  assert.equal(formatIsoDateInZone(instant, undefined), null);
  assert.equal(formatIsoDateInZone(instant, ""), null);
  assert.equal(formatIsoDateInZone(instant, "Mars/Phobos"), null);
});

test("formatters never retry Intl without an explicit timezone", () => {
  const original = Intl.DateTimeFormat;
  const calls: Array<{ locale: unknown; timeZone: unknown }> = [];
  const stub = function DateTimeFormat(
    locale?: unknown,
    options?: Record<string, unknown>,
  ) {
    calls.push({ locale, timeZone: options?.timeZone });
    if (locale !== undefined) {
      throw new RangeError("invalid time zone");
    }
    return new original(
      locale as string | undefined,
      options as Intl.DateTimeFormatOptions | undefined,
    );
  };
  try {
    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: stub,
    });
    assert.equal(
      formatDateTimeInZone("2026-06-15T18:30:00Z", "Asia/Seoul"),
      SERVER_TIME_PLACEHOLDER,
    );
    assert.equal(
      formatTimeInZone("2026-06-15T18:30:00Z", "Asia/Seoul"),
      SERVER_TIME_PLACEHOLDER,
    );
    assert.equal(
      formatIsoDateInZone("2026-06-15T18:30:00Z", "Asia/Seoul"),
      null,
    );
  } finally {
    Object.defineProperty(Intl, "DateTimeFormat", {
      configurable: true,
      writable: true,
      value: original,
    });
  }
  assert.ok(calls.length > 0);
  for (const call of calls) {
    assert.equal(call.timeZone, "Asia/Seoul");
  }
});

test("readServerTimezone requests the timezone endpoint without CSRF", async () => {
  const signal = new AbortController().signal;
  await withFetch(
    () =>
      new Response(JSON.stringify({ timezone: "Asia/Seoul", version: 2 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    async (calls) => {
      const view = await readServerTimezone(signal);
      assert.deepEqual(view, { timezone: "Asia/Seoul", version: 2 });
      assert.equal(calls.length, 1);
      const call = calls[0];
      assert.equal(call.url, "/api/v1/settings/timezone");
      assert.equal(call.init?.method, "GET");
      assert.equal(call.init?.cache, "no-store");
      assert.equal(call.init?.signal, signal);
      const headers = new Headers(call.init?.headers);
      assert.equal(headers.get("X-CSRF-Token"), null);
    },
  );
});

test("updateServerTimezone sends JSON with the CSRF token", async () => {
  const restore = stubCookie("__Host-pda-csrf=csrf-token-123");
  try {
    await withFetch(
      () =>
        new Response(JSON.stringify({ timezone: "Asia/Kolkata", version: 3 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      async (calls) => {
        const view = await updateServerTimezone({
          timezone: "Asia/Kolkata",
          expected_version: 2,
        });
        assert.deepEqual(view, { timezone: "Asia/Kolkata", version: 3 });
        const call = calls[0];
        assert.equal(call.url, "/api/v1/settings/timezone");
        assert.equal(call.init?.method, "PUT");
        assert.equal(call.init?.cache, "no-store");
        const headers = new Headers(call.init?.headers);
        assert.equal(headers.get("Content-Type"), "application/json");
        assert.equal(headers.get("X-CSRF-Token"), "csrf-token-123");
        assert.deepEqual(JSON.parse(String(call.init?.body)), {
          timezone: "Asia/Kolkata",
          expected_version: 2,
        });
      },
    );
  } finally {
    restore();
  }
});

test("updateServerTimezone maps 422 field errors", async () => {
  const restore = stubCookie("__Host-pda-csrf=token");
  try {
    await withFetch(
      () =>
        new Response(
          JSON.stringify({
            code: "invalid_timezone",
            message: "유효한 IANA 시간대를 입력해 주세요.",
            fields: [
              {
                field: "timezone",
                code: "invalid_timezone",
                message: "유효한 IANA 시간대를 입력해 주세요.",
              },
            ],
          }),
          { status: 422 },
        ),
      async () => {
        await assert.rejects(
          () =>
            updateServerTimezone({
              timezone: "Mars/Phobos",
              expected_version: 0,
            }),
          (error: unknown) => {
            assert.ok(error instanceof ServerTimezoneRequestError);
            assert.equal(error.code, "invalid_timezone");
            assert.equal(error.status, 422);
            assert.equal(error.message, "유효한 IANA 시간대를 입력해 주세요.");
            assert.equal(error.fields.length, 1);
            assert.equal(
              error.fieldMessage("timezone"),
              "유효한 IANA 시간대를 입력해 주세요.",
            );
            assert.equal(error.fieldMessage("origin"), undefined);
            return true;
          },
        );
      },
    );
  } finally {
    restore();
  }
});

for (const scenario of [
  {
    name: "409 conflict",
    status: 409,
    payload: {
      code: "server_timezone_conflict",
      message: "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
    },
  },
  {
    name: "503 storage unavailable",
    status: 503,
    payload: {
      code: "storage_unavailable",
      message: "서버 시간대 저장소에 연결할 수 없습니다.",
    },
  },
]) {
  test(`updateServerTimezone preserves the ${scenario.name} envelope`, async () => {
    const restore = stubCookie("__Host-pda-csrf=token");
    try {
      await withFetch(
        () => new Response(JSON.stringify(scenario.payload), { status: scenario.status }),
        async () => {
          await assert.rejects(
            () =>
              updateServerTimezone({
                timezone: "Asia/Tokyo",
                expected_version: 0,
              }),
            (error: unknown) => {
              assert.ok(error instanceof ServerTimezoneRequestError);
              assert.equal(error.code, scenario.payload.code);
              assert.equal(error.status, scenario.status);
              assert.equal(error.message, scenario.payload.message);
              assert.deepEqual(error.fields, []);
              return true;
            },
          );
        },
      );
    } finally {
      restore();
    }
  });
}

test("malformed error envelopes fall back to the default code and message", async () => {
  const restore = stubCookie("__Host-pda-csrf=token");
  try {
    await withFetch(
      () =>
        new Response(
          JSON.stringify({
            code: 42,
            message: "",
            fields: [
              { field: "timezone", code: "invalid_timezone", message: 123 },
              { field: "timezone", code: "invalid_timezone", message: "valid" },
              { field: 1, code: "x", message: "y" },
            ],
          }),
          { status: 500 },
        ),
      async () => {
        await assert.rejects(
          () =>
            updateServerTimezone({
              timezone: "UTC",
              expected_version: 0,
            }),
          (error: unknown) => {
            assert.ok(error instanceof ServerTimezoneRequestError);
            assert.equal(error.code, "server_timezone_request_failed");
            assert.equal(error.message, "서버 시간대 요청을 처리할 수 없습니다.");
            assert.equal(error.status, 500);
            assert.deepEqual(error.fields, [
              { field: "timezone", code: "invalid_timezone", message: "valid" },
            ]);
            return true;
          },
        );
      },
    );

    await withFetch(
      () => new Response("not-json", { status: 503 }),
      async () => {
        await assert.rejects(
          () =>
            updateServerTimezone({
              timezone: "UTC",
              expected_version: 0,
            }),
          (error: unknown) => {
            assert.ok(error instanceof ServerTimezoneRequestError);
            assert.equal(error.code, "server_timezone_request_failed");
            assert.equal(error.message, "서버 시간대 요청을 처리할 수 없습니다.");
            assert.equal(error.status, 503);
            assert.deepEqual(error.fields, []);
            return true;
          },
        );
      },
    );
  } finally {
    restore();
  }
});

test("network failures become network_error with status 0", async () => {
  await withFetch(
    () => Promise.reject(new TypeError("Failed to fetch")),
    async () => {
      await assert.rejects(
        () => readServerTimezone(),
        (error: unknown) => {
          assert.ok(error instanceof ServerTimezoneRequestError);
          assert.equal(error.code, "network_error");
          assert.equal(error.message, "서버에 연결할 수 없습니다.");
          assert.equal(error.status, 0);
          assert.deepEqual(error.fields, []);
          return true;
        },
      );
    },
  );
});

test("abort errors are rethrown instead of mapped to network_error", async () => {
  const abortError = new Error("aborted");
  abortError.name = "AbortError";
  await withFetch(
    () => Promise.reject(abortError),
    async () => {
      await assert.rejects(
        () => readServerTimezone(),
        (error: unknown) => error === abortError,
      );
    },
  );

  const controller = new AbortController();
  controller.abort();
  const failure = new Error("signal aborted");
  await withFetch(
    () => Promise.reject(failure),
    async () => {
      await assert.rejects(
        () => readServerTimezone(controller.signal),
        (error: unknown) => error === failure,
      );
    },
  );
});

test("2xx responses with malformed JSON or shape become invalid_response", async () => {
  await withFetch(
    () =>
      new Response(JSON.stringify({ timezone: "Asia/Seoul", version: "1" }), {
        status: 200,
      }),
    async () => {
      await assert.rejects(
        () => readServerTimezone(),
        (error: unknown) => {
          assert.ok(error instanceof ServerTimezoneRequestError);
          assert.equal(error.code, "invalid_response");
          assert.equal(error.message, "서버 시간대 응답을 해석할 수 없습니다.");
          assert.equal(error.status, 200);
          return true;
        },
      );
    },
  );

  await withFetch(
    () => new Response("not-json", { status: 200 }),
    async () => {
      await assert.rejects(
        () => readServerTimezone(),
        (error: unknown) => {
          assert.ok(error instanceof ServerTimezoneRequestError);
          assert.equal(error.code, "invalid_response");
          assert.equal(error.status, 200);
          return true;
        },
      );
    },
  );

  await withFetch(
    () =>
      new Response(JSON.stringify({ timezone: "Asia/Seoul", version: -1 }), {
        status: 200,
      }),
    async () => {
      await assert.rejects(
        () => readServerTimezone(),
        (error: unknown) =>
          error instanceof ServerTimezoneRequestError &&
          error.code === "invalid_response",
      );
    },
  );
});

test("serverTimezoneReducer covers initial, loading, loaded, saved, failed, and unavailable", () => {
  assert.deepEqual(initialServerTimezoneState("authenticated"), {
    status: "idle",
    timezone: null,
    version: null,
    error: null,
  });
  assert.deepEqual(initialServerTimezoneState("unavailable"), {
    status: "unavailable",
    timezone: null,
    version: null,
    error: null,
  });

  const ready = serverTimezoneReducer(initialServerTimezoneState("authenticated"), {
    type: "loaded",
    view: { timezone: "Asia/Seoul", version: 3 },
  });
  assert.deepEqual(ready, {
    status: "ready",
    timezone: "Asia/Seoul",
    version: 3,
    error: null,
  });

  const loading = serverTimezoneReducer(ready, { type: "loading" });
  assert.deepEqual(loading, {
    status: "loading",
    timezone: "Asia/Seoul",
    version: 3,
    error: null,
  });

  const failed = serverTimezoneReducer(
    { ...ready, error: "old" },
    { type: "failed", message: "서버에 연결할 수 없습니다." },
  );
  assert.deepEqual(failed, {
    status: "error",
    timezone: "Asia/Seoul",
    version: 3,
    error: "서버에 연결할 수 없습니다.",
  });

  const loadingFromError = serverTimezoneReducer(failed, { type: "loading" });
  assert.deepEqual(loadingFromError, {
    status: "loading",
    timezone: "Asia/Seoul",
    version: 3,
    error: null,
  });

  const saved = serverTimezoneReducer(failed, {
    type: "saved",
    view: { timezone: "Asia/Kolkata", version: 4 },
  });
  assert.deepEqual(saved, {
    status: "ready",
    timezone: "Asia/Kolkata",
    version: 4,
    error: null,
  });

  const unavailable = serverTimezoneReducer(saved, { type: "unavailable" });
  assert.deepEqual(unavailable, {
    status: "unavailable",
    timezone: null,
    version: null,
    error: null,
  });
});

test("TimezoneSelect keeps backward-compatible defaults and wires optional accessibility props", () => {
  const defaultHtml = renderToStaticMarkup(
    React.createElement(TimezoneSelect, {
      id: "connection-timezone",
      value: "Asia/Seoul",
      onChange: () => {},
    }),
  );
  const defaultInput = /<input[^>]*>/.exec(defaultHtml)?.[0] ?? "";
  assert.match(defaultInput, /\brequired=""/);
  assert.doesNotMatch(defaultInput, /\bdisabled=""/);
  assert.doesNotMatch(defaultInput, /aria-invalid=/);
  assert.doesNotMatch(defaultInput, /aria-describedby=/);
  const defaultButton = /<button[^>]*>/.exec(defaultHtml)?.[0] ?? "";
  assert.doesNotMatch(defaultButton, /\bdisabled=""/);

  const customHtml = renderToStaticMarkup(
    React.createElement(TimezoneSelect, {
      id: "server-timezone",
      value: "Asia/Kolkata",
      onChange: () => {},
      required: false,
      disabled: true,
      invalid: true,
      describedBy: "server-timezone-error",
    }),
  );
  const customInput = /<input[^>]*>/.exec(customHtml)?.[0] ?? "";
  assert.doesNotMatch(customInput, /\brequired=""/);
  assert.match(customInput, /\bdisabled=""/);
  assert.match(customInput, /aria-invalid="true"/);
  assert.match(customInput, /aria-describedby="server-timezone-error"/);
  const customButton = /<button[^>]*>/.exec(customHtml)?.[0] ?? "";
  assert.match(customButton, /\bdisabled=""/);
});

test("ServerTimezoneSection copy constants match the approved strings", () => {
  assert.equal(INVALID_TIMEZONE_MESSAGE, "유효한 IANA 시간대를 입력해 주세요.");
  assert.equal(
    CONFLICT_MESSAGE,
    "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
  );
  assert.equal(LOAD_FALLBACK_MESSAGE, "서버 시간대를 불러올 수 없습니다.");
  assert.equal(SAVE_FALLBACK_MESSAGE, "서버 시간대를 저장할 수 없습니다.");
  assert.equal(NETWORK_MESSAGE, "서버에 연결할 수 없습니다.");
  assert.equal(AUTH_MESSAGE, "인증을 다시 확인해 주세요.");
});

function renderSection(state: ServerTimezoneState): string {
  return renderToStaticMarkup(
    React.createElement(ServerTimezoneSectionView, {
      state,
      onSaved: () => {},
      onRefresh: async () => null,
    }),
  );
}

test("ServerTimezoneSectionView renders loading, unavailable, and no-timezone error states", () => {
  const loading = renderSection({
    status: "loading",
    timezone: null,
    version: null,
    error: null,
  });
  assert.match(loading, /<section aria-label="서버 시간대">/);
  assert.match(loading, /<h2>서버 시간대<\/h2>/);
  assert.match(loading, /role="status"/);
  assert.match(loading, /서버 시간대 확인 중/);

  const unavailable = renderSection({
    status: "unavailable",
    timezone: null,
    version: null,
    error: null,
  });
  assert.match(unavailable, /role="alert"/);
  assert.ok(unavailable.includes(LOAD_FALLBACK_MESSAGE));

  const error = renderSection({
    status: "error",
    timezone: null,
    version: null,
    error: AUTH_MESSAGE,
  });
  assert.ok(error.includes(AUTH_MESSAGE));
  assert.match(error, /다시 확인/);
  assert.doesNotMatch(error, /현재 시간대:/);

  const fallbackError = renderSection({
    status: "error",
    timezone: null,
    version: null,
    error: null,
  });
  assert.ok(fallbackError.includes(LOAD_FALLBACK_MESSAGE));
});

test("ServerTimezoneSectionView renders the current timezone and editable form", () => {
  const html = renderSection({
    status: "ready",
    timezone: "Asia/Seoul",
    version: 2,
    error: null,
  });
  assert.match(html, /현재 시간대:/);
  assert.ok(html.includes("<strong>Asia/Seoul</strong>"));
  assert.ok(html.includes("(UTC+9)"));
  assert.match(html, /<label for="server-timezone">시간대<\/label>/);
  assert.match(html, /id="server-timezone"/);
  assert.match(html, /value="Asia\/Seoul"/);
  assert.match(html, /aria-busy="false"/);
  assert.match(html, /시간대 저장/);
  assert.doesNotMatch(html, /aria-invalid=/);
  assert.doesNotMatch(html, /role="alert"/);
});

test("ServerTimezoneSectionView keeps the current timezone and form when refresh fails", () => {
  const html = renderSection({
    status: "error",
    timezone: "Asia/Seoul",
    version: 2,
    error: LOAD_FALLBACK_MESSAGE,
  });
  assert.ok(html.includes("<strong>Asia/Seoul</strong>"));
  assert.ok(html.includes(LOAD_FALLBACK_MESSAGE));
  assert.match(html, /다시 확인/);
  assert.match(html, /id="server-timezone"/);
  assert.match(html, /시간대 저장/);
});

test("ServerTimezoneSectionView does not expose implementation or infrastructure copy", () => {
  for (const state of [
    { status: "ready", timezone: "Asia/Seoul", version: 2, error: null },
    {
      status: "error",
      timezone: "Asia/Seoul",
      version: 2,
      error: LOAD_FALLBACK_MESSAGE,
    },
    { status: "error", timezone: null, version: null, error: AUTH_MESSAGE },
    { status: "unavailable", timezone: null, version: null, error: null },
  ] satisfies ServerTimezoneState[]) {
    const html = renderSection(state);
    assert.doesNotMatch(
      html,
      /YAML|CSRF|Redis|DB|버전|version|재시작|restart|server_timezone_conflict|invalid_timezone/i,
    );
  }
});

test("useServerTimezone requires the provider", () => {
  function Outside() {
    useServerTimezone();
    return null;
  }
  assert.throws(
    () => renderToStaticMarkup(React.createElement(Outside)),
    /useServerTimezone must be used within ServerTimezoneProvider/,
  );
});

test("useDisplayTimezone exposes the server timezone and falls back only when unavailable", () => {
  function Probe() {
    const zone = useDisplayTimezone();
    return React.createElement("span", null, zone ?? "none");
  }
  function renderProbe(
    mode: "authenticated" | "unavailable",
    state: ServerTimezoneState,
  ): string {
    return renderToStaticMarkup(
      React.createElement(
        ServerTimezoneProvider,
        { mode, initialState: state },
        React.createElement(Probe),
      ),
    );
  }

  assert.equal(
    renderProbe("authenticated", {
      status: "ready",
      timezone: "Asia/Seoul",
      version: 1,
      error: null,
    }),
    "<span>Asia/Seoul</span>",
  );
  assert.equal(
    renderProbe("authenticated", {
      status: "loading",
      timezone: null,
      version: null,
      error: null,
    }),
    "<span>none</span>",
  );
  assert.equal(
    renderProbe("authenticated", {
      status: "error",
      timezone: "Asia/Seoul",
      version: 1,
      error: LOAD_FALLBACK_MESSAGE,
    }),
    "<span>Asia/Seoul</span>",
  );

  const browserZone = new Intl.DateTimeFormat().resolvedOptions().timeZone;
  let expectedFallback = "UTC";
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: browserZone });
    expectedFallback = browserZone;
  } catch {
    expectedFallback = "UTC";
  }
  assert.equal(
    renderProbe("unavailable", {
      status: "unavailable",
      timezone: null,
      version: null,
      error: null,
    }),
    `<span>${expectedFallback}</span>`,
  );
});

test("useDisplayTimezone requires the provider", () => {
  function Outside() {
    useDisplayTimezone();
    return null;
  }
  assert.throws(
    () => renderToStaticMarkup(React.createElement(Outside)),
    /useServerTimezone must be used within ServerTimezoneProvider/,
  );
});

test("ServerSettings renders the timezone section before the connection section", () => {
  const status: SetupStatus = {
    completed: false,
    schema_version: 1,
    config_file: "config.yaml",
    config_error: null,
    provider_ready: false,
    server: {
      origin: "https://testserver",
      timezone: "Asia/Seoul",
      auth_mode: "enforce",
      postgres: {
        host: "db.example.test",
        port: 5432,
        database: "app",
        username: "app",
        has_password: true,
        sslmode: null,
      },
      redis: null,
    },
  };
  const html = renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: {
          status: "ready",
          timezone: "Asia/Seoul",
          version: 1,
          error: null,
        },
      },
      React.createElement(ServerSettings, {
        status,
        onRefresh: async () => {},
      }),
    ),
  );
  assert.match(html, /서버 시간대/);
  assert.ok(html.includes("현재 시간대:"));
  assert.ok(html.includes("<strong>Asia/Seoul</strong>"));
  assert.match(html, /DB\/Redis 연결 설정/);
  assert.ok(html.indexOf("서버 시간대") < html.indexOf("DB/Redis 연결 설정"));
});
