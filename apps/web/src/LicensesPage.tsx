import { useMemo, useState } from "react";
import { useI18n } from "./i18n/store.ts";
import { linkClickHandler } from "./navigation";
import { Badge } from "./ui/primitives";
import {
  LICENSE_CATEGORY_LABELS,
  LICENSE_CATEGORY_ORDER,
  LICENSE_MANIFEST,
  validateLicenseManifest,
} from "./licenses/manifest";
import type { LicenseCategory } from "./licenses/manifest";
import { LICENSE_TEXTS } from "./licenses/texts";

type ManifestEntry = (typeof LICENSE_MANIFEST.entries)[number];

export interface LicensesPageProps {
  readonly backHref: "/login" | "/settings";
}

type CategoryFilter = LicenseCategory | "all";

const VALIDATION = validateLicenseManifest(LICENSE_MANIFEST, LICENSE_TEXTS);

const PRESENT_CATEGORIES: readonly LicenseCategory[] = LICENSE_CATEGORY_ORDER.filter(
  (category) => LICENSE_MANIFEST.entries.some((entry) => entry.category === category),
);

function matchesQuery(entry: ManifestEntry, normalizedQuery: string): boolean {
  if (normalizedQuery === "") return true;
  return (
    entry.name.toLocaleLowerCase().includes(normalizedQuery) ||
    entry.license.toLocaleLowerCase().includes(normalizedQuery)
  );
}

export function LicensesPage({ backHref }: LicensesPageProps) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<CategoryFilter>("all");
  const [openIds, setOpenIds] = useState<ReadonlySet<string>>(() => new Set<string>());

  const normalizedQuery = query.trim().toLocaleLowerCase();

  const filteredEntries = useMemo(
    () =>
      LICENSE_MANIFEST.entries.filter(
        (entry) =>
          (category === "all" || entry.category === category) &&
          matchesQuery(entry, normalizedQuery),
      ),
    [category, normalizedQuery],
  );

  const sections = useMemo(
    () =>
      PRESENT_CATEGORIES.map((sectionCategory) => ({
        category: sectionCategory,
        entries: filteredEntries.filter((entry) => entry.category === sectionCategory),
      })).filter((section) => section.entries.length > 0),
    [filteredEntries],
  );

  function toggleEntry(id: string) {
    setOpenIds((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function resetFilters() {
    setQuery("");
    setCategory("all");
  }

  if (!VALIDATION.ok) {
    return (
      <main className="licenses-page">
        {/* Default ko: 라이선스 고지를 표시할 수 없습니다. */}
        <p role="alert">{t("licenses.loadError")}</p>
      </main>
    );
  }

  return (
    <main className="licenses-page">
      <header className="licenses-top-bar">
        <a href={backHref} className="mobile-back-link" onClick={linkClickHandler(backHref)}>
          <span aria-hidden="true">‹</span>
          <span>{t("licenses.back")}</span>
        </a>
        <h1>{t("licenses.title")}</h1>
        <Badge tone="info">{t("licenses.badge")}</Badge>
        <span className="licenses-meta">
          {t("licenses.meta", {
            schemaVersion: LICENSE_MANIFEST.schemaVersion,
            updatedAt: LICENSE_MANIFEST.updatedAt,
          })}
        </span>
      </header>
      <div className="licenses-body">
        <p className="licenses-intro">{t("licenses.intro")}</p>
        <div className="licenses-controls">
          <label className="sr-only" htmlFor="licenses-search">
            {t("licenses.searchLabel")}
          </label>
          <input
            id="licenses-search"
            className="licenses-search"
            type="search"
            placeholder={t("licenses.searchPlaceholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <div
            className="licenses-filters"
            role="group"
            aria-label={t("licenses.filterGroup")}
          >
            <button
              type="button"
              className="chip licenses-filter"
              aria-pressed={category === "all"}
              onClick={() => setCategory("all")}
            >
              {t("licenses.filterAll")}
            </button>
            {PRESENT_CATEGORIES.map((item) => (
              <button
                key={item}
                type="button"
                className="chip licenses-filter"
                aria-pressed={category === item}
                onClick={() => setCategory(item)}
              >
                {LICENSE_CATEGORY_LABELS[item]}
              </button>
            ))}
          </div>
        </div>

        {sections.length === 0 ? (
          <div className="licenses-empty">
            <p>{t("licenses.empty")}</p>
            <button type="button" className="chip" onClick={resetFilters}>
              {t("licenses.resetSearch")}
            </button>
          </div>
        ) : (
          sections.map((section) => (
            <section
              key={section.category}
              className="licenses-category"
              aria-labelledby={`licenses-category-${section.category}`}
            >
              <h2 id={`licenses-category-${section.category}`}>
                {LICENSE_CATEGORY_LABELS[section.category]}
              </h2>
              <ul className="licenses-grid">
                {section.entries.map((entry) => {
                  const isOpen = openIds.has(entry.id);
                  return (
                    <li key={entry.id} className="ui-card licenses-card">
                      <div className="licenses-card-head">
                        <h3>{entry.name}</h3>
                        <Badge tone="neutral">{entry.license}</Badge>
                      </div>
                      <dl className="licenses-meta-list">
                        <dt>{t("licenses.version")}</dt>
                        <dd>{entry.version}</dd>
                        <dt>{t("licenses.copyright")}</dt>
                        <dd>{entry.copyright}</dd>
                        {entry.sourceUrl && (
                          <>
                            <dt>{t("licenses.source")}</dt>
                            <dd>
                              <a
                                className="licenses-source-link"
                                href={entry.sourceUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                {entry.sourceUrl}
                              </a>
                            </dd>
                          </>
                        )}
                      </dl>
                      {entry.notes && <p className="licenses-note">{entry.notes}</p>}
                      <button
                        type="button"
                        className="chip licenses-toggle"
                        aria-expanded={isOpen}
                        aria-controls={`license-text-${entry.id}`}
                        onClick={() => toggleEntry(entry.id)}
                      >
                        {isOpen ? t("licenses.textHide") : t("licenses.textShow")}
                      </button>
                      <div
                        id={`license-text-${entry.id}`}
                        className="licenses-text-panel"
                        hidden={!isOpen}
                      >
                        <p className="licenses-text-caption">
                          {t("licenses.textCaption")}
                        </p>
                        <pre className="licenses-text">
                          {LICENSE_TEXTS[entry.licenseTextId] ?? ""}
                        </pre>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))
        )}

        {LICENSE_MANIFEST.excluded.length > 0 && (
          <details className="licenses-excluded">
            <summary>{t("licenses.excluded")}</summary>
            <ul>
              {LICENSE_MANIFEST.excluded.map((item) => (
                <li key={item.id}>
                  <strong>{item.name}</strong> — {item.reason}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </main>
  );
}
