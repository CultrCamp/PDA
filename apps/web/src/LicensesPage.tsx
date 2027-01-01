import { useMemo, useState } from "react";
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
        <p role="alert">라이선스 고지를 표시할 수 없습니다.</p>
      </main>
    );
  }

  return (
    <main className="licenses-page">
      <header className="licenses-top-bar">
        <a href={backHref} className="mobile-back-link" onClick={linkClickHandler(backHref)}>
          <span aria-hidden="true">‹</span>
          <span>돌아가기</span>
        </a>
        <h1>라이선스 · 출처 고지</h1>
        <Badge tone="info">인증 불필요 · 정적 페이지</Badge>
        <span className="licenses-meta">
          매니페스트 v{LICENSE_MANIFEST.schemaVersion} · 기준일 {LICENSE_MANIFEST.updatedAt}
        </span>
      </header>
      <div className="licenses-body">
        <p className="licenses-intro">프로젝트와 제3자 구성요소의 라이선스 고지입니다.</p>
        <div className="licenses-controls">
          <label className="sr-only" htmlFor="licenses-search">
            이름 · 라이선스 검색
          </label>
          <input
            id="licenses-search"
            className="licenses-search"
            type="search"
            placeholder="이름 · 라이선스 검색..."
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <div className="licenses-filters" role="group" aria-label="분류 필터">
            <button
              type="button"
              className="chip licenses-filter"
              aria-pressed={category === "all"}
              onClick={() => setCategory("all")}
            >
              전체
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
            <p>검색 결과가 없습니다.</p>
            <button type="button" className="chip" onClick={resetFilters}>
              검색 초기화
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
                        <dt>버전</dt>
                        <dd>{entry.version}</dd>
                        <dt>저작권</dt>
                        <dd>{entry.copyright}</dd>
                        {entry.sourceUrl && (
                          <>
                            <dt>출처</dt>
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
                        {isOpen ? "라이선스 전문 접기" : "라이선스 전문 보기"}
                      </button>
                      <div
                        id={`license-text-${entry.id}`}
                        className="licenses-text-panel"
                        hidden={!isOpen}
                      >
                        <p className="licenses-text-caption">로컬 라이선스 원문 · 원문 무수정</p>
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
            <summary>제외 항목</summary>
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
