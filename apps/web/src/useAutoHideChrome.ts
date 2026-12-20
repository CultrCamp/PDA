import { useCallback, useEffect, useRef, useState } from "react";

type ChromeEdge = "top" | "bottom";

const POINTER_HIDE_MS = 400;
const FOCUS_HIDE_MS = 150;
const TOUCH_IDLE_MS = 5000;
const BAR_BUFFER_PX = 12;
const TOUCH_EDGE_PX = 24;

/** 화면 가장자리 접근, 키보드 포커스, 터치 탭으로 상·하단 크롬 바를 노출한다. */
export function useAutoHideChrome(edge: ChromeEdge) {
  const [shown, setShown] = useState(false);
  const shownRef = useRef(false);
  const focusLockRef = useRef(false);
  const lastPointerRef = useRef<{ x: number; y: number; type: string } | null>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const contentNodeRef = useRef<HTMLElement | null>(null);
  const contentRef = useCallback((node: HTMLElement | null) => {
    contentNodeRef.current = node;
  }, []);

  useEffect(() => {
    let hideTimer: number | undefined;
    let touchIdleTimer: number | undefined;

    const clearHideTimer = () => {
      if (hideTimer !== undefined) window.clearTimeout(hideTimer);
      hideTimer = undefined;
    };
    const clearTouchIdleTimer = () => {
      if (touchIdleTimer !== undefined) window.clearTimeout(touchIdleTimer);
      touchIdleTimer = undefined;
    };
    const show = () => {
      clearHideTimer();
      clearTouchIdleTimer();
      shownRef.current = true;
      setShown(true);
    };
    const hide = () => {
      if (focusLockRef.current) return;
      clearHideTimer();
      clearTouchIdleTimer();
      shownRef.current = false;
      setShown(false);
    };
    const scheduleHide = (delay: number) => {
      clearHideTimer();
      hideTimer = window.setTimeout(() => {
        hideTimer = undefined;
        hide();
      }, delay);
    };
    const scheduleTouchIdleHide = () => {
      clearTouchIdleTimer();
      touchIdleTimer = window.setTimeout(() => {
        touchIdleTimer = undefined;
        hide();
      }, TOUCH_IDLE_MS);
    };

    const pointInBar = (x: number, y: number) => {
      const rect = contentNodeRef.current?.getBoundingClientRect();
      if (!rect) return false;
      return (
        x >= rect.left - BAR_BUFFER_PX &&
        x <= rect.right + BAR_BUFFER_PX &&
        y >= rect.top - BAR_BUFFER_PX &&
        y <= rect.bottom + BAR_BUFFER_PX
      );
    };
    const inPointerEdge = (y: number) =>
      edge === "top" ? y <= 24 : y >= window.innerHeight - 12;
    const inTouchEdge = (y: number) =>
      edge === "top" ? y <= TOUCH_EDGE_PX : y >= window.innerHeight - TOUCH_EDGE_PX;
    const composerHasFocus = () =>
      edge === "bottom" &&
      document.activeElement instanceof Element &&
      document.activeElement.closest(".composer") !== null;

    const onPointerMove = (event: PointerEvent) => {
      if (event.pointerType === "touch") return;
      lastPointerRef.current = { x: event.clientX, y: event.clientY, type: event.pointerType };
      if (inPointerEdge(event.clientY)) {
        if (shownRef.current && pointInBar(event.clientX, event.clientY)) {
          clearHideTimer();
          clearTouchIdleTimer();
        } else if (!composerHasFocus()) {
          show();
        }
        return;
      }
      if (pointInBar(event.clientX, event.clientY)) {
        clearHideTimer();
        clearTouchIdleTimer();
        return;
      }
      if (shownRef.current && !focusLockRef.current && hideTimer === undefined) {
        scheduleHide(POINTER_HIDE_MS);
      }
    };

    const onPointerDown = (event: PointerEvent) => {
      if (event.pointerType !== "touch") return;
      const inBar = pointInBar(event.clientX, event.clientY);
      if (inTouchEdge(event.clientY)) {
        if (shownRef.current) {
          hide();
        } else {
          show();
          scheduleTouchIdleHide();
        }
        return;
      }
      if (inBar) {
        clearHideTimer();
        if (shownRef.current) scheduleTouchIdleHide();
        return;
      }
      hide();
    };

    const onFocusIn = (event: FocusEvent) => {
      if (!(event.target instanceof Element) || !event.target.matches(":focus-visible")) return;
      focusLockRef.current = true;
      show();
    };

    const onFocusOut = (event: FocusEvent) => {
      if (!focusLockRef.current) return;
      const next = event.relatedTarget;
      if (next instanceof Node && contentNodeRef.current?.contains(next)) return;
      focusLockRef.current = false;
      const pointer = lastPointerRef.current;
      if (!pointer || pointer.type === "touch" || !pointInBar(pointer.x, pointer.y)) {
        scheduleHide(FOCUS_HIDE_MS);
      }
    };

    const hideFromInterruption = () => {
      if (!focusLockRef.current) hide();
    };

    const content = contentNodeRef.current;
    window.addEventListener("pointermove", onPointerMove, { passive: true });
    window.addEventListener("pointerdown", onPointerDown, { passive: true });
    window.addEventListener("pointercancel", hideFromInterruption);
    window.addEventListener("blur", hideFromInterruption);
    content?.addEventListener("focusin", onFocusIn);
    content?.addEventListener("focusout", onFocusOut);

    const measure = () => {
      const wrapper = wrapperRef.current;
      if (!content || !wrapper) return;
      wrapper.style.setProperty("--chrome-h", `${Math.ceil(content.getBoundingClientRect().height)}px`);
    };
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    if (content && observer) observer.observe(content);
    window.addEventListener("resize", measure);

    return () => {
      clearHideTimer();
      clearTouchIdleTimer();
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointercancel", hideFromInterruption);
      window.removeEventListener("blur", hideFromInterruption);
      content?.removeEventListener("focusin", onFocusIn);
      content?.removeEventListener("focusout", onFocusOut);
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [edge]);

  return { shown, wrapperRef, contentRef };
}
