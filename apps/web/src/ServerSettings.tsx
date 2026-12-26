import {
  ServerConnectionSection,
  useServerConnectionForm,
} from "./ServerConnectionSection";
import { ServerTimezoneSection } from "./ServerTimezoneSection";
import type { SetupStatus } from "./setupApi";
import { Button } from "./ui/primitives";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function ServerSettings({ status, onRefresh }: Props) {
  if (status === undefined) {
    return <p role="status">서버 설정 상태 확인 중</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          서버 설정 상태를 확인할 수 없습니다.
        </p>
        <Button type="button" size="sm" hug onClick={() => void onRefresh()}>
          다시 확인
        </Button>
      </div>
    );
  }
  return <ServerSettingsBody status={status} />;
}

function ServerSettingsBody({ status }: { status: SetupStatus }) {
  const connection = useServerConnectionForm(status.server);
  return (
    <div className="ui-card settings-card setup-wizard">
      <ServerTimezoneSection />
      <ServerConnectionSection
        server={status.server}
        title="DB/Redis 연결 설정"
        form={connection}
        showServerBasics={false}
      />
    </div>
  );
}
