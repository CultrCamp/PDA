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
import { readServerLocale, ServerLocaleRequestError } from "./serverLocaleApi";
import type { ServerLocaleUpdateView, ServerLocaleView } from "./serverLocaleApi";
import { setLocale, t } from "./i18n/store.ts";
import type { SupportedLocale } from "./i18n/types.ts";

export type ServerLocaleStatus =
  | "idle"
  | "loading"
  | "ready"
  | "error"
  | "unavailable";

export type ServerLocaleState = {
  status: ServerLocaleStatus;
  locale: SupportedLocale | null;
  version: number | null;
  error: string | null;
};

export type ServerLocaleAction =
  | { type: "loading" }
  | { type: "loaded"; view: ServerLocaleView }
  | { type: "saved"; view: ServerLocaleUpdateView }
  | { type: "failed"; message: string }
  | { type: "unavailable" };

export type ServerLocaleContextValue = {
  state: ServerLocaleState;
  refresh: () => Promise<ServerLocaleView | null>;
  applySaved: (view: ServerLocaleUpdateView) => void;
};

type ServerLocaleMode = "authenticated" | "unavailable";

export function initialServerLocaleState(
  mode: ServerLocaleMode = "authenticated",
): ServerLocaleState {
  if (mode === "unavailable") {
    return { status: "unavailable", locale: null, version: null, error: null };
  }
  return { status: "idle", locale: null, version: null, error: null };
}

export function serverLocaleReducer(
  state: ServerLocaleState,
  action: ServerLocaleAction,
): ServerLocaleState {
  switch (action.type) {
    case "loading":
      return { ...state, status: "loading", error: null };
    case "loaded":
      if (action.view.locale === null || action.view.version === null) {
        return { status: "unavailable", locale: null, version: null, error: null };
      }
      return {
        status: "ready",
        locale: action.view.locale,
        version: action.view.version,
        error: null,
      };
    case "saved":
      return {
        status: "ready",
        locale: action.view.locale,
        version: action.view.version,
        error: null,
      };
    case "failed":
      return { ...state, status: "error", error: action.message };
    case "unavailable":
      return { status: "unavailable", locale: null, version: null, error: null };
    default:
      return state;
  }
}

const ServerLocaleContext = createContext<ServerLocaleContextValue | null>(null);

function useServerLocaleController(
  mode: ServerLocaleMode,
  initialState: ServerLocaleState | undefined,
  enabled: boolean,
): ServerLocaleContextValue {
  const [state, dispatch] = useReducer(
    serverLocaleReducer,
    initialState ?? initialServerLocaleState(mode),
  );
  const seqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const abortInFlight = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
  }, []);

  const refresh = useCallback(async (): Promise<ServerLocaleView | null> => {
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
      const view = await readServerLocale(controller.signal);
      if (seq !== seqRef.current || controller.signal.aborted) return null;
      dispatch({ type: "loaded", view });
      if (view.locale !== null) {
        setLocale(view.locale, { persistCache: true });
      }
      return view;
    } catch (failure) {
      if (seq !== seqRef.current || controller.signal.aborted) return null;
      if (failure instanceof ServerLocaleRequestError) {
        if (failure.status === 0) {
          dispatch({ type: "failed", message: t("server.locale.networkError") });
        } else if (failure.status === 401 || failure.status === 403) {
          dispatch({ type: "failed", message: t("server.locale.authError") });
        } else if (failure.hasServerMessage) {
          dispatch({ type: "failed", message: failure.message });
        } else {
          dispatch({ type: "failed", message: t("server.locale.loadFallback") });
        }
      } else {
        dispatch({ type: "failed", message: t("server.locale.loadFallback") });
      }
      return null;
    }
  }, [mode, abortInFlight]);

  const applySaved = useCallback(
    (view: ServerLocaleUpdateView) => {
      if (mode !== "authenticated") return;
      seqRef.current += 1;
      abortInFlight();
      dispatch({ type: "saved", view });
      setLocale(view.locale, { persistCache: true });
    },
    [mode, abortInFlight],
  );

  useEffect(() => {
    if (!enabled) return;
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
  }, [enabled, mode, refresh, abortInFlight]);

  return useMemo(
    () => ({ state, refresh, applySaved }),
    [state, refresh, applySaved],
  );
}

type ProviderProps = {
  mode?: ServerLocaleMode;
  children: ReactNode;
  initialState?: ServerLocaleState;
};

export function ServerLocaleProvider({
  mode = "authenticated",
  children,
  initialState,
}: ProviderProps) {
  const value = useServerLocaleController(mode, initialState, true);
  return (
    <ServerLocaleContext.Provider value={value}>
      {children}
    </ServerLocaleContext.Provider>
  );
}

export function useServerLocale(): ServerLocaleContextValue {
  const value = useContext(ServerLocaleContext);
  const fallback = useServerLocaleController(
    "authenticated",
    undefined,
    value === null,
  );
  return value ?? fallback;
}
