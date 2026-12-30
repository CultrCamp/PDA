// Mobile conversation-sheet geometry. On mobile the Live2D stage fills the
// workspace down to the bottom navigation bar and the conversation pane
// overlays it as a bottom sheet whose height the user can adjust.

/** Visible stage height kept above the conversation sheet by default. */
export const CHAT_SHEET_DEFAULT_VISIBLE_STAGE_PX = 272;

/** Minimum sheet height as a multiple of the message input (composer) height. */
export const CHAT_SHEET_MIN_COMPOSER_MULTIPLIER = 2;

/** Height step applied by ArrowUp/ArrowDown on the sheet handle. */
export const CHAT_SHEET_KEYBOARD_STEP_PX = 24;

export interface ChatSheetBounds {
  readonly minHeight: number;
  readonly maxHeight: number;
}

function positiveOrZero(value: number): number {
  return Number.isFinite(value) && value > 0 ? value : 0;
}

/** Bounds for the sheet height: at least twice the composer height, at most the workspace. */
export function chatSheetBounds(workspaceHeight: number, composerHeight: number): ChatSheetBounds {
  const maxHeight = positiveOrZero(workspaceHeight);
  const minHeight = Math.min(
    maxHeight,
    positiveOrZero(composerHeight) * CHAT_SHEET_MIN_COMPOSER_MULTIPLIER,
  );
  return { minHeight, maxHeight };
}

export function clampChatSheetHeight(height: number, bounds: ChatSheetBounds): number {
  if (!Number.isFinite(height)) return bounds.minHeight;
  return Math.min(bounds.maxHeight, Math.max(bounds.minHeight, height));
}

/** Default height keeps the previous 272px visible stage area above the sheet. */
export function defaultChatSheetHeight(workspaceHeight: number, bounds: ChatSheetBounds): number {
  return clampChatSheetHeight(
    positiveOrZero(workspaceHeight) - CHAT_SHEET_DEFAULT_VISIBLE_STAGE_PX,
    bounds,
  );
}

/** Dragging the handle upward (negative pointer delta) grows the sheet. */
export function chatSheetHeightFromDrag(
  startHeight: number,
  pointerDeltaY: number,
  bounds: ChatSheetBounds,
): number {
  const delta = Number.isFinite(pointerDeltaY) ? pointerDeltaY : 0;
  return clampChatSheetHeight(startHeight - delta, bounds);
}

/** Keyboard resize: ArrowUp grows the sheet, ArrowDown shrinks it, Home/End jump to bounds. */
export function chatSheetHeightForKey(
  currentHeight: number,
  key: string,
  bounds: ChatSheetBounds,
): number | null {
  switch (key) {
    case "ArrowUp":
      return clampChatSheetHeight(currentHeight + CHAT_SHEET_KEYBOARD_STEP_PX, bounds);
    case "ArrowDown":
      return clampChatSheetHeight(currentHeight - CHAT_SHEET_KEYBOARD_STEP_PX, bounds);
    case "Home":
      return bounds.minHeight;
    case "End":
      return bounds.maxHeight;
    default:
      return null;
  }
}

/** Device-local preference stores the sheet height as a fraction of the workspace. */
export function chatSheetRatio(height: number, workspaceHeight: number): number | null {
  if (!Number.isFinite(height) || !Number.isFinite(workspaceHeight) || workspaceHeight <= 0) {
    return null;
  }
  const ratio = height / workspaceHeight;
  if (!Number.isFinite(ratio) || ratio <= 0) return null;
  return Math.min(1, Math.max(0, ratio));
}
