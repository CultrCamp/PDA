import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_IMAP_PORT,
  DEFAULT_SMTP_PORT,
  MAIL_MODE_LABELS,
  MAIL_MODES,
  buildMailAccountCreatePayload,
  buildMailAccountUpdatePayload,
  classifyMailLoadFailure,
  createInitialMailAccountForm,
  mailErrorMessage,
  validateMailAccountForm,
} from "../src/mailAccounts.ts";
import type { MailAccountFormState } from "../src/mailAccounts.ts";
import {
  MailRequestError,
  addMailAllowlist,
  createMailAccount,
  deleteMailAccount,
  listMailAccounts,
  setMailReauthHandler,
  updateMailAccount,
} from "../src/mailApi.ts";
import type { MailAccountItem } from "../src/mailApi.ts";

function account(overrides: Partial<MailAccountItem> = {}): MailAccountItem {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    label: "업무",
    mode: "smtp_imap",
    enabled: true,
    access: { read: true, write: false },
    smtp: {
      host: "smtp.example.test",
      port: 587,
      tls: true,
      username_set: true,
      password_set: true,
    },
    imap: {
      host: "imap.example.test",
      port: 993,
      tls: true,
      username_set: true,
      password_set: true,
    },
    created_at: "2026-12-27T00:00:00Z",
    updated_at: "2026-12-27T00:00:00Z",
    ...overrides,
  };
}

function validForm(
  overrides: Partial<MailAccountFormState> = {},
): MailAccountFormState {
  return {
    ...createInitialMailAccountForm(),
    label: "업무",
    smtpHost: "smtp.example.test",
    imapHost: "imap.example.test",
    ...overrides,
  };
}

test("mode labels and defaults match the backend contract", () => {
  assert.deepEqual(MAIL_MODES, ["smtp_imap", "smtp", "imap"]);
  assert.deepEqual(MAIL_MODE_LABELS, {
    smtp_imap: "SMTP+IMAP",
    smtp: "SMTP만",
    imap: "IMAP만",
  });
  assert.equal(DEFAULT_SMTP_PORT, 587);
  assert.equal(DEFAULT_IMAP_PORT, 993);
});

test("create form starts with default ports, TLS, enabled and empty credentials", () => {
  const form = createInitialMailAccountForm();
  assert.deepEqual(form, {
    label: "",
    mode: "smtp_imap",
    enabled: true,
    read: false,
    write: false,
    smtpHost: "",
    smtpPort: "587",
    smtpTls: true,
    smtpUsername: "",
    smtpPassword: "",
    imapHost: "",
    imapPort: "993",
    imapTls: true,
    imapUsername: "",
    imapPassword: "",
  });
});

test("edit form copies public fields but always starts credentials empty", () => {
  const form = createInitialMailAccountForm(
    account({
      label: "개인",
      mode: "smtp",
      enabled: false,
      access: { read: false, write: true },
      smtp: {
        host: "smtp.example.test",
        port: 2525,
        tls: false,
        username_set: true,
        password_set: true,
      },
      imap: {
        host: null,
        port: null,
        tls: false,
        username_set: true,
        password_set: true,
      },
    }),
  );
  assert.equal(form.label, "개인");
  assert.equal(form.mode, "smtp");
  assert.equal(form.enabled, false);
  assert.equal(form.read, false);
  assert.equal(form.write, true);
  assert.equal(form.smtpHost, "smtp.example.test");
  assert.equal(form.smtpPort, "2525");
  assert.equal(form.smtpTls, false);
  assert.equal(form.smtpUsername, "");
  assert.equal(form.smtpPassword, "");
  assert.equal(form.imapHost, "");
  assert.equal(form.imapPort, "993");
  assert.equal(form.imapTls, false);
  assert.equal(form.imapUsername, "");
  assert.equal(form.imapPassword, "");
});

test("validation requires label, mode-relevant hosts and valid ports", () => {
  const empty = createInitialMailAccountForm();
  assert.deepEqual(validateMailAccountForm(empty, false), {
    label: "이름을 입력해 주세요.",
    smtpHost: "호스트를 입력해 주세요.",
    imapHost: "호스트를 입력해 주세요.",
  });

  assert.deepEqual(validateMailAccountForm(validForm(), false), {});
  assert.deepEqual(validateMailAccountForm(validForm(), true), {});

  assert.equal(
    validateMailAccountForm(validForm({ label: "a".repeat(64) }), false).label,
    undefined,
  );
  assert.equal(
    validateMailAccountForm(validForm({ label: "a".repeat(65) }), false).label,
    "이름은 64자 이하로 입력해 주세요.",
  );

  const smtpOnly = validateMailAccountForm(
    validForm({ mode: "smtp", smtpHost: "", imapHost: "" }),
    false,
  );
  assert.equal(smtpOnly.smtpHost, "호스트를 입력해 주세요.");
  assert.equal(smtpOnly.imapHost, undefined);

  const imapOnly = validateMailAccountForm(
    validForm({ mode: "imap", smtpHost: "", imapHost: "" }),
    false,
  );
  assert.equal(imapOnly.smtpHost, undefined);
  assert.equal(imapOnly.imapHost, "호스트를 입력해 주세요.");

  for (const badPort of ["", "0", "65536", "abc", "12.5"]) {
    const errors = validateMailAccountForm(
      validForm({ mode: "smtp", smtpPort: badPort, imapPort: badPort }),
      false,
    );
    assert.ok(errors.smtpPort, `expected error for port ${JSON.stringify(badPort)}`);
    assert.equal(errors.imapPort, undefined);
  }
  assert.deepEqual(
    validateMailAccountForm(
      validForm({ smtpPort: "1", imapPort: "65535" }),
      false,
    ),
    {},
  );
});

test("create payload trims fields and omits mode-irrelevant endpoints", () => {
  const form = validForm({
    label: "  업무  ",
    mode: "smtp",
    enabled: false,
    read: true,
    write: true,
    smtpHost: "  smtp.example.test  ",
    smtpPort: "2525",
    smtpTls: false,
    smtpUsername: "  sender@example.test  ",
    smtpPassword: "smtp-secret",
    imapHost: "imap.example.test",
    imapUsername: "imap-user",
    imapPassword: "imap-secret",
  });
  assert.deepEqual(buildMailAccountCreatePayload(form), {
    label: "업무",
    mode: "smtp",
    enabled: false,
    access: { read: true, write: true },
    smtp: {
      host: "smtp.example.test",
      port: 2525,
      tls: false,
      username: "sender@example.test",
      password: "smtp-secret",
    },
  });

  const imap = buildMailAccountCreatePayload({ ...form, mode: "imap" });
  assert.equal("smtp" in imap, false);
  assert.deepEqual(imap.imap, {
    host: "imap.example.test",
    port: 993,
    tls: true,
    username: "imap-user",
    password: "imap-secret",
  });

  const both = buildMailAccountCreatePayload({ ...form, mode: "smtp_imap" });
  assert.ok(both.smtp);
  assert.ok(both.imap);

  const noCredentials = buildMailAccountCreatePayload({
    ...form,
    smtpUsername: "   ",
    smtpPassword: "",
  });
  assert.deepEqual(noCredentials.smtp, {
    host: "smtp.example.test",
    port: 2525,
    tls: false,
  });
});

test("update payload omits blank credentials and unchanged fields", () => {
  const original = account();
  const form = createInitialMailAccountForm(original);
  assert.deepEqual(buildMailAccountUpdatePayload(form, original), {});

  const renamed = buildMailAccountUpdatePayload(
    { ...form, label: "새 이름", enabled: false, write: true },
    original,
  );
  assert.deepEqual(renamed, {
    label: "새 이름",
    enabled: false,
    access: { read: true, write: true },
  });
  assert.equal("smtp" in renamed, false);
  assert.equal("imap" in renamed, false);

  const withPassword = buildMailAccountUpdatePayload(
    { ...form, smtpPassword: "new-secret", imapPassword: "imap-secret" },
    original,
  );
  assert.deepEqual(withPassword, {
    smtp: { password: "new-secret" },
    imap: { password: "imap-secret" },
  });

  const withUsername = buildMailAccountUpdatePayload(
    { ...form, smtpUsername: " new-user " },
    original,
  );
  assert.deepEqual(withUsername, {
    smtp: { username: "new-user" },
  });

  const modeChanged = buildMailAccountUpdatePayload(
    {
      ...form,
      mode: "imap",
      smtpHost: "smtp.changed.test",
      smtpPassword: "ignored-secret",
      imapHost: "imap.changed.test",
    },
    original,
  );
  assert.deepEqual(modeChanged, {
    mode: "imap",
    imap: { host: "imap.changed.test" },
  });
  assert.equal("smtp" in modeChanged, false);

  const smtpOriginal = account({
    mode: "smtp",
    imap: {
      host: null,
      port: null,
      tls: true,
      username_set: false,
      password_set: false,
    },
  });
  const switched = buildMailAccountUpdatePayload(
    {
      ...createInitialMailAccountForm(smtpOriginal),
      mode: "smtp_imap",
      imapHost: "imap.example.test",
    },
    smtpOriginal,
  );
  assert.deepEqual(switched, {
    mode: "smtp_imap",
    imap: { host: "imap.example.test", port: 993 },
  });
});

test("mailErrorMessage maps backend errors to safe Korean copy without secrets", () => {
  assert.equal(
    mailErrorMessage(
      new MailRequestError("mail_account_label_conflict", "conflict", 409),
    ),
    "같은 이름의 메일 계정이 이미 있습니다.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("forbidden", "raw", 403)),
    "이 작업을 수행할 권한이 없습니다.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("storage_unavailable", "raw", 503)),
    "메일 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("invalid_request", "raw", 422)),
    "입력값을 확인해 주세요.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("unknown_code", "raw", 422)),
    "입력값을 확인해 주세요.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("unknown_code", "raw", 401)),
    "로그인이 필요합니다. 다시 로그인해 주세요.",
  );
  assert.equal(
    mailErrorMessage(new MailRequestError("unknown_code", "raw", 500)),
    "메일 요청을 처리할 수 없습니다.",
  );

  const secret = "super-secret-password";
  const username = "sender@example.test";
  for (const error of [
    new MailRequestError(
      "mail_account_label_conflict",
      `${username} ${secret}`,
      409,
    ),
    new MailRequestError("unknown_code", `${username} ${secret}`, 500),
    new Error(`${username} ${secret}`),
  ]) {
    const message = mailErrorMessage(error);
    assert.equal(message.includes(secret), false);
    assert.equal(message.includes(username), false);
  }
});

test("classifyMailLoadFailure matches denied/degraded/stale/error states", () => {
  assert.equal(
    classifyMailLoadFailure(new MailRequestError("auth_required", "", 401), false),
    "denied",
  );
  assert.equal(
    classifyMailLoadFailure(new MailRequestError("forbidden", "", 403), true),
    "denied",
  );
  assert.equal(
    classifyMailLoadFailure(new MailRequestError("storage_unavailable", "", 503), true),
    "degraded",
  );
  assert.equal(
    classifyMailLoadFailure(new MailRequestError("request_error", "", 500), true),
    "stale",
  );
  assert.equal(
    classifyMailLoadFailure(new MailRequestError("request_error", "", 500), false),
    "error",
  );
  assert.equal(classifyMailLoadFailure(new Error("network"), true), "stale");
  assert.equal(classifyMailLoadFailure(new Error("network"), false), "error");
});

type RecordedCall = {
  url: string;
  init: RequestInit;
  headers: Headers;
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function withFetchStub<T>(
  handler: (call: RecordedCall) => Response | Promise<Response>,
  run: (calls: RecordedCall[], setCookie: (value: string) => void) => Promise<T>,
): Promise<T> {
  const originalFetch = globalThis.fetch;
  const originalDocument = (globalThis as { document?: unknown }).document;
  const calls: RecordedCall[] = [];
  let cookie = "__Host-pda-csrf=test-csrf";
  const setCookie = (value: string) => {
    cookie = value;
  };
  (globalThis as { document?: unknown }).document = {
    get cookie() {
      return cookie;
    },
  };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const call: RecordedCall = {
      url,
      init: init ?? {},
      headers: new Headers(init?.headers),
    };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
  try {
    return await run(calls, setCookie);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: unknown }).document;
    } else {
      (globalThis as { document?: unknown }).document = originalDocument;
    }
  }
}

test("mail API client uses CSRF, no-store and encodes account ids", async () => {
  const item = account();
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/accounts" && method === "GET") {
        return jsonResponse({ items: [item] });
      }
      if (call.url === "/api/v1/mail/accounts" && method === "POST") {
        return jsonResponse(item, 201);
      }
      if (call.url === "/api/v1/mail/accounts/account%2F1" && method === "PATCH") {
        return jsonResponse(item);
      }
      if (call.url === "/api/v1/mail/accounts/account%2F1" && method === "DELETE") {
        return jsonResponse({ deleted: true });
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls) => {
      assert.deepEqual(await listMailAccounts(), [item]);
      assert.equal(calls[0].init.cache, "no-store");
      assert.equal(calls[0].headers.get("X-CSRF-Token"), null);

      await createMailAccount({
        label: "업무",
        mode: "smtp",
        enabled: true,
        access: { read: true, write: false },
        smtp: { host: "smtp.example.test", port: 587, tls: true },
      });
      const createCall = calls[1];
      assert.equal(createCall.init.method, "POST");
      assert.equal(createCall.init.cache, "no-store");
      assert.equal(createCall.headers.get("X-CSRF-Token"), "test-csrf");
      assert.equal(createCall.headers.get("Content-Type"), "application/json");
      assert.deepEqual(JSON.parse(String(createCall.init.body)), {
        label: "업무",
        mode: "smtp",
        enabled: true,
        access: { read: true, write: false },
        smtp: { host: "smtp.example.test", port: 587, tls: true },
      });

      await updateMailAccount("account/1", { enabled: false });
      const updateCall = calls[2];
      assert.equal(updateCall.init.method, "PATCH");
      assert.equal(updateCall.headers.get("X-CSRF-Token"), "test-csrf");
      assert.deepEqual(JSON.parse(String(updateCall.init.body)), { enabled: false });

      assert.deepEqual(await deleteMailAccount("account/1"), { deleted: true });
      const deleteCall = calls[3];
      assert.equal(deleteCall.init.method, "DELETE");
      assert.equal(deleteCall.headers.get("X-CSRF-Token"), "test-csrf");
      assert.equal(deleteCall.init.cache, "no-store");
    },
  );
});

test("mail API client runs Passkey step-up once and retries mutations with the rotated CSRF token", async () => {
  const item = account();
  let stepUpCalls = 0;
  let createAttempts = 0;
  let allowlistAttempts = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/accounts" && method === "POST") {
        createAttempts += 1;
        if (createAttempts === 1) {
          return jsonResponse(
            { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
            403,
          );
        }
        return jsonResponse(item, 201);
      }
      if (call.url === "/api/v1/mail/allowlist" && method === "POST") {
        allowlistAttempts += 1;
        if (allowlistAttempts === 1) {
          return jsonResponse(
            { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
            403,
          );
        }
        return jsonResponse({ addresses: ["alice@example.test"] });
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setMailReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        const created = await createMailAccount({
          label: "업무",
          mode: "smtp",
          enabled: true,
          access: { read: true, write: false },
          smtp: { host: "smtp.example.test", port: 587, tls: true },
        });
        assert.deepEqual(created, item);
        assert.equal(stepUpCalls, 1);

        const allowlist = await addMailAllowlist("alice@example.test");
        assert.deepEqual(allowlist, { addresses: ["alice@example.test"] });
        assert.equal(stepUpCalls, 2);

        assert.deepEqual(
          calls.map((call) => `${call.init.method} ${call.url}`),
          [
            "POST /api/v1/mail/accounts",
            "POST /api/v1/mail/accounts",
            "POST /api/v1/mail/allowlist",
            "POST /api/v1/mail/allowlist",
          ],
        );
        assert.equal(calls[0].headers.get("X-CSRF-Token"), "test-csrf");
        assert.equal(calls[1].headers.get("X-CSRF-Token"), "csrf-new-1");
        assert.equal(calls[2].headers.get("X-CSRF-Token"), "csrf-new-1");
        assert.equal(calls[3].headers.get("X-CSRF-Token"), "csrf-new-2");
        assert.deepEqual(JSON.parse(String(calls[2].init.body)), {
          address: "alice@example.test",
        });
      } finally {
        setMailReauthHandler(null);
      }
    },
  );
});

test("mail API client surfaces a persistent step_up_required after one retry", async () => {
  let stepUpCalls = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/accounts/account%2F1" && method === "PATCH") {
        return jsonResponse(
          { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
          403,
        );
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setMailReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        await assert.rejects(
          updateMailAccount("account/1", { enabled: false }),
          (error: unknown) => {
            assert.ok(error instanceof MailRequestError);
            assert.equal(error.code, "step_up_required");
            assert.equal(error.status, 403);
            return true;
          },
        );
        assert.equal(stepUpCalls, 1);
        assert.equal(
          calls.filter(
            (call) =>
              call.url === "/api/v1/mail/accounts/account%2F1" &&
              (call.init.method ?? "GET").toUpperCase() === "PATCH",
          ).length,
          2,
        );
      } finally {
        setMailReauthHandler(null);
      }
    },
  );
});

test("mail API client throws typed errors with backend code and status", async () => {
  await withFetchStub(
    () =>
      jsonResponse(
        {
          code: "mail_account_label_conflict",
          message: "같은 이름의 메일 계정이 이미 있습니다.",
          trace_id: "00000000-0000-0000-0000-000000000099",
        },
        409,
      ),
    async () => {
      await assert.rejects(
        createMailAccount({
          label: "업무",
          mode: "smtp",
          enabled: true,
          access: { read: false, write: false },
          smtp: { host: "smtp.example.test", port: 587, tls: true },
        }),
        (error: unknown) => {
          assert.ok(error instanceof MailRequestError);
          assert.equal(error.code, "mail_account_label_conflict");
          assert.equal(error.status, 409);
          return true;
        },
      );
    },
  );
});
