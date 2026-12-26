import { useCallback, useEffect, useState } from "react";
import { AuthSteps } from "./AuthScreens";
import { BootstrapSetup } from "./BootstrapSetup";
import { readBootstrapStatus } from "./setupApi";
import type { BootstrapStatus } from "./setupApi";
import { AuthLayout } from "./ui/shell";
import { useAppearance } from "./useAppearance";

export function BootstrapRoot() {
  useAppearance();
  const [status, setStatus] = useState<BootstrapStatus | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const next = await readBootstrapStatus();
      if (next?.required) {
        setStatus(next);
        setError("");
        return;
      }
      window.setTimeout(() => window.location.reload(), 500);
    } catch {
      setError("초기 설정 상태를 확인할 수 없습니다.");
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  return (
    <AuthLayout label="초기 설정" wide>
      <AuthSteps current={1} />
      <h1>초기 설정</h1>
      {status ? (
        <BootstrapSetup
          status={status}
          onRestart={async () => {
            window.location.reload();
          }}
        />
      ) : error ? (
        <p role="alert">{error}</p>
      ) : (
        <p role="status">초기 설정 상태 확인 중</p>
      )}
    </AuthLayout>
  );
}
