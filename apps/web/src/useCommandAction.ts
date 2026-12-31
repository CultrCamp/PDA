import { useCallback, useRef, useState } from "react";

export interface CommandAction {
  readonly busy: boolean;
  readonly error: string;
  readonly setError: (message: string) => void;
  readonly run: (work: () => Promise<unknown>) => Promise<void>;
}

/**
 * Runs an async auth command with shared busy/error handling and refreshes
 * auth state before and after completion (AuthGate, SecuritySettings).
 */
export function useCommandAction(after: () => Promise<void> | void): CommandAction {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const afterRef = useRef(after);
  afterRef.current = after;

  const run = useCallback(async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
      await afterRef.current();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : "요청을 처리할 수 없습니다.",
      );
    } finally {
      await afterRef.current();
      setBusy(false);
    }
  }, []);

  return { busy, error, setError, run };
}
