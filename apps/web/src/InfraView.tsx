import { navigateTo } from "./navigation.ts";
import { MobileTopBar } from "./ui/shell";

export interface InfraViewProps {
  readonly incidentId?: string;
  readonly online?: boolean;
  readonly backendMode?: "normal" | "degraded" | "unknown";
}

export function InfraView({
  incidentId,
  online = true,
  backendMode = "unknown",
}: InfraViewProps) {
  const degraded = backendMode === "degraded";
  const detail = Boolean(incidentId);
  const heading = detail ? "인시던트 상세" : "서버";

  return (
    <section
      className="infra-view"
      aria-labelledby="infra-heading"
      data-view={detail ? "detail" : "list"}
      data-async-state="empty"
      data-incident-id={detail ? incidentId : undefined}
    >
      <MobileTopBar
        title={heading}
        backHref={detail ? "/app/infra" : undefined}
        backLabel="서버"
        onNavigate={navigateTo}
      />
      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>서버에 연결할 수 없습니다.</span>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>비상·저하 모드에서는 모니터링 데이터를 불러올 수 없습니다.</span>
        </div>
      )}
      <header className="infra-toolbar">
        <h2 id="infra-heading">{heading}</h2>
      </header>
      <div className="state-box" role="status">
        <p>
          {detail
            ? "인시던트 정보를 아직 사용할 수 없습니다."
            : "모니터링 데이터가 없습니다."}
        </p>
      </div>
    </section>
  );
}
