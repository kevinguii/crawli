# DevOps learning program: Docker → CI/CD → Kubernetes

**Read this first in any session about Docker, CI, GitHub Actions, tests, ruff, or Kubernetes.**
Update the status board and session log at the end of every session.

## Why this exists

The owner is learning Docker and Kubernetes by productionizing Crawli as an exercise, after the project
was archived (2026-09-15). The production server (Hetzner, `5.78.187.97`) is **shut down**, so "deploy"
means pushing images to a registry and pulling/running them locally (Mac) or into a local k8s cluster.

Working style: one step at a time, explain the concepts as we go, and keep answers direct.
One branch + PR per step, cut from `main` (steps 1–2: `devops/ci-docker`, PR #1). Never commit to `main` directly; the owner commits, pushes and merges.

## Status board

| # | Step | Status |
|---|---|---|
| 1 | ruff + pytest for the sidecar (`crawl4ai-service/`) | ✅ done 2026-12-05 |
| 2 | GitHub Actions: PR workflow (ruff, pytest, eslint, tsc) — `.github/workflows/ci.yml` | ✅ green on PR #1 (2026-12-05). Pending: merge PR #1; optional branch ruleset requiring both checks |
| 3 | Dockerfiles (sidecar + Next.js multi-stage standalone) + `.dockerignore` + `docker-compose.yml` | ⬜ |
| 4 | GitHub Actions: main workflow (build images → integration tests on them → push to GHCR, tag = git SHA) | ⬜ |
| 5 | "Deploy": pull from GHCR and run locally (stand-in for the dead server) | ⬜ |
| 6 | Kubernetes locally (kind/k3d): Deployments, Services, Secrets, Ingress, CronJobs, probes; later Argo CD | ⬜ |

## The target pipeline (agreed)

```
PR opened ─► ruff + eslint + tsc + pytest (unit)                    must pass to merge
   ↓ merge
main ─────► docker build ─► integration tests against those images (compose up inside the CI runner)
        ─► push to GHCR, tagged with the commit SHA (+ latest)
        ─► deploy: target pulls images, starts them, checks /health; roll back = previous SHA tag
```

Decisions:
- **Single-server deploy = CI SSHes in and runs `docker compose pull && up -d`** (push model). Watchtower
  (polling) and a webhook listener were considered and rejected for a single box.
- **Kubernetes deploy = GitOps with Argo CD** (pull model) when we get to step 6.
- **Dependencies are baked into images at build time.** Servers never `pip install` / `npm install`.
- **Supabase stays managed** (not containerized). Local Supabase (`supabase start`, itself Docker) is an
  option if the hosted project is gone.

## How to run step 1 locally

```bash
cd crawl4ai-service
uv venv --python 3.11 .venv-test                     # or: python3.11 -m venv .venv-test
uv pip install --python .venv-test/bin/python -r requirements-dev.txt
.venv-test/bin/ruff check .
.venv-test/bin/pytest
```

What step 1 added:
- `crawl4ai-service/pyproject.toml`: ruff + pytest config only (not packaging). Explicit ruff rule set
  `E4,E7,E9,F,I,B` because ruff 0.17's defaults are much broader and would change under upgrades.
  `scripts/` (one-off probes) excluded from lint.
- `crawl4ai-service/requirements-dev.txt`: pinned bs4, lxml, pytest, ruff. Lightweight on purpose; the
  unit tests don't need crawl4ai/Chromium.
- `crawl4ai-service/tests/`: 48 tests on URL builders, price/title parsers, Grailed + eBay grid
  extractors (hand-built HTML matching the documented card anatomy), and a **TS↔Python parity test**
  (`NATIVE_PLATFORMS` in `lib/types.ts` must be a subset of `SEARCH_PAGE_PLATFORMS`).
- Lint fixes (no behavior change): malformed `# noqa: X: reason` comments, one import reorder, one
  unused import. `beautifulsoup4` + `lxml` added to `requirements.txt` (imported directly, were only
  transitive via crawl4ai).

What step 2 added:
- `.github/workflows/ci.yml`: two parallel jobs on every PR + push to `main`. **sidecar** (Python 3.11,
  pip cache, `ruff check --output-format=github`, `pytest`) and **web** (Node 22, npm cache,
  `PUPPETEER_SKIP_DOWNLOAD`, `npm ci`, `eslint .`, `tsc --noEmit`). `permissions: contents: read`,
  concurrency cancels superseded runs. Actions pinned to major `@v7` (latest as of 2026-12-05).
- ESLint was **never clean** (23 errors). Baseline: ignored `docs/**` + `archive/**` (marketing CJS
  scripts), escaped 4 apostrophes in JSX, and downgraded 3 React Compiler rules to `warn` (see findings).
- `tsc --noEmit` passes on a clean checkout without `next-env.d.ts`.
- actionlint wasn't run (tool download blocked); YAML structure verified by parsing.

## Findings to handle in later steps

| Finding | Matters for | Where |
|---|---|---|
| Sidecar URL read under **two env var names**: `CRAWL4AI_URL` (most) vs `SIDECAR_URL` (`app/api/health/route.ts`). Both default to `localhost:8000`, wrong inside a container | Step 3 | unify on `CRAWL4AI_URL` |
| `NEXT_PUBLIC_*` vars are inlined at **build** time → must be Docker build args, not runtime env | Step 3 | Next.js Dockerfile |
| `puppeteer` is a prod dependency but only `docs/marketing/export-slides.js` uses it; its postinstall downloads Chrome → bloats the image | Step 3 | move to devDependencies or `PUPPETEER_SKIP_DOWNLOAD=1` |
| Chromium needs larger `/dev/shm` and a memory limit (prod OOM 2026-08-29) | Steps 3, 6 | `shm_size` / emptyDir `medium: Memory` |
| Sentry build plugin needs an auth token at build time | Steps 3, 4 | build secret, optional |
| `docs/marketing/` has a 324 MB zip; `.env` must never enter an image | Step 3 | `.dockerignore` |
| Runtime `requirements.txt` is unpinned (`>=`) → non-reproducible builds | Step 3 | generate a lock (e.g. `uv pip compile`) when building the image |
| Sidecar holds in-memory state (TTL caches, render semaphore, browser pool) → replicas don't share limits | Step 6 | keep 1 replica or move limits/caches out |
| `/api/health` requires a token → need an open liveness/readiness endpoint | Steps 3, 6 | new route (needs explicit OK: CLAUDE.md protects `/api/`) |
| Host crontabs (alerts, compare refresh, smoke auto-heal) → k8s `CronJob`s + liveness probe; the heartbeat file in `/run/` won't work across containers | Step 6 | |
| ESLint debt: 16 warnings remain, all needing browser verification: 13 React Compiler rules (set to `warn` in `eslint.config.mjs`), 1 `exhaustive-deps` (`PriceSummary.tsx`), 2 `no-img-element` (`Footer.tsx`). Unused-var warnings were cleared 2026-12-05 (dead `SearchHistoryDropdown.tsx` deleted, `^_` ignore pattern added) | Optional | fix with browser verification, then flip rules back to `error` |
| `ruff format` would reformat 10 files; deferred to keep the diff readable | Optional | separate commit if wanted |
| Known bug (xfail test): eBay `"€12,50"` parses as 1250.0 | Not DevOps | `_ebay_parse_price` |
| Docker is **not installed** on the owner's Mac | Step 3 | install Docker Desktop or OrbStack first |

## Session log

- **2026-12-05**: Overview + concepts (images vs containers, multi-stage/standalone, layer caching,
  compose, CI vs CD, push vs pull deploys, what k8s is). Created branch `devops/ci-docker`. Completed
  step 1 (above). Wrote step 2 workflow; ESLint baselined to 0 errors, unused-var warnings cleared. CI green on PR #1; owner merging. Decided to keep the `push: main` trigger (re-tests the merged result; step 4 builds on it).
