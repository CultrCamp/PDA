import assert from "node:assert/strict";
import test from "node:test";
import {
  conversationTtl,
  dateGroupLabel,
  groupByDate,
  presetDateRange,
  serverTimezoneLabel,
  unconfirmedDateGroupLabel,
} from "../src/dateGroups.ts";
import { readConversationMessages, searchHistoryMessages } from "../src/chat.ts";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

function urlOf(input: RequestInfo | URL): URL {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  return new URL(raw, "http://localhost");
}

test("dateGroupLabel computes today, yesterday, and date labels in the given timezone", () => {
  const now = new Date("2026-12-27T15:30:00Z");
  // Seoul is already 2026-12-28 00:30; New York is still 2026-12-27 10:30.
  assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", "Asia/Seoul", now), "어제");
  assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", "America/New_York", now), "오늘");
  assert.equal(dateGroupLabel("2026-12-27T15:10:00Z", "Asia/Seoul", now), "오늘");
  assert.equal(dateGroupLabel("2026-12-27T15:10:00Z", "America/New_York", now), "오늘");

  const later = new Date("2026-12-30T12:00:00Z");
  assert.equal(
    dateGroupLabel("2026-12-27T16:30:00Z", "Asia/Seoul", later),
    "2026년 12월 28일",
  );
  assert.equal(
    dateGroupLabel("2026-12-27T16:30:00Z", "America/New_York", later),
    "2026년 12월 27일",
  );
});

test("dateGroupLabel returns 날짜 없음 for missing data or invalid timezone/now", () => {
  const now = new Date("2026-12-27T15:30:00Z");
  assert.equal(dateGroupLabel(null, "Asia/Seoul", now), "날짜 없음");
  assert.equal(dateGroupLabel(undefined, "Asia/Seoul", now), "날짜 없음");
  assert.equal(dateGroupLabel("not-a-date", "Asia/Seoul", now), "날짜 없음");
  assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", null, now), "날짜 없음");
  assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", "Invalid/Zone", now), "날짜 없음");
  assert.equal(
    dateGroupLabel("2026-12-27T14:50:00Z", "Asia/Seoul", new Date("invalid")),
    "날짜 없음",
  );
});

test("unconfirmed server timezone is distinct from missing timestamps", () => {
  const now = new Date("2026-12-27T15:30:00Z");
  assert.equal(unconfirmedDateGroupLabel("idle"), "날짜 확인 중");
  assert.equal(unconfirmedDateGroupLabel("loading"), "날짜 확인 중");
  assert.equal(unconfirmedDateGroupLabel("error"), "날짜 확인 불가");
  assert.equal(unconfirmedDateGroupLabel("ready"), "날짜 확인 중");

  assert.equal(
    dateGroupLabel("2026-12-27T14:50:00Z", null, now, "날짜 확인 중"),
    "날짜 확인 중",
  );
  assert.equal(
    dateGroupLabel("2026-12-27T14:50:00Z", "Invalid/Zone", now, "날짜 확인 불가"),
    "날짜 확인 불가",
  );
  // Missing or malformed timestamps stay "날짜 없음" even when the timezone is unconfirmed.
  assert.equal(dateGroupLabel(null, null, now, "날짜 확인 중"), "날짜 없음");
  assert.equal(dateGroupLabel(undefined, null, now, "날짜 확인 중"), "날짜 없음");
  assert.equal(dateGroupLabel("not-a-date", null, now, "날짜 확인 중"), "날짜 없음");

  const items = [
    { id: "a", at: "2026-12-27T14:50:00Z" },
    { id: "b", at: null },
  ];
  assert.deepEqual(
    groupByDate(items, (item) => item.at, null, now, "날짜 확인 불가").map(
      ([label, group]) => [label, group.map((item) => item.id)],
    ),
    [
      ["날짜 확인 불가", ["a"]],
      ["날짜 없음", ["b"]],
    ],
  );
});

test("date helpers never rely on browser-local Date getters", () => {
  const proto = Date.prototype;
  const original = {
    getFullYear: proto.getFullYear,
    getMonth: proto.getMonth,
    getDate: proto.getDate,
    getTimezoneOffset: proto.getTimezoneOffset,
  };
  const boom = () => {
    throw new Error("browser-local Date accessor must not be used");
  };
  proto.getFullYear = boom;
  proto.getMonth = boom;
  proto.getDate = boom;
  proto.getTimezoneOffset = boom;
  try {
    const now = new Date("2026-12-27T15:30:00Z");
    assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", "Asia/Seoul", now), "어제");
    assert.equal(dateGroupLabel("2026-12-27T14:50:00Z", "America/New_York", now), "오늘");
    assert.deepEqual(
      groupByDate(
        [{ id: "a", at: "2026-12-27T14:50:00Z" }],
        (item) => item.at,
        "Asia/Seoul",
        now,
      ).map(([label, group]) => [label, group.map((item) => item.id)]),
      [["어제", ["a"]]],
    );
    assert.equal(serverTimezoneLabel("Asia/Seoul", now), "Asia/Seoul (UTC+9) 기준");
    assert.deepEqual(presetDateRange("7d", "Asia/Seoul", now), {
      from: "2026-12-22",
      to: "2026-12-28",
    });
    const ttl = conversationTtl(
      { created_at: "2026-12-01T02:00:00Z" },
      30,
      "Asia/Seoul",
      Date.parse("2026-12-20T00:00:00Z"),
    );
    assert.ok(ttl);
    assert.equal(ttl.expiry, "2026-12-31");
    assert.equal(ttl.remainingDays, 12);
  } finally {
    proto.getFullYear = original.getFullYear;
    proto.getMonth = original.getMonth;
    proto.getDate = original.getDate;
    proto.getTimezoneOffset = original.getTimezoneOffset;
  }
});

test("groupByDate groups items in the given timezone and preserves insertion order", () => {
  const now = new Date("2026-12-28T02:00:00Z");
  const items = [
    { id: "a", at: "2026-12-27T16:00:00Z" },
    { id: "b", at: "2026-12-27T14:00:00Z" },
    { id: "c", at: "2026-12-26T16:00:00Z" },
  ];
  const seoul = groupByDate(items, (item) => item.at, "Asia/Seoul", now).map(
    ([label, group]) => [label, group.map((item) => item.id)],
  );
  assert.deepEqual(seoul, [
    ["오늘", ["a"]],
    ["어제", ["b", "c"]],
  ]);
  const newYork = groupByDate(items, (item) => item.at, "America/New_York", now).map(
    ([label, group]) => [label, group.map((item) => item.id)],
  );
  assert.deepEqual(newYork, [
    ["오늘", ["a", "b"]],
    ["어제", ["c"]],
  ]);
  const missing = groupByDate(items, (item) => item.at, null, now).map(
    ([label, group]) => [label, group.map((item) => item.id)],
  );
  assert.deepEqual(missing, [["날짜 없음", ["a", "b", "c"]]]);
});

test("serverTimezoneLabel shows normalized timezone and UTC offset", () => {
  const winter = new Date("2026-01-15T12:00:00Z");
  const summer = new Date("2026-07-15T12:00:00Z");
  assert.equal(serverTimezoneLabel("Asia/Seoul", winter), "Asia/Seoul (UTC+9) 기준");
  assert.equal(serverTimezoneLabel("Asia/Kolkata", winter), "Asia/Kolkata (UTC+5:30) 기준");
  assert.equal(
    serverTimezoneLabel("America/New_York", winter),
    "America/New_York (UTC-5) 기준",
  );
  assert.equal(
    serverTimezoneLabel("America/New_York", summer),
    "America/New_York (UTC-4) 기준",
  );
  assert.equal(serverTimezoneLabel(" UTC ", winter), "UTC (UTC+0) 기준");
  assert.equal(serverTimezoneLabel("Asia/Seoul", new Date("invalid")), "Asia/Seoul 기준");
  assert.equal(serverTimezoneLabel(null, winter), "서버 시간대 확인 불가");
  assert.equal(serverTimezoneLabel(undefined, winter), "서버 시간대 확인 불가");
  assert.equal(serverTimezoneLabel("Invalid/Zone", winter), "서버 시간대 확인 불가");
  for (const label of [
    serverTimezoneLabel("Asia/Seoul", winter),
    serverTimezoneLabel(null, winter),
  ]) {
    assert.equal(label.includes("사용자 현지 날짜"), false);
  }
});

test("presetDateRange computes 7d and 30d ranges from the server calendar day", () => {
  const now = new Date("2026-12-27T15:30:00Z");
  assert.deepEqual(presetDateRange("7d", "Asia/Seoul", now), {
    from: "2026-12-22",
    to: "2026-12-28",
  });
  assert.deepEqual(presetDateRange("7d", "America/New_York", now), {
    from: "2026-12-21",
    to: "2026-12-27",
  });
  assert.deepEqual(presetDateRange("30d", "Asia/Seoul", new Date("2026-03-01T23:30:00Z")), {
    from: "2026-02-01",
    to: "2026-03-02",
  });
  assert.deepEqual(presetDateRange("30d", "UTC", new Date("2026-03-01T23:30:00Z")), {
    from: "2026-01-31",
    to: "2026-03-01",
  });
  // DST transition day in America/New_York (2026-03-08): still calendar arithmetic.
  const dstBoundary = new Date("2026-03-08T04:30:00Z");
  assert.deepEqual(presetDateRange("7d", "America/New_York", dstBoundary), {
    from: "2026-03-01",
    to: "2026-03-07",
  });
  assert.deepEqual(presetDateRange("7d", "UTC", dstBoundary), {
    from: "2026-03-02",
    to: "2026-03-08",
  });
  assert.deepEqual(presetDateRange("all", "Asia/Seoul", now), { from: "", to: "" });
  assert.deepEqual(presetDateRange("custom", "Asia/Seoul", now), { from: "", to: "" });
  assert.deepEqual(presetDateRange("7d", null, now), { from: "", to: "" });
  assert.deepEqual(presetDateRange("30d", "Invalid/Zone", now), { from: "", to: "" });
});

test("conversationTtl formats expiry in the server timezone while remaining days stay instant-based", () => {
  const nowMs = Date.parse("2026-12-20T00:00:00Z");
  const conv = { created_at: "2026-12-01T02:00:00Z" };
  const seoul = conversationTtl(conv, 30, "Asia/Seoul", nowMs);
  const newYork = conversationTtl(conv, 30, "America/New_York", nowMs);
  const missing = conversationTtl(conv, 30, null, nowMs);
  assert.ok(seoul && newYork && missing);
  // Expiry instant is 2026-12-31T02:00:00Z -> Dec 31 in Seoul, Dec 30 in New York.
  assert.equal(seoul.expiry, "2026-12-31");
  assert.equal(newYork.expiry, "2026-12-30");
  assert.equal(missing.expiry, null);
  assert.equal(seoul.remainingDays, 12);
  assert.equal(newYork.remainingDays, 12);
  assert.equal(missing.remainingDays, 12);
  assert.equal(seoul.progress, 12 / 30);
  assert.equal(newYork.progress, 12 / 30);
  assert.equal(missing.progress, 12 / 30);
});

test("conversationTtl rounds remaining days up, clamps progress, and prefers last_activity", () => {
  const conv = { last_activity: "2026-12-01T00:00:00Z" };
  const expiry = Date.parse("2026-12-11T00:00:00Z"); // 10-day retention
  const justBefore = conversationTtl(conv, 10, "UTC", expiry - 1);
  const exactly = conversationTtl(conv, 10, "UTC", expiry);
  const oneDayLeft = conversationTtl(conv, 10, "UTC", expiry - 86400000);
  const expired = conversationTtl(conv, 10, "UTC", expiry + 86400000);
  assert.ok(justBefore && exactly && oneDayLeft && expired);
  assert.equal(justBefore.remainingDays, 1);
  assert.equal(exactly.remainingDays, 0);
  assert.equal(oneDayLeft.remainingDays, 1);
  assert.equal(oneDayLeft.progress, 0.1);
  assert.equal(expired.remainingDays, -1);
  assert.equal(expired.progress, 0);
  assert.equal(exactly.expiry, "2026-12-11");

  const preferred = conversationTtl(
    { last_activity: "2026-12-02T00:00:00Z", created_at: "2026-12-01T00:00:00Z" },
    10,
    "UTC",
    Date.parse("2026-12-02T00:00:00Z"),
  );
  assert.ok(preferred);
  assert.equal(preferred.expiry, "2026-12-12");

  assert.equal(conversationTtl({}, 10, "UTC", expiry), null);
  assert.equal(conversationTtl({ created_at: "not-a-date" }, 10, "UTC", expiry), null);
});

test("readConversationMessages sends from_date and to_date across pagination without from/to", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = { cookie: "__Host-pda-csrf=synthetic-csrf" } as Document;
  const requested: URL[] = [];
  let page = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    requested.push(urlOf(input));
    page += 1;
    return jsonResponse({
      items: [{ id: `m${page}` }],
      next_cursor: page === 1 ? 5 : null,
    });
  }) as typeof fetch;
  try {
    const signal = new AbortController().signal;
    const messages = await readConversationMessages("conv 1", signal, {
      q: " hello ",
      from_date: "2026-12-01",
      to_date: "2026-12-31",
    });
    assert.equal(messages.length, 2);
    assert.equal(requested.length, 2);
    for (const url of requested) {
      assert.equal(url.pathname, "/api/v1/conversations/conv%201/messages");
      assert.equal(url.searchParams.get("from_date"), "2026-12-01");
      assert.equal(url.searchParams.get("to_date"), "2026-12-31");
      assert.equal(url.searchParams.get("q"), "hello");
      assert.equal(url.searchParams.has("from"), false);
      assert.equal(url.searchParams.has("to"), false);
    }
    assert.equal(requested[0].searchParams.get("after"), "0");
    assert.equal(requested[1].searchParams.get("after"), "5");
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});

test("readConversationMessages preserves from and to UTC instant parameters", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = { cookie: "__Host-pda-csrf=synthetic-csrf" } as Document;
  const requested: URL[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    requested.push(urlOf(input));
    return jsonResponse({ items: [], next_cursor: null });
  }) as typeof fetch;
  try {
    const signal = new AbortController().signal;
    await readConversationMessages("conv-1", signal, {
      from: "2026-12-01T00:00:00.000Z",
      to: "2026-12-31T23:59:59.999Z",
    });
    assert.equal(requested.length, 1);
    const [url] = requested;
    assert.equal(url.searchParams.get("from"), "2026-12-01T00:00:00.000Z");
    assert.equal(url.searchParams.get("to"), "2026-12-31T23:59:59.999Z");
    assert.equal(url.searchParams.has("from_date"), false);
    assert.equal(url.searchParams.has("to_date"), false);
    assert.equal(url.searchParams.has("q"), false);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});

test("searchHistoryMessages sends date params with scope and preserves from/to", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = { cookie: "__Host-pda-csrf=synthetic-csrf" } as Document;
  const requested: URL[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    requested.push(urlOf(input));
    return jsonResponse({ items: [], next_cursor: null });
  }) as typeof fetch;
  try {
    const signal = new AbortController().signal;
    await searchHistoryMessages(
      {
        q: "hi",
        from_date: "2026-12-01",
        to_date: "2026-12-31",
        conversationId: "c1",
      },
      signal,
    );
    await searchHistoryMessages(
      { from_date: "2026-12-01", to_date: "2026-12-31" },
      signal,
    );
    await searchHistoryMessages(
      { from: "2026-12-01T00:00:00.000Z", to: "2026-12-02T00:00:00.000Z" },
      signal,
    );
    assert.equal(requested.length, 3);

    const [scoped, all, instants] = requested;
    for (const url of requested) {
      assert.equal(url.pathname, "/api/v1/messages");
      assert.equal(url.searchParams.get("limit"), "100");
    }

    assert.equal(scoped.searchParams.get("conversation_id"), "c1");
    assert.equal(scoped.searchParams.has("scope"), false);
    assert.equal(scoped.searchParams.get("q"), "hi");
    assert.equal(scoped.searchParams.get("from_date"), "2026-12-01");
    assert.equal(scoped.searchParams.get("to_date"), "2026-12-31");
    assert.equal(scoped.searchParams.has("from"), false);
    assert.equal(scoped.searchParams.has("to"), false);

    assert.equal(all.searchParams.get("scope"), "all");
    assert.equal(all.searchParams.has("conversation_id"), false);
    assert.equal(all.searchParams.get("from_date"), "2026-12-01");
    assert.equal(all.searchParams.get("to_date"), "2026-12-31");
    assert.equal(all.searchParams.has("from"), false);
    assert.equal(all.searchParams.has("to"), false);

    assert.equal(instants.searchParams.get("scope"), "all");
    assert.equal(instants.searchParams.get("from"), "2026-12-01T00:00:00.000Z");
    assert.equal(instants.searchParams.get("to"), "2026-12-02T00:00:00.000Z");
    assert.equal(instants.searchParams.has("from_date"), false);
    assert.equal(instants.searchParams.has("to_date"), false);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});
