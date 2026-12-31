// Central reaction to a server 401: discard the current client history/state
// and replace the browser entry with the login page.

export const LOGIN_PATH = "/login";

export interface SessionLocation {
  readonly pathname: string;
  replace(url: string): void;
}

let expiryHandled = false;

export function isSessionExpiredStatus(status: number): boolean {
  return status === 401;
}

/**
 * Replaces the current history entry with the login route. Returns false when
 * the browser is already on the login route so repeated 401s cannot reload it
 * forever.
 */
export function replaceHistoryWithLogin(location: SessionLocation): boolean {
  if (location.pathname === LOGIN_PATH) return false;
  location.replace(LOGIN_PATH);
  return true;
}

/**
 * Called by every API wrapper when the server answers 401. A full document
 * navigation drops all in-memory history/state (messages, partials, cached
 * lists) and replaces the current history entry so Back cannot reopen the
 * expired app view from this entry.
 */
export function expireSession(): void {
  if (typeof window === "undefined" || expiryHandled) return;
  const location = window.location as Partial<SessionLocation> | undefined;
  if (!location || typeof location.pathname !== "string" || typeof location.replace !== "function") {
    return;
  }
  expiryHandled = true;
  try {
    // Clear any transient per-tab data before leaving the document.
    window.sessionStorage.clear();
  } catch {
    // Storage can be unavailable; the reload still resets in-memory state.
  }
  if (!replaceHistoryWithLogin(location as SessionLocation)) {
    expiryHandled = false;
  }
}
