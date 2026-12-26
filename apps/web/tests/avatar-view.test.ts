import assert from "node:assert/strict";
import test from "node:test";
import {
  AVATAR_PAN_LIMIT,
  AVATAR_VIEWPORT_STORAGE_KEY,
  AVATAR_ZOOM_MAX,
  AVATAR_ZOOM_MIN,
  AVATAR_ZOOM_STEP,
  PORTRAIT_STAGE_VIEWPORT,
  clampAvatarViewport,
  clearStoredAvatarViewport,
  panAvatarViewport,
  parseStoredAvatarViewport,
  readStoredAvatarViewport,
  resolveAvatarViewport,
  resolveEffectiveAvatarViewport,
  writeStoredAvatarViewport,
  zoomAvatarViewport,
} from "../src/avatarView.ts";

function createMemoryStorage() {
  const values = new Map<string, string>();
  return {
    getItem(key: string) {
      return values.has(key) ? (values.get(key) as string) : null;
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
    removeItem(key: string) {
      values.delete(key);
    },
  };
}

function withWindow<T>(windowValue: unknown, run: () => T): T {
  const globals = globalThis as { window?: unknown };
  const previous = globals.window;
  globals.window = windowValue;
  try {
    return run();
  } finally {
    globals.window = previous;
  }
}

test("resolveAvatarViewport zooms tall desktop/fold stages", () => {
  assert.deepEqual(resolveAvatarViewport(344, 538), PORTRAIT_STAGE_VIEWPORT);
  assert.deepEqual(resolveAvatarViewport(280, 700), { zoom: 1.4, panY: 0.04 });
});

test("resolveAvatarViewport leaves landscape and square stages on vendor defaults", () => {
  assert.equal(resolveAvatarViewport(390, 272), undefined);
  assert.equal(resolveAvatarViewport(344, 344), undefined);
  assert.equal(resolveAvatarViewport(0, 500), undefined);
});

test("avatar viewport constants expose storage key and bounds", () => {
  assert.equal(AVATAR_VIEWPORT_STORAGE_KEY, "pda:avatar-viewport");
  assert.equal(AVATAR_ZOOM_MIN, 0.8);
  assert.equal(AVATAR_ZOOM_MAX, 2.4);
  assert.equal(AVATAR_PAN_LIMIT, 0.5);
  assert.equal(AVATAR_ZOOM_STEP, 1.15);
});

test("clampAvatarViewport bounds zoom and pan and fills defaults", () => {
  assert.deepEqual(clampAvatarViewport({ zoom: 10, panX: -3, panY: 4 }), {
    zoom: AVATAR_ZOOM_MAX,
    panX: -AVATAR_PAN_LIMIT,
    panY: AVATAR_PAN_LIMIT,
  });
  assert.deepEqual(clampAvatarViewport({ zoom: 0.1, panX: 0.2, panY: -0.2 }), {
    zoom: AVATAR_ZOOM_MIN,
    panX: 0.2,
    panY: -0.2,
  });
  assert.deepEqual(clampAvatarViewport(undefined), { zoom: 1, panX: 0, panY: 0 });
  assert.deepEqual(clampAvatarViewport({ zoom: Number.NaN, panX: Infinity, panY: -Infinity }), {
    zoom: 1,
    panX: 0,
    panY: 0,
  });
  assert.deepEqual(clampAvatarViewport(PORTRAIT_STAGE_VIEWPORT), {
    zoom: 1.4,
    panX: 0,
    panY: 0.04,
  });
});

test("parseStoredAvatarViewport accepts valid JSON and rejects corrupt values", () => {
  assert.deepEqual(parseStoredAvatarViewport('{"zoom":1.2,"panX":0.1,"panY":-0.2}'), {
    zoom: 1.2,
    panX: 0.1,
    panY: -0.2,
  });
  assert.deepEqual(parseStoredAvatarViewport('{"zoom":9,"panX":0,"panY":0}'), {
    zoom: AVATAR_ZOOM_MAX,
    panX: 0,
    panY: 0,
  });
  assert.equal(parseStoredAvatarViewport(null), null);
  assert.equal(parseStoredAvatarViewport(undefined), null);
  assert.equal(parseStoredAvatarViewport(""), null);
  assert.equal(parseStoredAvatarViewport("{broken"), null);
  assert.equal(parseStoredAvatarViewport("null"), null);
  assert.equal(parseStoredAvatarViewport("[]"), null);
  assert.equal(parseStoredAvatarViewport('{"zoom":1,"panX":0}'), null);
  assert.equal(parseStoredAvatarViewport('{"zoom":"1","panX":0,"panY":0}'), null);
  assert.equal(parseStoredAvatarViewport('{"zoom":1,"panX":0,"panY":null}'), null);
});

test("stored avatar viewport round-trips through localStorage and clamps on write", () => {
  const storage = createMemoryStorage();
  withWindow({ localStorage: storage }, () => {
    clearStoredAvatarViewport();
    assert.equal(readStoredAvatarViewport(), null);

    const written = writeStoredAvatarViewport({ zoom: 9, panX: 0.1, panY: -0.2 });
    assert.deepEqual(written, { zoom: AVATAR_ZOOM_MAX, panX: 0.1, panY: -0.2 });
    assert.equal(storage.getItem(AVATAR_VIEWPORT_STORAGE_KEY), JSON.stringify(written));
    assert.deepEqual(readStoredAvatarViewport(), written);

    clearStoredAvatarViewport();
    assert.equal(storage.getItem(AVATAR_VIEWPORT_STORAGE_KEY), null);
    assert.equal(readStoredAvatarViewport(), null);
  });
});

test("corrupt stored viewport data is ignored", () => {
  const storage = createMemoryStorage();
  storage.setItem(AVATAR_VIEWPORT_STORAGE_KEY, "{broken");
  withWindow({ localStorage: storage }, () => {
    assert.equal(readStoredAvatarViewport(), null);
  });
});

test("storage failures fall back to memory without server access", () => {
  const throwingStorage = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("storage blocked");
    },
    removeItem() {
      throw new Error("storage blocked");
    },
  };
  withWindow({ localStorage: throwingStorage }, () => {
    clearStoredAvatarViewport();
    assert.equal(readStoredAvatarViewport(), null);
    const written = writeStoredAvatarViewport({ zoom: 1.5, panX: 0.2, panY: -0.1 });
    assert.deepEqual(written, { zoom: 1.5, panX: 0.2, panY: -0.1 });
    assert.deepEqual(readStoredAvatarViewport(), written);
    clearStoredAvatarViewport();
    assert.equal(readStoredAvatarViewport(), null);
  });
  // Without a window (SSR/test runtime), memory fallback still works.
  const globals = globalThis as { window?: unknown };
  const previous = globals.window;
  delete globals.window;
  try {
    clearStoredAvatarViewport();
    writeStoredAvatarViewport({ zoom: 1.1, panX: 0, panY: 0.05 });
    assert.deepEqual(readStoredAvatarViewport(), { zoom: 1.1, panX: 0, panY: 0.05 });
    clearStoredAvatarViewport();
    assert.equal(readStoredAvatarViewport(), null);
  } finally {
    globals.window = previous;
  }
});

test("resolveEffectiveAvatarViewport prefers stored viewport and reports its source", () => {
  const stored = resolveEffectiveAvatarViewport(344, 538, { zoom: 2, panX: 0.1, panY: -0.1 });
  assert.equal(stored.source, "stored");
  assert.deepEqual(stored.viewport, { zoom: 2, panX: 0.1, panY: -0.1 });

  const clampedStored = resolveEffectiveAvatarViewport(390, 272, { zoom: 99, panX: 5, panY: -5 });
  assert.equal(clampedStored.source, "stored");
  assert.deepEqual(clampedStored.viewport, {
    zoom: AVATAR_ZOOM_MAX,
    panX: AVATAR_PAN_LIMIT,
    panY: -AVATAR_PAN_LIMIT,
  });

  const defaulted = resolveEffectiveAvatarViewport(344, 538, null);
  assert.equal(defaulted.source, "default");
  assert.deepEqual(defaulted.viewport, PORTRAIT_STAGE_VIEWPORT);

  const none = resolveEffectiveAvatarViewport(390, 272, null);
  assert.equal(none.source, "none");
  assert.equal(none.viewport, undefined);

  const invalid = resolveEffectiveAvatarViewport(0, 0, undefined);
  assert.equal(invalid.source, "none");
  assert.equal(invalid.viewport, undefined);
});

test("panAvatarViewport adds deltas and clamps to the pan limit", () => {
  assert.deepEqual(panAvatarViewport({ zoom: 1.4, panX: 0, panY: 0.04 }, 0.1, -0.2), {
    zoom: 1.4,
    panX: 0.1,
    panY: -0.16,
  });
  assert.deepEqual(panAvatarViewport({ zoom: 1, panX: 0.4, panY: -0.4 }, 1, -1), {
    zoom: 1,
    panX: AVATAR_PAN_LIMIT,
    panY: -AVATAR_PAN_LIMIT,
  });
  assert.deepEqual(panAvatarViewport(undefined, 0.2, 0.3), {
    zoom: 1,
    panX: 0.2,
    panY: 0.3,
  });
  assert.deepEqual(panAvatarViewport({ zoom: 1, panX: 0, panY: 0 }, Number.NaN, Infinity), {
    zoom: 1,
    panX: 0,
    panY: 0,
  });
});

test("zoomAvatarViewport multiplies zoom, clamps bounds and keeps the centered point", () => {
  const zoomedIn = zoomAvatarViewport({ zoom: 1, panX: 0.2, panY: -0.1 }, AVATAR_ZOOM_STEP);
  assert.equal(zoomedIn.zoom, AVATAR_ZOOM_STEP);
  assert.ok(Math.abs(zoomedIn.panX - 0.2 * AVATAR_ZOOM_STEP) < 1e-9);
  assert.ok(Math.abs(zoomedIn.panY - -0.1 * AVATAR_ZOOM_STEP) < 1e-9);

  const capped = zoomAvatarViewport({ zoom: AVATAR_ZOOM_MAX, panX: 0, panY: 0 }, AVATAR_ZOOM_STEP);
  assert.equal(capped.zoom, AVATAR_ZOOM_MAX);

  const floored = zoomAvatarViewport({ zoom: AVATAR_ZOOM_MIN, panX: 0, panY: 0 }, 0.5);
  assert.equal(floored.zoom, AVATAR_ZOOM_MIN);

  const fromUndefined = zoomAvatarViewport(undefined, 0.5);
  assert.deepEqual(fromUndefined, { zoom: 0.8, panX: 0, panY: 0 });

  const invalidFactor = zoomAvatarViewport({ zoom: 1.2, panX: 0.1, panY: 0 }, Number.NaN);
  assert.deepEqual(invalidFactor, { zoom: 1.2, panX: 0.1, panY: 0 });
});
