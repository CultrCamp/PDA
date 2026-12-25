import { useEffect, useState } from "react";
import { navigateTo } from "./navigation";
import { ProviderSettings } from "./ProviderSettings";
import type { ProviderList } from "./providersApi";
import { draftToInput } from "./ServerConnectionFields";
import {
  ServerConnectionSection,
  useServerConnectionForm,
} from "./ServerConnectionSection";
import {
  completeSetup,
  SetupRequestError,
} from "./setupApi";
import type { SetupFieldError, SetupStatus } from "./setupApi";
import { Button } from "./ui/primitives";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function SetupWizard({ status, onRefresh }: Props) {
  if (status === undefined) {
    return <p role="status">초기 설정 상태 확인 중</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          초기 설정 상태를 확인할 수 없습니다.
        </p>
        <Button type="button" size="sm" hug onClick={() => void onRefresh()}>
          다시 확인
        </Button>
      </div>
    );
  }
  if (status.completed) {
    return (
      <div className="setup-wizard">
        <p role="status">
          초기 설정이 완료되었습니다. 설치용 설정 파일({status.config_file})을 서버 배포
          볼륨에 저장했습니다. 파일 내용과 비밀값은 표시하지 않습니다.
        </p>
        <Button type="button" size="sm" hug onClick={() => navigateTo("/app")}>
          다음
        </Button>
      </div>
    );
  }
  return <SetupWizardBody status={status} onRefresh={onRefresh} />;
}

function SetupWizardBody({
  status,
  onRefresh,
}: {
  status: SetupStatus;
  onRefresh: () => Promise<void>;
}) {
  const [providerReady, setProviderReady] = useState(status.provider_ready);
  const [busy, setBusy] = useState(false);
  const [completeError, setCompleteError] = useState("");
  const connection = useServerConnectionForm(status.server, () => setCompleteError(""));

  useEffect(() => {
    setProviderReady(status.provider_ready);
  }, [status.provider_ready]);

  async function handleComplete() {
    setBusy(true);
    setCompleteError("");
    try {
      await completeSetup(connection.editing ? draftToInput(connection.draft) : null);
      await onRefresh();
    } catch (failure) {
      if (failure instanceof SetupRequestError) {
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of failure.fields) mapped[item.field] = item;
        connection.setFieldErrors(mapped);
        setCompleteError(failure.message);
        if (failure.status === 409) await onRefresh();
      } else {
        setCompleteError(
          failure instanceof Error
            ? failure.message
            : "초기 설정을 완료할 수 없습니다.",
        );
      }
    } finally {
      setBusy(false);
    }
  }

  function handleProviderList(list: ProviderList) {
    setProviderReady(
      list.items.some(
        (item) => item.enabled && item.capability.last_test_status === "ok",
      ),
    );
  }

  const completeDisabled =
    busy || connection.busy || !providerReady || (connection.editing && !connection.valid);

  return (
    <div className="setup-wizard">
      <p role="note">
        일회용 토큰으로 등록한 소유자 세션에서 서버 연결 정보와 Provider를 설정한 뒤 설치용
        YAML을 생성합니다. 이 마법사는 .env를 읽거나 쓰지 않습니다.
      </p>

      <ServerConnectionSection
        server={status.server}
        title="서버 연결 정보"
        form={connection}
        disabled={busy}
        summaryExtra={
          <>
            <p>서버 주소: {status.server.origin}</p>
            <p>시간대: {status.server.timezone}</p>
          </>
        }
      />

      <section aria-label="Provider 설정">
        <h2>Provider 설정</h2>
        <ProviderSettings onListChange={handleProviderList} />
      </section>

      <section aria-label="설치용 YAML 생성">
        <h2>설치용 YAML 생성</h2>
        <p role="note">
          활성 Provider 중 하나 이상이 마지막 연결·모델 검사를 통과해야 완료할 수 있습니다.
        </p>
        {!providerReady && (
          <p role="status">
            활성 Provider 중 하나 이상이 마지막 연결·모델 검사를 통과해야 합니다.
          </p>
        )}
        {completeError && (
          <p className="notice" role="alert">
            {completeError}
          </p>
        )}
        <Button
          type="button"
          variant="primary"
          size="sm"
          hug
          disabled={completeDisabled}
          onClick={() => void handleComplete()}
        >
          설치용 YAML 생성
        </Button>
        <Button type="button" size="sm" hug onClick={() => navigateTo("/app")}>
          다음
        </Button>
      </section>
    </div>
  );
}
