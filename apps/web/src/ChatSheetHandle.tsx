import { useCallback, useEffect, useRef, useState } from "react";
import type {
  KeyboardEvent as ReactKeyboardEvent,
  PointerEvent as ReactPointerEvent,
  RefObject,
} from "react";
import { readChatSheetRatio, writeChatSheetRatio } from "./devicePrefs";
import {
  chatSheetBounds,
  chatSheetHeightForKey,
  chatSheetHeightFromDrag,
  chatSheetRatio,
  clampChatSheetHeight,
  defaultChatSheetHeight,
} from "./chatSheet";
import type { ChatSheetBounds } from "./chatSheet";
import { useI18n } from "./i18n/store.ts";

export interface ChatSheetHandleProps {
  readonly workspaceRef: RefObject<HTMLElement | null>;
  readonly paneRef: RefObject<HTMLElement | null>;
  readonly enabled: boolean;
}

interface SheetMetrics {
  readonly workspaceHeight: number;
  readonly bounds: ChatSheetBounds;
}

interface DragState {
  readonly pointerId: number;
  readonly startY: number;
  readonly startHeight: number;
  moved: boolean;
}

interface SeparatorState {
  readonly min: number;
  readonly max: number;
  readonly now: number;
}

/**
 * Drag handle for the mobile conversation sheet. The sheet overlays the
 * full-height Live2D stage; dragging the handle adjusts the sheet height
 * between twice the composer height and the full workspace height.
 */
export function ChatSheetHandle({ workspaceRef, paneRef, enabled }: ChatSheetHandleProps) {
  const { t } = useI18n();
  const [separator, setSeparator] = useState<SeparatorState | null>(null);
  const [dragging, setDragging] = useState(false);
  const handleRef = useRef<HTMLDivElement>(null);
  const heightRef = useRef<number | null>(null);
  const ratioRef = useRef<number | null>(null);
  const ratioLoadedRef = useRef(false);
  const metricsRef = useRef<SheetMetrics | null>(null);
  const dragRef = useRef<DragState | null>(null);

  const resolveElements = useCallback(() => {
    const handle = handleRef.current;
    const workspace =
      workspaceRef.current ?? handle?.closest<HTMLElement>(".chat-workspace") ?? null;
    const pane = paneRef.current ?? handle?.closest<HTMLElement>(".chat-pane") ?? null;
    return { workspace, pane };
  }, [paneRef, workspaceRef]);

  const measure = useCallback((): SheetMetrics | null => {
    const { workspace, pane } = resolveElements();
    if (!workspace || !pane) return null;
    const workspaceHeight = workspace.getBoundingClientRect().height;
    if (!Number.isFinite(workspaceHeight) || workspaceHeight <= 0) return null;
    const composer = pane.querySelector<HTMLElement>(".chat-composer");
    const composerHeight = composer ? composer.getBoundingClientRect().height : 0;
    return {
      workspaceHeight,
      bounds: chatSheetBounds(workspaceHeight, composerHeight),
    };
  }, [resolveElements]);

  const applyHeight = useCallback(
    (height: number, metrics: SheetMetrics): number => {
      const rounded = Math.round(clampChatSheetHeight(height, metrics.bounds));
      heightRef.current = rounded;
      resolveElements().workspace?.style.setProperty("--chat-sheet-height", `${rounded}px`);
      setSeparator({
        min: Math.round(metrics.bounds.minHeight),
        max: Math.round(metrics.bounds.maxHeight),
        now: rounded,
      });
      return rounded;
    },
    [resolveElements],
  );

  const commitRatio = useCallback((height: number, workspaceHeight: number) => {
    const ratio = chatSheetRatio(height, workspaceHeight);
    ratioRef.current = ratio;
    writeChatSheetRatio(ratio);
  }, []);

  // Passive effect: ancestor refs (workspace/pane) are attached after child
  // layout effects, so measuring here is the first point where they are valid.
  useEffect(() => {
    if (!enabled) {
      resolveElements().workspace?.style.removeProperty("--chat-sheet-height");
      return;
    }
    if (!ratioLoadedRef.current) {
      ratioRef.current = readChatSheetRatio();
      ratioLoadedRef.current = true;
    }

    const sync = () => {
      const metrics = measure();
      if (!metrics) return;
      metricsRef.current = metrics;
      const ratio = ratioRef.current;
      const target =
        ratio !== null
          ? ratio * metrics.workspaceHeight
          : defaultChatSheetHeight(metrics.workspaceHeight, metrics.bounds);
      applyHeight(target, metrics);
    };

    sync();

    const { workspace, pane } = resolveElements();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(sync);
      if (workspace) observer.observe(workspace);
      const composer = pane?.querySelector<HTMLElement>(".chat-composer");
      if (composer) observer.observe(composer);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, [enabled, measure, applyHeight, resolveElements]);

  function handlePointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (!enabled) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const metrics = measure();
    const startHeight = heightRef.current;
    if (!metrics || startHeight === null) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startHeight,
      moved: false,
    };
    setDragging(true);
  }

  function handlePointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const metrics = metricsRef.current ?? measure();
    if (!metrics) return;
    const deltaY = event.clientY - drag.startY;
    if (deltaY !== 0) drag.moved = true;
    const rounded = applyHeight(
      chatSheetHeightFromDrag(drag.startHeight, deltaY, metrics.bounds),
      metrics,
    );
    ratioRef.current = chatSheetRatio(rounded, metrics.workspaceHeight);
  }

  function handlePointerEnd(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    setDragging(false);
    const metrics = metricsRef.current;
    if (drag.moved && metrics && heightRef.current !== null) {
      commitRatio(heightRef.current, metrics.workspaceHeight);
    }
  }

  function handleKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (!enabled) return;
    const metrics = metricsRef.current ?? measure();
    const current = heightRef.current;
    if (!metrics || current === null) return;
    const next = chatSheetHeightForKey(current, event.key, metrics.bounds);
    if (next === null) return;
    event.preventDefault();
    const rounded = applyHeight(next, metrics);
    commitRatio(rounded, metrics.workspaceHeight);
  }

  if (!enabled) return null;

  return (
    <div
      ref={handleRef}
      className="chat-sheet-handle"
      role="separator"
      tabIndex={0}
      aria-label={t("chat.sheet.resizeHandle")}
      aria-orientation="horizontal"
      aria-valuemin={separator?.min}
      aria-valuemax={separator?.max}
      aria-valuenow={separator?.now}
      data-dragging={dragging ? "true" : undefined}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerEnd}
      onPointerCancel={handlePointerEnd}
      onKeyDown={handleKeyDown}
    />
  );
}
