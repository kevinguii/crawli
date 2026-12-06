# DevOps learning program: Docker → CI/CD → Kubernetes

**Read this first in any session about Docker, CI, GitHub Actions, tests, ruff, or Kubernetes.**
Update the status board and session log at the end of every session.

## Why this exists

The owner is learning Docker and Kubernetes by productionizing Crawli as an exercise, after the project
was archived (2026-09-15). The production server (Hetzner, `5.78.187.97`) is **shut down**, so "deploy"
means pushing images to a registry and pulling/running them locally (Mac) or into a local k8s cluster.

Working style: one step at a time, explain the concepts as we go, and keep answers direct.
One branch + PR per step, cut from `main` (steps 1–2: `devops/ci-docker`, PRs #1–2; step 3: `devops/docker`). Never commit to `main` directly; the owner commits, pushes and merges.

## Status board

| # | Step | Status |
|---|---|---|
| 1 | ruff + pytest for the sidecar (`crawl4ai-service/`) | ✅ done 2026-12-05 |
| 2 | GitHub Actions: PR workflow (ruff, pytest, eslint, tsc) — `.github/workflows/ci.yml` | ✅ merged (PRs #1–2). Ruleset `protect-main` on `main`: PR required (0 approvals), both CI checks required, no force-push/delete |
| 3 | Dockerfiles (sidecar + Next.js multi-stage standalone) + `.dockerignore` + `docker-compose.yml` | 🟨 built + verified locally 2026-12-05 on `devops/docker`; owner to commit/PR |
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

## How to run step 3 locally

Needs OrbStack (installed 2026-12-05; provides the `docker` CLI + engine) and the root `.env`.

```bash
docker compose up --build        # builds both images, starts sidecar, then web once sidecar is healthy
open http://localhost:3000
docker compose down              # stop + remove containers and the network
```

What step 3 added:
- `crawl4ai-service/Dockerfile`: `python:3.11-slim-bookworm` + `playwright install --with-deps chromium`
  (plus `libatomic1`, which Playwright's bundled Node needs on slim Debian). Non-root `app` user,
  `HEALTHCHECK` on `/health`, uvicorn on `0.0.0.0:8000`. Image 3.2 GB: ~700 MB Chromium (full +
  headless shell), ~1 GB Chromium system libs, 1.1 GB Python packages (litellm 247 MB). Normal for a
  browser image. **Not** the official Playwright image: its current tags are Ubuntu noble = Python 3.12,
  and prod/CI are 3.11.
- `crawl4ai-service/requirements.lock`: `uv pip compile --universal --python-version 3.11`. 386 lines.
  `requirements.txt` now holds `crawl4ai>=0.8,<0.9` (0.8.9; code targets 0.8.x, 0.9.x exists) and
  `playwright==1.65.3`.
- Root `Dockerfile`: 3 stages (deps → builder → runner) on `node:22-bookworm-slim`. `output: "standalone"`
  in `next.config.ts`. Runner copies standalone + `.next/static` + `public` + `content/` (blog markdown is
  read from disk at request time). Runs as `node`. Image 448 MB, traced `node_modules` 55 MB.
- `docker-compose.yml`: `sidecar` (shm_size 1gb, mem_limit 3g, `init: true`, not published to the host)
  and `web` (port 3000, `CRAWL4AI_URL=http://sidecar:8000`, `depends_on: service_healthy`). Both use
  `.env` via `env_file` with `required: false`, so CI can run without it.
- Verified: both containers healthy; `/api/health` through web reports the sidecar healthy; Depop +
  Vinted searches return listings from inside the sidecar container; no service key or placeholder string
  anywhere in the web image filesystem (`docker export | grep`).

## Findings to handle in later steps

| Finding | Matters for | Where |
|---|---|---|
| ✅ Sidecar URL env var unified on `CRAWL4AI_URL` (`app/api/health/route.ts` read `SIDECAR_URL`) | Step 3 | done; compose sets `http://sidecar:8000` |
| ✅ `NEXT_PUBLIC_*` inlined at build time → 7 `ARG`s in the Dockerfile, passed from `.env` by compose `build.args` | Step 3 (CI: step 4) | done |
| ✅ puppeteer Chrome download: `PUPPETEER_SKIP_DOWNLOAD=true` in the deps stage. Left in `dependencies`; standalone tracing keeps it out of the runtime image anyway | Step 3 | done |
| ✅ Chromium `/dev/shm` + memory: compose `shm_size: 1gb`, `mem_limit: 3g`, `init: true` | Step 3 (k8s: step 6) | k8s: emptyDir `medium: Memory` + resource limits |
| Sentry auth token: optional BuildKit secret `sentry_auth_token` in the Dockerfile; compose doesn't pass it | Step 4 | add if source maps are wanted |
| ✅ `.dockerignore` (root + sidecar) excludes `.env*` (incl. `.env.sentry-build-plugin`), `docs/`, `node_modules`, `.git`, venvs | Step 3 | done |
| ✅ Sidecar deps locked: `requirements.lock` (uv, universal, py3.11) | Step 3 | regenerate after editing `requirements.txt` |
| Sidecar holds in-memory state (TTL caches, render semaphore, browser pool) → replicas don't share limits | Step 6 | keep 1 replica or move limits/caches out |
| `/api/health` requires a token → need an open liveness/readiness endpoint | Steps 3, 6 | new route (needs explicit OK: CLAUDE.md protects `/api/`) |
| Host crontabs (alerts, compare refresh, smoke auto-heal) → k8s `CronJob`s + liveness probe; the heartbeat file in `/run/` won't work across containers | Step 6 | |
| ESLint debt: 16 warnings remain, all needing browser verification: 13 React Compiler rules (set to `warn` in `eslint.config.mjs`), 1 `exhaustive-deps` (`PriceSummary.tsx`), 2 `no-img-element` (`Footer.tsx`). Unused-var warnings were cleared 2026-12-05 (dead `SearchHistoryDropdown.tsx` deleted, `^_` ignore pattern added) | Optional | fix with browser verification, then flip rules back to `error` |
| `ruff format` would reformat 10 files; deferred to keep the diff readable | Optional | separate commit if wanted |
| **`next build` needs `SUPABASE_SERVICE_ROLE_KEY`**: `/blog/[slug]` and `/compare/[slug]` pre-render from Supabase. Passed as BuildKit secret `supabase_service_role_key` (compose reads it from `.env`); never in a layer | Step 4 | CI needs it as a GitHub Actions secret |
| `next build` evaluates every route module: `new Stripe()` and `new FirecrawlClient()` throw without keys at import time. Dockerfile sets `build_placeholder` values on the build command only | Optional | lazy-init the clients in `lib/stripe.ts` / `lib/firecrawl.ts`, then drop the placeholders |
| **Supabase project is paused (status `INACTIVE`, 2026-12-05)**: hostname doesn't resolve, DB pages take ~7 s and render without data, the 172 pages pre-rendered at build have no prices | Steps 3–5 | restore in the Supabase dashboard (owner decision), or local Supabase |
| `lib/gitLastModified.ts` shells out to `git`; the image has no git or `.git`, so sitemap `lastmod` = build time (safe fallback) | Optional | |
| ~~Grailed extractor returns 0 cards (`no UserItem_root cards found`)~~ **Fixed 2026-12-05**: Grailed changed its CSS-Module class format; extractor now class-name independent (see PITFALLS) | Not DevOps | done, 24/24 results on 3 live queries in the container |
| ~~ThredUp returns 0 in the container (`Executable doesn't exist at /ms-playwright/chromium-1248`)~~ **Fixed 2026-12-05**: patchright (ThredUp's undetected browser) pins a different Chromium build than playwright; sidecar Dockerfile now also runs `patchright install chromium` | Step 3 | done, image grew to 4.23 GB |
| StockX + Vinted markup drift fixed 2026-12-05; eBay now behind a JS challenge headless can't clear, so it depends on the Firecrawl fallback (`FIRECRAWL_API_KEY`) | Not DevOps | eBay: owner decision, see PITFALLS |
| Root does double duty (Next.js app + project parent). Owner wants it eventually: move the app into `web/` (own Dockerfile), root keeps compose/README/.github/docs + one folder per service | Later, own PR | touches CI paths, docs, CLAUDE.md file refs |
| Known bug (xfail test): eBay `"€12,50"` parses as 1250.0 | Not DevOps | `_ebay_parse_price` |
| ✅ OrbStack installed 2026-12-05 | Step 3 | done |

## Session log

- **2026-12-05 (b)**: Owner installed OrbStack, created ruleset `protect-main`. Cut `devops/docker`; wrote both Dockerfiles, `.dockerignore`s, compose, `requirements.lock`; built and ran the stack (see step 3 above). Found the Supabase project paused.
- **2026-12-05**: Overview + concepts (images vs containers, multi-stage/standalone, layer caching,
  compose, CI vs CD, push vs pull deploys, what k8s is). Created branch `devops/ci-docker`. Completed
  step 1 (above). Wrote step 2 workflow; ESLint baselined to 0 errors, unused-var warnings cleared. CI green on PR #1; owner merging. Decided to keep the `push: main` trigger (re-tests the merged result; step 4 builds on it).
