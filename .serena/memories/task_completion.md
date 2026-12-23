# Task Completion Criteria

A coding task is "done" only when all applicable checks below pass and evidence is recorded.

## Python changes
- `uv run --locked ruff check apps/api apps/worker packages tests deploy`
- `uv run --locked ruff format --check apps/api apps/worker packages tests deploy`
- `uv run --locked ty check apps/api apps/worker packages tests deploy`
- `uv run --locked pytest -v` (run targeted test file(s) during iteration; full suite before completion)

## Live2D adapter changes (`packages/live2d-adapter`)
- `npm run lint`
- `npm run typecheck`
- `npm test`

## Web changes (`apps/web`)
- `npm run lint`
- `npm run build` (runs `npm run typecheck` then `vite build`)
- `npm test` (unit, `node --test tests/*.test.ts`)
- Relevant Playwright E2E: `npm run test:e2e:<feature>` (avatar/auth/providers/voice/pwa/inbox) or `npm run test:e2e`
- UI changes require screenshot evidence + verification results.

## Schema changes
- Add forward migration under `migrations/`; verify `apply_migrations`; note rollback considerations. Keep DB migration separate from emergency schema migration.

## Reporting
- Record: change summary, related FR/ADR, test commands + results, migration/rollback notes, unverified/limitations, next steps.
- For the linked GitHub issue: verify each acceptance criterion, check off only verified ones (`- [x]`), leave unverified unchecked with reason.
- Do not claim completion without test pass + verification evidence. Mark real-provider/device/ARM64 items as pending when not actually verified.
- Real AI token/cost or external-service tests run only with user-provided test credentials and explicit allowed scope; CI uses Mock only.
