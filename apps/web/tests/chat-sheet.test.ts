import assert from "node:assert/strict";
import test from "node:test";
import {
  CHAT_SHEET_DEFAULT_VISIBLE_STAGE_PX,
  CHAT_SHEET_KEYBOARD_STEP_PX,
  CHAT_SHEET_MIN_COMPOSER_MULTIPLIER,
  chatSheetBounds,
  chatSheetHeightForKey,
  chatSheetHeightFromDrag,
  chatSheetRatio,
  clampChatSheetHeight,
  defaultChatSheetHeight,
} from "../src/chatSheet.ts";

test("sheet bounds require at least twice the composer height and at most the workspace", () => {
  assert.equal(CHAT_SHEET_MIN_COMPOSER_MULTIPLIER, 2);
  assert.equal(CHAT_SHEET_DEFAULT_VISIBLE_STAGE_PX, 272);
  assert.deepEqual(chatSheetBounds(720, 84), { minHeight: 168, maxHeight: 720 });
});

test("sheet bounds never let the minimum exceed the workspace height", () => {
  assert.deepEqual(chatSheetBounds(100, 90), { minHeight: 100, maxHeight: 100 });
  assert.deepEqual(chatSheetBounds(0, 84), { minHeight: 0, maxHeight: 0 });
  assert.deepEqual(chatSheetBounds(Number.NaN, Number.NaN), { minHeight: 0, maxHeight: 0 });
  assert.deepEqual(chatSheetBounds(600, -10), { minHeight: 0, maxHeight: 600 });
});

test("default sheet height keeps a 272px visible stage and respects bounds", () => {
  const bounds = chatSheetBounds(722, 84);
  assert.equal(defaultChatSheetHeight(722, bounds), 450);
  // Short workspaces clamp to the minimum instead of going negative.
  const shortBounds = chatSheetBounds(240, 84);
  assert.equal(defaultChatSheetHeight(240, shortBounds), 168);
  // A tall composer raises the minimum above the default target.
  const tallComposer = chatSheetBounds(500, 200);
  assert.equal(defaultChatSheetHeight(500, tallComposer), 400);
});

test("dragging the handle upward grows the sheet and clamps to bounds", () => {
  const bounds = chatSheetBounds(720, 84);
  assert.equal(chatSheetHeightFromDrag(450, -120, bounds), 570);
  assert.equal(chatSheetHeightFromDrag(450, 120, bounds), 330);
  assert.equal(chatSheetHeightFromDrag(450, -10000, bounds), 720);
  assert.equal(chatSheetHeightFromDrag(450, 10000, bounds), 168);
  assert.equal(chatSheetHeightFromDrag(450, Number.NaN, bounds), 450);
});

test("keyboard resize steps the sheet and jumps to bounds", () => {
  const bounds = chatSheetBounds(720, 84);
  assert.equal(chatSheetHeightForKey(450, "ArrowUp", bounds), 450 + CHAT_SHEET_KEYBOARD_STEP_PX);
  assert.equal(chatSheetHeightForKey(450, "ArrowDown", bounds), 450 - CHAT_SHEET_KEYBOARD_STEP_PX);
  assert.equal(chatSheetHeightForKey(450, "Home", bounds), 168);
  assert.equal(chatSheetHeightForKey(450, "End", bounds), 720);
  assert.equal(chatSheetHeightForKey(168, "ArrowDown", bounds), 168);
  assert.equal(chatSheetHeightForKey(720, "ArrowUp", bounds), 720);
  assert.equal(chatSheetHeightForKey(450, "Enter", bounds), null);
});

test("clamp handles non-finite heights and ratios stay within 0–1", () => {
  const bounds = chatSheetBounds(720, 84);
  assert.equal(clampChatSheetHeight(Number.NaN, bounds), 168);
  assert.equal(chatSheetRatio(450, 720), 0.625);
  assert.equal(chatSheetRatio(900, 720), 1);
  assert.equal(chatSheetRatio(450, 0), null);
  assert.equal(chatSheetRatio(Number.NaN, 720), null);
});
