import { useEffect } from "react";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import { useActiveCharacter } from "./activeCharacter";
import {
  linkClickHandler,
  navigateTo,
  settingsLicenseItem,
  settingsNavGroups,
} from "./navigation";
import { useAppearance } from "./useAppearance";
import { CompanionAvatar, StatusChip } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

export function SettingsHub({
  authMode,
  authDisabled,
  online,
}: {
  readonly authMode: string;
  readonly authDisabled: boolean;
  readonly online: boolean;
}) {
  const { t } = useI18n();
  const { skin } = useAppearance();
  const { bundle: character } = useActiveCharacter(true);
  const groups = settingsNavGroups();
  const license = settingsLicenseItem();

  useEffect(() => {
    if (typeof window !== "undefined" && window.matchMedia("(min-width: 768px)").matches) {
      navigateTo("/settings/character", { replace: true });
    }
  }, []);

  const avatarUrl = character ? resolveCharacterAvatarModel(character).avatarUrl : undefined;

  return (
    <div className="settings-hub">
      <section className="ui-card settings-hub-card settings-hub-character" aria-label={t("settings.hub.activeCharacter")}>
        <CompanionAvatar name={character?.name ?? "AI"} src={avatarUrl} size={40} />
        <div className="settings-hub-character-text">
          <strong>{character?.name ?? t("settings.hub.noActiveCharacter")}</strong>
          {character && (
            <span className="settings-hub-meta">
              {t("settings.hub.version", { version: character.version })}
            </span>
          )}
        </div>
      </section>

      <section className="ui-card settings-hub-card settings-hub-telemetry" aria-label={t("settings.hub.connectionStatus")}>
        <StatusChip state={online ? "normal" : "warning"}>
          <span className="connection" data-connected={online} role="status">
            {online ? t("auth.status.online") : t("auth.status.offline")}
          </span>
        </StatusChip>
        <StatusChip state={authDisabled ? "warning" : "normal"}>
          {authMode}
        </StatusChip>
      </section>

      <section className="ui-card settings-hub-card settings-hub-scheme" aria-label={t("settings.hub.activeColorScheme")}>
        <span className="settings-hub-meta">{t("settings.hub.colorScheme")}</span>
        <strong>{skin.scheme} · {skin.palette}</strong>
      </section>

      {groups.map((group) => (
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
        href={license.href}
        className="settings-hub-item settings-hub-license"
        aria-label={license.label}
        onClick={linkClickHandler(license.href)}
      >
        <span>{license.label}</span>
      </a>
    </div>
  );
}
