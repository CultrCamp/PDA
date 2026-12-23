# Conventions

## Python
- Type hints throughout; explicit validation and exceptions.
- Provider split into `Protocol` + Mock/adapter; connection/request/response limits, timeout/backoff/cancel semantics explicit. Streaming partial failure is never saved as final success.
- API route flow: route -> service -> authorization -> repository/provider. Domain layer must not import external SDKs.
- Secrets referenced by `secret_ref`, separate from values. Prompt files live outside code with version/hash/tool-scope manifest; prompts alone never enforce security.
- Never store internal LLM reasoning text in trace data; record decisions/tool calls/evidence only.
- Agent typed output must match `docs/AGENT_SPEC.md`. Every tool call trace carries correlation/request/job IDs.
- Job idempotency + durable queue/outbox; UTC storage, user-TZ presentation.
- Durable slot: do not release after timeout if a previous request may still be alive.
- No parallel LLM execution for the same key; Gateway single owner, no failover re-call before prior request is confirmed finished.

## Web/TS
- `apps/web` uses oxlint; `npm run build` = `tsc --noEmit` + `vite build`.
- PWA: only static assets cached by service worker; sensitive API responses `no-store`.
- UI must follow `docs/IA.md`; keyboard/motion-reduction/mic-permission indication; multi-device resync.

## General repo
- Each commit: one logical change, descriptive subject + body explaining what/why, plus a `Model:` trailer naming the model that did the work (see `docs/agents/general/git_workflow.md`).
- Branch from `develop` for features/fixes; PRs target `develop`. Releases/hotfixes go to production branch and merge back to `develop` via PR.
- Check `git status` before work; preserve user changes; no unrelated edits.
- New dependencies require purpose/license/ARM64 review; minimize. Do not install OS programs without asking.
- Work matching `docs/agents/general/README.md` must read the linked instruction file (git workflow, subagent workflow, README/doc authoring).
- Delegate independent design/review/debug/coding units to subagents when applicable (`docs/agents/general/subagent_workflow.md`): design/review high effort, debug medium, coding low.
- Issues live in GitHub `CultrCamp/PDA`; use `gh ... --repo CultrCamp/PDA` for writes. Triage labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`.
- Do not treat repo as public; run redaction/license/secret verification before any public release.
- License: vendor upstream is pinned submodule; do not modify/redistribute original assets without permission; AGPL-3.0 and per-asset CC BY-NC-ND conditions apply.
