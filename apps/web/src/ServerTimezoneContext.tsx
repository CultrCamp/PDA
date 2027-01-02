import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
} from "react";
import type { ReactNode } from "react";
import { readServerTimezone, ServerTimezoneRequestError } from "./serverTimezoneApi";
import type { ServerTimezoneView } from "./serverTimezoneApi";
import { isTimezoneUnconfirmed, resolveDisplayTimezone } from "./serverTimezoneFormat.ts";
import { Button } from "./ui/primitives";
import { t } from "./i18n/store.ts";

export type ServerTimezoneStatus =
  | "idle"
  | "loading"
  | "ready"
  | "error"
  | "unavailable";

export type ServerTimezoneState = {
  status: ServerTimezoneStatus;
  timezone: string | null;
  version: number | null;
  error: string | null;
};

export type ServerTimezoneAction =
  | { type: "loading" }
  | { type: "loaded"; view: ServerTimezoneView }
  | { type: "saved"; view: ServerTimezoneView }
  | { type: "failed"; message: string }
  | { type: "unavailable" };

export type ServerTimezoneContextValue = {
  state: ServerTimezoneState;
  refresh: () => Promise<ServerTimezoneView | null>;
  applySaved: (view: ServerTimezoneView) => void;
};

type ServerTimezoneMode = "authenticated" | "unavailable";

export function initialServerTimezoneState(
  mode: ServerTimezoneMode,
): ServerTimezoneState {
  if (mode === "unavailable") {
    return { status: "unavailable", timezone: null, version: null, error: null };
  }
  return { status: "idle", timezone: null, version: null, error: null };
}

export function serverTimezoneReducer(
  state: ServerTimezoneState,
  action: ServerTimezoneAction,
): ServerTimezoneState {
  switch (action.type) {
    case "loading":
      return { ...state, status: "loading", error: null };
    case "loaded":
    case "saved":
      return {
        status: "ready",
        timezone: action.view.timezone,
        version: action.view.version,
        error: null,
      };
    case "failed":
      return { ...state, status: "error", error: action.message };
    case "unavailable":
      return { status: "unavailable", timezone: null, version: null, error: null };
    default:
      return state;
  }
}

const ServerTimezoneContext = createContext<ServerTimezoneContextValue | null>(null);

type ProviderProps = {
  mode: ServerTimezoneMode;
  children: ReactNode;
  initialState?: ServerTimezoneState;
};

export function ServerTimezoneProvider({
  mode,
  children,
  initialState,
}: ProviderProps) {
  const [state, dispatch] = useReducer(
    serverTimezoneReducer,
    initialState ?? initialServerTimezoneState(mode),
  );
  const seqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const abortInFlight = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
  }, []);

  const refresh = useCallback(async (): Promise<ServerTimezoneView | null> => {
    if (mode !== "authenticated") {
      seqRef.current += 1;
      abortInFlight();
      dispatch({ type: "unavailable" });
      return null;
    }

    const seq = ++seqRef.current;
    abortInFlight();
    const controller = new AbortController();
    controllerRef.current = controller;
    dispatch({ type: "loading" });

    try {
      const view = await readServerTimezone(controller.signal);
      if (seq !== seqRef.current || controller.signal.aborted) return null;
      dispatch({ type: "loaded", view });
      return view;
    } catch (failure) {
      if (seq !== seqRef.current || controller.signal.aborted) return null;
      if (failure instanceof ServerTimezoneRequestError) {
        if (failure.status === 0) {
          dispatch({ type: "failed", message: t("server.timezone.networkError") });
        } else if (failure.status === 401 || failure.status === 403) {
          dispatch({ type: "failed", message: t("server.timezone.authError") });
        } else {
          dispatch({
            type: "failed",
            message: t("server.timezone.loadFallback"),
          });
        }
      } else {
        dispatch({
          type: "failed",
          message: t("server.timezone.loadFallback"),
        });
      }
      return null;
    }
  }, [mode, abortInFlight]);

  const applySaved = useCallback(
    (view: ServerTimezoneView) => {
      if (mode !== "authenticated") return;
      seqRef.current += 1;
      abortInFlight();
      dispatch({ type: "saved", view });
    },
    [mode, abortInFlight],
  );

  useEffect(() => {
    if (mode === "authenticated") {
      void refresh();
    } else {
      seqRef.current += 1;
      abortInFlight();
      dispatch({ type: "unavailable" });
    }
    return () => {
      seqRef.current += 1;
      abortInFlight();
    };
  }, [mode, refresh, abortInFlight]);

  const value = useMemo(
    () => ({ state, refresh, applySaved }),
    [state, refresh, applySaved],
  );

  return (
    <ServerTimezoneContext.Provider value={value}>
      {children}
    </ServerTimezoneContext.Provider>
  );
}

export function useServerTimezone(): ServerTimezoneContextValue {
  const value = useContext(ServerTimezoneContext);
  if (!value) {
    throw new Error("useServerTimezone must be used within ServerTimezoneProvider");
  }
  return value;
}

export function useDisplayTimezone(): string | null {
  const { state } = useServerTimezone();
  return resolveDisplayTimezone(state);
}

/**
 * Explicit loading/error state for an unconfirmed server timezone.
 * Authenticated screens never fall back to the browser timezone.
 */
export function TimezoneUnconfirmedNotice({
  state,
  onRetry,
}: {
  state: ServerTimezoneState;
  onRetry: () => void;
}) {
  if (!isTimezoneUnconfirmed(state)) return null;
  const failed = state.status === "error" || state.status === "ready";
  if (failed) {
    return (
      <div className="state-banner state-banner-stale" role="alert">
        <span>{state.error ?? t("server.timezone.loadFallback")}</span>
        <Button size="sm" onClick={onRetry}>
          {t("server.timezone.retry")}
        </Button>
      </div>
    );
  }
  return (
    <p className="state-banner state-banner-stale" role="status">
      {t("server.timezone.checking")}
    </p>
  );
}
