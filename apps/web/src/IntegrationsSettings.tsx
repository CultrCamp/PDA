import { useCallback, useEffect, useRef, useState } from "react";
import { IntegrationCard } from "./IntegrationCard";
import { IntegrationCreateDialog } from "./IntegrationCreateDialog";
import {
  INTEGRATION_ERROR_LABELS,
  POST_CREATE_FAILURE_CODES,
  IntegrationRequestError,
  classifyLoadFailure,
  failureMessage,
} from "./integrations";
import type {
  IntegrationCreatePayload,
  IntegrationItem,
  IntegrationList,
  IntegrationLoadState,
  IntegrationUpdatePatch,
} from "./integrations";
import { integrationApiFetch } from "./integrationsApi";

type LoadFailure = { kind: IntegrationLoadState; message: string };

export function IntegrationsSettings() {
  const [list, setList] = useState<IntegrationList | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailure, setLoadFailure] = useState<LoadFailure | null>(null);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const loadedRef = useRef(false);

  const refresh = useCallback(async () => {
    if (!loadedRef.current) setLoading(true);
    try {
      const data = await integrationApiFetch<IntegrationList>("");
      loadedRef.current = true;
      setList(data);
      setLoadFailure(null);
    } catch (failure) {
      setLoadFailure({
        kind: classifyLoadFailure(failure, loadedRef.current),
        message: failureMessage(failure, "MCP 통합 목록을 불러올 수 없습니다."),
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const oauth = params.get("oauth");
    if (!oauth) return;
    if (oauth === "success") {
      setNotice("OAuth2 인증을 완료했습니다. 도구를 다시 발견합니다.");
    } else {
      const reason = params.get("reason") ?? "";
      setError(
        INTEGRATION_ERROR_LABELS[reason] ?? "OAuth2 인증을 완료하지 못했습니다.",
      );
    }
    window.history.replaceState(null, "", window.location.pathname);
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const onOnline = () => {
      setOnline(true);
      void refresh();
    };
    const onOffline = () => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [refresh]);

  const closeCreate = useCallback(() => {
    setCreateOpen(false);
    setError("");
  }, []);

  async function handleCreate(payload: IntegrationCreatePayload) {
    setBusyId("create");
    setError("");
    setNotice("");
    try {
      const created = await integrationApiFetch<IntegrationItem>("", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setNotice(
        `${created.label} MCP를 등록하고 도구를 발견했습니다. 활성화 상태이므로 즉시 사용할 수 있습니다.`,
      );
      setCreateOpen(false);
      await refresh();
    } catch (failure) {
      const message = failureMessage(failure, "MCP 통합 등록에 실패했습니다.");
      if (
        failure instanceof IntegrationRequestError &&
        POST_CREATE_FAILURE_CODES.has(failure.code)
      ) {
        setError(
          `${message} 통합은 저장되었지만 발견·검증을 완료하지 못했습니다. 설정을 확인한 뒤 다시 활성화해 주세요.`,
        );
        setCreateOpen(false);
        await refresh();
      } else {
        setError(message);
      }
    } finally {
      setBusyId(null);
    }
  }

  async function handleUpdate(
    id: string,
    patch: IntegrationUpdatePatch,
  ): Promise<IntegrationItem> {
    setBusyId(id);
    setError("");
    setNotice("");
    try {
      const updated = await integrationApiFetch<IntegrationItem>(`/${id}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      const keys = Object.keys(patch);
      if (keys.length === 1 && keys[0] === "widget_enabled") {
        if (updated.widget_enabled) {
          setNotice(
            updated.enabled
              ? `${updated.label} 위젯 capability를 켰습니다. 템플릿·가이드라인을 자동으로 반영했습니다.`
              : `${updated.label} 위젯 capability를 켰습니다. MCP를 활성화하면 템플릿·가이드라인을 자동으로 반영합니다.`,
          );
        } else {
          setNotice(`${updated.label} 위젯 capability를 껐습니다. 일반 도구는 계속 노출됩니다.`);
        }
      } else if (keys.length === 1 && keys[0] === "enabled") {
        setNotice(
          updated.enabled
            ? `${updated.label} MCP를 활성화하고 도구를 다시 발견했습니다. 즉시 사용할 수 있습니다.`
            : `${updated.label} MCP를 비활성화했습니다. 도구와 위젯은 호출되지 않습니다.`,
        );
      } else {
        setNotice(`${updated.label} MCP 설정을 저장했습니다.`);
      }
      await refresh();
      return updated;
    } catch (failure) {
      setError(failureMessage(failure, "MCP 설정 저장에 실패했습니다."));
      throw failure;
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(item: IntegrationItem) {
    setBusyId(item.id);
    setError("");
    setNotice("");
    try {
      await integrationApiFetch<{ deleted: boolean }>(`/${item.id}`, { method: "DELETE" });
      setNotice(`${item.label} MCP를 삭제했습니다.`);
      await refresh();
    } catch (failure) {
      setError(failureMessage(failure, "MCP 삭제에 실패했습니다."));
    } finally {
      setBusyId(null);
    }
  }

  const asyncState: IntegrationLoadState | "loading" | "ready" | "empty" = loading
    ? "loading"
    : loadFailure
      ? loadFailure.kind
      : !online && list
        ? "stale"
        : list && list.items.length === 0
          ? "empty"
          : "ready";

  return (
    <div
      className="provider-settings integration-settings"
      data-async-state={asyncState}
    >
      <p className="provider-policy-banner" role="note">
        데이터소스별 MCP를 하나의 관리자에서 등록·발견·활성화합니다. Streamable HTTP는 HTTPS
        endpoint와 서버 endpoint allowlist, STDIO는 서버 command·작업 디렉터리 allowlist에 등록된
        실행 파일과 경로만 허용됩니다. HTTP 인증은 Bearer, 사용자 Header, 쿼리 파라미터, OAuth2
        Client Credentials를 지원하며 비밀값은 서버에 암호화 저장되고 다시 표시하지 않습니다. 위젯
        capability를 켜면 같은 MCP의 일반 도구와 위젯 템플릿·가이드라인을 함께 노출합니다. 번들
        MCP는 기본 목록에 표시되며 활성 상태만 전환합니다.
      </p>
      {loadFailure && (
        <div className="notice" role="alert">
          <span>
            {loadFailure.kind === "denied"
              ? `인증이 필요합니다. ${loadFailure.message}`
              : loadFailure.message}
          </span>
          {loadFailure.kind !== "denied" && (
            <button type="button" className="chip chip-sm" onClick={() => void refresh()}>
              다시 시도
            </button>
          )}
        </div>
      )}
      {!online && (
        <p className="notice" role="status">
          오프라인 상태입니다. 마지막으로 불러온 목록을 표시합니다.
        </p>
      )}
      {error && !createOpen && <p className="notice" role="alert">{error}</p>}
      {notice && <p className="provider-notice" role="status">{notice}</p>}

      {createOpen && (
        <IntegrationCreateDialog
          error={error}
          busy={busyId !== null}
          onClose={closeCreate}
          onCreate={handleCreate}
        />
      )}

      <section aria-label="등록된 MCP 통합 목록" className="provider-section">
        <div className="provider-section-header">
          <h2>등록된 MCP 통합</h2>
          <button
            type="button"
            className="provider-add-button"
            onClick={() => {
              setError("");
              setNotice("");
              setCreateOpen(true);
            }}
            aria-label="새 MCP 등록"
            title="새 MCP 등록"
          >
            +
          </button>
        </div>
        {loading ? (
          <p role="status">MCP 통합 목록을 불러오는 중입니다.</p>
        ) : !list ? null : list.items.length === 0 ? (
          <p className="provider-meta">
            등록된 MCP 통합이 없습니다. + 버튼으로 데이터소스 MCP를 등록해 주세요.
          </p>
        ) : (
          <ul className="provider-list">
            {list.items.map((item) => (
              <IntegrationCard
                key={item.id}
                item={item}
                busy={busyId !== null}
                onUpdate={handleUpdate}
                onDelete={handleDelete}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
