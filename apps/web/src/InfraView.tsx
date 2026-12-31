import { navigateTo } from "./navigation.ts";
import { MobileTopBar } from "./ui/shell";

export interface InfraViewProps {
  readonly incidentId?: string;
  readonly targetId?: string;
  readonly online?: boolean;
  readonly backendMode?: "normal" | "degraded" | "unknown";
}

export function InfraView({
  incidentId,
  targetId,
  online = true,
  backendMode = "unknown",
}: InfraViewProps) {
  const degraded = backendMode === "degraded";
  const targetDetail = Boolean(targetId);
  const incidentDetail = Boolean(incidentId);
  const detail = targetDetail || incidentDetail;
  const heading = targetDetail ? "대상 상세" : incidentDetail ? "인시던트 상세" : "서버";

  return (
    <section
      className="infra-view"
      aria-labelledby="infra-heading"
      data-view={detail ? "detail" : "list"}
      data-async-state="empty"
      data-target-id={targetId}
      data-incident-id={incidentId}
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
          {targetDetail
            ? "대상 정보를 아직 사용할 수 없습니다."
            : incidentDetail
              ? "인시던트 정보를 아직 사용할 수 없습니다."
              : "모니터링 데이터가 없습니다."}
        </p>
      </div>
    </section>
  );
}
