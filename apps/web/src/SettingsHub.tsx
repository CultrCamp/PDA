import { useEffect, useState } from "react";
import { chatRequest, readDiagnostics } from "./chat";
import type { CharacterBundle } from "./characters";
import { navigateTo, SETTINGS_LICENSE_ITEM, SETTINGS_NAV_GROUPS } from "./navigation";
import { useAppearance } from "./useAppearance";
import { CompanionAvatar, StatusChip } from "./ui/primitives";

function gatewayLabelFromSlots(
  slots: Array<{ lifecycle_state: string }> | undefined,
): string | null {
  if (!slots || slots.length === 0) return null;
  const healthy = slots.filter(
    (slot) => slot.lifecycle_state === "idle" || slot.lifecycle_state === "active",
  ).length;
  return `Gateway ${healthy}/${slots.length}`;
}

export function SettingsHub({
  authMode,
  online,
}: {
  readonly authMode: string;
  readonly online: boolean;
}) {
  const { skinId } = useAppearance();
  const [character, setCharacter] = useState<CharacterBundle | null>(null);
  const [gatewayLabel, setGatewayLabel] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined" && window.matchMedia("(min-width: 768px)").matches) {
      navigateTo("/settings/character", { replace: true });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void chatRequest<CharacterBundle[]>("/characters", { signal: controller.signal }).then(
      (items) => {
        if (controller.signal.aborted) return;
        setCharacter(items[0] ?? null);
      },
      () => {},
    );
    void readDiagnostics(controller.signal).then(
      (diagnostics) => {
        if (controller.signal.aborted || !diagnostics) return;
        setGatewayLabel(gatewayLabelFromSlots(diagnostics.slots));
      },
      () => {},
    );
    return () => controller.abort();
  }, []);

  return (
    <div className="settings-hub">
      <section className="ui-card settings-hub-card settings-hub-character" aria-label="활성 캐릭터">
        <CompanionAvatar name={character?.name ?? "AI"} size={40} />
        <div className="settings-hub-character-text">
          <strong>{character?.name ?? "활성 캐릭터 없음"}</strong>
          <span className="settings-hub-meta">
            {character
              ? `${character.live2d.model_id} · v${character.version}`
              : "캐릭터를 등록하면 여기에 표시됩니다."}
          </span>
        </div>
        <span className="settings-hub-badge">전역 동기화</span>
      </section>

      <section className="ui-card settings-hub-card settings-hub-telemetry" aria-label="연결 상태">
        {gatewayLabel && <StatusChip state="normal">{gatewayLabel}</StatusChip>}
        <StatusChip state={online ? "normal" : "warning"}>
          <span className="connection" data-connected={online} role="status">
            {online ? "온라인" : "오프라인"}
          </span>
        </StatusChip>
        <StatusChip state={authMode === "Disabled" ? "warning" : "normal"}>
          인증: {authMode}
        </StatusChip>
      </section>

      <section className="ui-card settings-hub-card settings-hub-scheme" aria-label="활성 컬러 스킴">
        <span className="settings-hub-meta">컬러 스킴</span>
        <strong>{skinId}</strong>
      </section>

      {SETTINGS_NAV_GROUPS.map((group) => (
        <section key={group.title} className="settings-hub-group" aria-label={group.title}>
          <h2>{group.title}</h2>
          <ul className="settings-hub-list">
            {group.items.map((item) => (
              <li key={item.href}>
                <a
                  href={item.href}
                  className="settings-hub-item"
                  onClick={(event) => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    navigateTo(item.href);
                  }}
                >
                  <span>{item.label}</span>
                  {item.meta && <span className="settings-hub-meta">{item.meta}</span>}
                </a>
              </li>
            ))}
          </ul>
        </section>
      ))}

      <a
        href={SETTINGS_LICENSE_ITEM.href}
        className="settings-hub-item settings-hub-license"
        onClick={(event) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          navigateTo(SETTINGS_LICENSE_ITEM.href);
        }}
      >
        <span>{SETTINGS_LICENSE_ITEM.label}</span>
        <span className="settings-hub-meta">{SETTINGS_LICENSE_ITEM.meta}</span>
      </a>
    </div>
  );
}
