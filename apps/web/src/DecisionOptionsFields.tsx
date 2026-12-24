import { useEffect, useState } from "react";
import { defaultDecisionPath } from "./providersApi";
import type {
  DecisionAdapterType,
  DecisionAuthType,
  DecisionEvaluateMode,
  DecisionFallbackStrategy,
  DecisionOutcome,
  DecisionProviderOptions,
} from "./providersApi";

const DECISION_OUTCOMES: readonly DecisionOutcome[] = [
  "MANUAL_REVIEW",
  "ALLOW",
  "BLOCK",
  "QUARANTINE",
  "APPROVE",
  "DENY",
];

function parseList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

type DecisionOptionsFieldsProps = {
  idPrefix: string;
  protocol: DecisionAdapterType;
  options: DecisionProviderOptions;
  onChange: (next: DecisionProviderOptions) => void;
  disabled?: boolean;
};

export function DecisionOptionsFields({
  idPrefix,
  protocol,
  options,
  onChange,
  disabled = false,
}: DecisionOptionsFieldsProps) {
  const id = (name: string) => `${idPrefix}-decision-${name}`;
  const [piiText, setPiiText] = useState(options.pii_features.join(", "));
  const [routesText, setRoutesText] = useState(options.model_routes.join(", "));
  const piiKey = options.pii_features.join(", ");
  const routesKey = options.model_routes.join(", ");

  useEffect(() => {
    setPiiText(piiKey);
  }, [piiKey]);
  useEffect(() => {
    setRoutesText(routesKey);
  }, [routesKey]);

  function update(patch: Partial<DecisionProviderOptions>) {
    onChange({ ...options, ...patch });
  }

  return (
    <>
      <div className="provider-form-row">
        <label htmlFor={id("auth-type")}>인증 방식</label>
        <select
          id={id("auth-type")}
          value={options.auth_type}
          disabled={disabled}
          onChange={(event) =>
            update({ auth_type: event.target.value as DecisionAuthType })
          }
        >
          <option value="bearer_token">Bearer Token</option>
          <option value="service_token">Service Token</option>
          <option value="none">없음</option>
          <option value="mtls">mTLS</option>
        </select>
      </div>
      {options.auth_type === "mtls" && (
        <>
          <div className="provider-form-row">
            <label htmlFor={id("ca-cert")}>CA 인증서 경로</label>
            <input
              id={id("ca-cert")}
              value={options.ca_cert_path ?? ""}
              disabled={disabled}
              onChange={(event) =>
                update({ ca_cert_path: event.target.value || null })
              }
              placeholder="/etc/pda/decision-ca.pem (선택)"
              maxLength={512}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={id("client-cert")}>클라이언트 인증서 경로</label>
            <input
              id={id("client-cert")}
              value={options.client_cert_path ?? ""}
              disabled={disabled}
              onChange={(event) =>
                update({ client_cert_path: event.target.value || null })
              }
              required
              maxLength={512}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={id("client-key")}>클라이언트 키 경로</label>
            <input
              id={id("client-key")}
              value={options.client_key_path ?? ""}
              disabled={disabled}
              onChange={(event) =>
                update({ client_key_path: event.target.value || null })
              }
              required
              maxLength={512}
            />
          </div>
        </>
      )}
      <div className="provider-form-row">
        <label htmlFor={id("path")}>평가 경로</label>
        <input
          id={id("path")}
          value={options.path}
          disabled={disabled}
          onChange={(event) => update({ path: event.target.value })}
          placeholder={defaultDecisionPath(protocol)}
          pattern="^/.*"
          required
          maxLength={256}
        />
      </div>
      {protocol === "rest_decisions_v1" && (
        <div className="provider-form-row">
          <label htmlFor={id("evaluate-mode")}>평가 모드</label>
          <select
            id={id("evaluate-mode")}
            value={options.evaluate_mode}
            disabled={disabled}
            onChange={(event) =>
              update({
                evaluate_mode: event.target.value as DecisionEvaluateMode,
              })
            }
          >
            <option value="evaluate">단순 평가 (:evaluate)</option>
            <option value="record">이력 저장 (/v1/decisions)</option>
          </select>
        </div>
      )}
      <div className="provider-form-grid">
        <div className="provider-form-row">
          <label htmlFor={id("fallback-strategy")}>Fallback 전략</label>
          <select
            id={id("fallback-strategy")}
            value={options.fallback_strategy}
            disabled={disabled}
            onChange={(event) => {
              const strategy = event.target.value as DecisionFallbackStrategy;
              update({
                fallback_strategy: strategy,
                secondary_provider_key:
                  strategy === "secondary_provider"
                    ? options.secondary_provider_key
                    : null,
              });
            }}
          >
            <option value="default_outcome">기본 안전 결과</option>
            <option value="secondary_provider">보조 프로바이더</option>
            <option value="fail_fast">즉시 실패</option>
          </select>
        </div>
        {options.fallback_strategy === "default_outcome" && (
          <div className="provider-form-row">
            <label htmlFor={id("default-outcome")}>기본 결과</label>
            <select
              id={id("default-outcome")}
              value={options.default_outcome}
              disabled={disabled}
              onChange={(event) =>
                update({
                  default_outcome: event.target.value as DecisionOutcome,
                })
              }
            >
              {DECISION_OUTCOMES.map((outcome) => (
                <option key={outcome} value={outcome}>
                  {outcome}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>
      {options.fallback_strategy === "secondary_provider" && (
        <div className="provider-form-row">
          <label htmlFor={id("secondary-provider")}>보조 Provider Key</label>
          <input
            id={id("secondary-provider")}
            value={options.secondary_provider_key ?? ""}
            disabled={disabled}
            onChange={(event) =>
              update({ secondary_provider_key: event.target.value || null })
            }
            placeholder="보조 Decision Provider의 Provider Key"
            pattern="^[a-zA-Z0-9._-]+$"
            required
            maxLength={64}
          />
        </div>
      )}
      <div className="provider-form-row">
        <label htmlFor={id("shadow-provider")}>Shadow Provider Key</label>
        <input
          id={id("shadow-provider")}
          value={options.shadow_provider_key ?? ""}
          disabled={disabled}
          onChange={(event) =>
            update({ shadow_provider_key: event.target.value || null })
          }
          placeholder="선택: Shadow 모드 복제 호출 대상"
          pattern="^[a-zA-Z0-9._-]+$"
          maxLength={64}
        />
      </div>
      <div className="provider-form-row">
        <label htmlFor={id("pii-features")}>PII features (쉼표 구분)</label>
        <input
          id={id("pii-features")}
          value={piiText}
          disabled={disabled}
          onChange={(event) => setPiiText(event.target.value)}
          onBlur={() => update({ pii_features: parseList(piiText) })}
          placeholder="email, phone"
          maxLength={512}
        />
      </div>
      <div className="provider-form-row">
        <label htmlFor={id("model-routes")}>라우팅 모델 ID (쉼표 구분)</label>
        <input
          id={id("model-routes")}
          value={routesText}
          disabled={disabled}
          onChange={(event) => setRoutesText(event.target.value)}
          onBlur={() => update({ model_routes: parseList(routesText) })}
          placeholder="mcp-content-filter"
          maxLength={512}
        />
      </div>
    </>
  );
}
