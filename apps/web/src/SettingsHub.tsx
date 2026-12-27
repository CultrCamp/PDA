import { useEffect } from "react";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import { useActiveCharacter } from "./activeCharacter";
import {
  linkClickHandler,
  navigateTo,
  SETTINGS_LICENSE_ITEM,
  SETTINGS_NAV_GROUPS,
} from "./navigation";
import { useAppearance } from "./useAppearance";
import { CompanionAvatar, StatusChip } from "./ui/primitives";

export function SettingsHub({
  authMode,
  authDisabled,
  online,
}: {
  readonly authMode: string;
  readonly authDisabled: boolean;
  readonly online: boolean;
}) {
  const { skin } = useAppearance();
  const { bundle: character } = useActiveCharacter(true);

  useEffect(() => {
    if (typeof window !== "undefined" && window.matchMedia("(min-width: 768px)").matches) {
      navigateTo("/settings/character", { replace: true });
    }
  }, []);

  const avatarUrl = character ? resolveCharacterAvatarModel(character).avatarUrl : undefined;

  return (
    <div className="settings-hub">
      <section className="ui-card settings-hub-card settings-hub-character" aria-label="활성 캐릭터">
        <CompanionAvatar name={character?.name ?? "AI"} src={avatarUrl} size={40} />
        <div className="settings-hub-character-text">
          <strong>{character?.name ?? "활성 캐릭터 없음"}</strong>
          {character && (
            <span className="settings-hub-meta">
              버전 {character.version}
            </span>
          )}
        </div>
      </section>

      <section className="ui-card settings-hub-card settings-hub-telemetry" aria-label="연결 상태">
        <StatusChip state={online ? "normal" : "warning"}>
          <span className="connection" data-connected={online} role="status">
            {online ? "온라인" : "오프라인"}
          </span>
        </StatusChip>
        <StatusChip state={authDisabled ? "warning" : "normal"}>
          {authMode}
        </StatusChip>
      </section>

      <section className="ui-card settings-hub-card settings-hub-scheme" aria-label="활성 컬러 스킴">
        <span className="settings-hub-meta">컬러 스킴</span>
        <strong>{skin.scheme} · {skin.palette}</strong>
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
                  aria-label={item.label}
                  onClick={linkClickHandler(item.href)}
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
        aria-label={SETTINGS_LICENSE_ITEM.label}
        onClick={linkClickHandler(SETTINGS_LICENSE_ITEM.href)}
      >
        <span>{SETTINGS_LICENSE_ITEM.label}</span>
      </a>
    </div>
  );
}
