# DevOps learning program: Docker → CI/CD → Kubernetes

**Read this first in any session about Docker, CI, GitHub Actions, tests, ruff, or Kubernetes.**
Update the status board and session log at the end of every session.

## Why this exists

The owner is learning Docker and Kubernetes by productionizing Crawli as an exercise, after the project
was archived (2026-09-15). The production server (Hetzner, `5.78.187.97`) is **shut down**, so "deploy"
means pushing images to a registry and pulling/running them locally (Mac) or into a local k8s cluster.

Working style: one step at a time, explain the concepts as we go, and keep answers direct.
One branch + PR per step, cut from `main` (steps 1–2: `devops/ci-docker`, PRs #1–2; step 3: `devops/docker`, PR #3; step 4: `devops/ci-images`, PR #5; step 5: `devops/deploy-local`). Never commit to `main` directly; the owner commits, pushes and merges.

## Status board

**Program closed 2026-12-06 after step 5.** Pipeline is complete for a single server: PR checks → images built, smoke-tested and pushed to GHCR per SHA → `scripts/deploy.sh <sha>` with rollback.

| # | Step | Status |
|---|---|---|
| 1 | ruff + pytest for the sidecar (`crawl4ai-service/`) | ✅ done 2026-12-05 |
| 2 | GitHub Actions: PR workflow (ruff, pytest, eslint, tsc) — `.github/workflows/ci.yml` | ✅ merged (PRs #1–2). Ruleset `protect-main` on `main`: PR required (0 approvals), both CI checks required, no force-push/delete |
| 3 | Dockerfiles (sidecar + Next.js multi-stage standalone) + `.dockerignore` + `docker-compose.yml` | ✅ merged (PR #3; ThredUp/patchright fix in PR #4) |
| 4 | GitHub Actions: main workflow (build images → integration tests on them → push to GHCR, tag = git SHA) | ✅ merged (PR #5). First `main` run green in 10 min; both GHCR packages public. Still **exercise mode** (dummy Supabase values, see "Before real prod") |
| 5 | "Deploy": pull from GHCR and run locally (stand-in for the dead server) | ✅ merged (PR #6). Deploy + rollback verified locally |
| 6 | Kubernetes locally (kind/k3d): Deployments, Services, Secrets, Ingress, CronJobs, probes; later Argo CD | ⏭ skipped 2026-12-06 (owner decision): one app + one sidecar on one box is a Compose-sized system. Pick up here only to learn k8s; the step-6 rows under Findings are the starting list |
| — | Follow-on (2026-12-22, interview sprint): LLM eval gate `.github/workflows/evals.yml`, see `evals/README.md` | ✅ PR #9 (`evals/harness`). First GitHub run green (93.8%, must-pass 5/5, matches local). Secret `EVAL_LLM_API_KEY` (OpenRouter), `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY`; variables `EVAL_MODEL`, `LANGFUSE_BASE_URL`. "Evals (golden set)" added to `protect-main` required checks 2026-12-22; skipped (= passing) on PRs that don't touch LLM-facing files |

## The target pipeline (agreed)

```
PR opened ─► ruff + eslint + tsc + pytest (unit + endpoint)         must pass to merge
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
- **Added 2026-12-06 (after close):** `tests/test_endpoints.py`, 7 endpoint tests that send real HTTP
  requests through FastAPI's `TestClient` to `/health`, `/scrape-search` and `/expand-query`.
  `mocker.patch` stands in for the outside services: the Playwright render (`_arun_with_retry`), the
  Firecrawl fallback and the LLM call (`litellm`, injected via `sys.modules` because it's imported
  inside the route). Covers the happy path, the cache, a 403 → Firecrawl fallback, the dead-driver 503,
  and an LLM outage. `TestClient(app)` is deliberately **not** used as a context manager, so the lifespan
  that launches Chromium never runs. This added `fastapi`, `pydantic`, `cachetools`, `python-dotenv`
  (versions from `requirements.lock`), `httpx2` (TestClient transport; Starlette deprecated plain
  `httpx`) and `pytest-mock` to `requirements-dev.txt`. Suite is now 64 passed + 1 xfail.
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

## How step 4 works

`.github/workflows/images.yml`, separate from `ci.yml` (different triggers/permissions, much slower).

| Event | What runs |
|---|---|
| PR | Both images built on **amd64** (`ubuntu-24.04`) and **arm64** (`ubuntu-24.04-arm`). No load, no push. Reads the layer cache, never writes it |
| push to `main` | Same builds, `load`ed into the runner's Docker → `docker compose up -d --no-build --wait` → `scripts/docker-smoke-test.sh` → `docker push` `:<sha>-<arch>` → `publish` job joins both arches into multi-arch `:<sha>` and `:latest` with `docker buildx imagetools create` |

Images: `ghcr.io/kevinguii/crawli-web`, `ghcr.io/kevinguii/crawli-sidecar`. Tag = full commit SHA (rollback = run the previous SHA).

**Architecture decision: native runners, one per arch, no QEMU.** The repo is public, so `ubuntu-24.04-arm` is free.
QEMU would emulate arm64 on an amd64 runner: often 5–10× slower for the 4 GB sidecar. amd64-only would make the Mac
(arm64) run it under Rosetta in step 5: slower Chromium, and the arm64 image would never be tested. Native runners give
two real builds and two real smoke tests in parallel. Cost: per-arch tags (`<sha>-amd64`, `<sha>-arm64`) stay in GHCR
next to the merged ones.

**Exercise mode (current): no secret or variables are set.** Each missing input falls back to a dummy value
(`ci_dummy_service_role_key`, `https://ci-placeholder.invalid`, `ci_dummy_anon_key`; `NEXT_PUBLIC_SITE_URL` →
`https://thecrawli.com`) and the run shows a yellow warning instead of failing. `.invalid` is a TLD reserved to never
resolve, so DB calls fail fast, same as the paused project. Verified locally 2026-12-05: build passes (172/172 pages),
smoke test passes, `/blog` 200. The images run, but with no database.

### Before real prod

Do all of these before anything real runs these images:
1. Set the inputs (Settings → Secrets and variables → Actions, or `gh`):
   ```bash
   gh secret set SUPABASE_SERVICE_ROLE_KEY            # paste the value from .env when prompted
   grep -E '^NEXT_PUBLIC_(SITE_URL|SUPABASE_URL|SUPABASE_ANON_KEY|TURNSTILE_SITE_KEY|GA_ID|GSC_VERIFICATION|SENTRY_DSN)=' .env > /tmp/pub.env
   gh variable set -f /tmp/pub.env && rm /tmp/pub.env  # only public NEXT_PUBLIC_* values become plain variables
   ```
   Never `gh variable set -f .env`: that would publish every secret in `.env` as a plain-text variable.
2. In `images.yml` "Check build inputs": change `::warning::` to `::error::` and add `exit 1`, so a keyless image can
   never be built and pushed again.
3. Remove the `|| 'ci_dummy_…'` / `|| 'https://ci-placeholder.invalid'` fallbacks (belt and braces with 2).
4. Rebuild: images already in GHCR were built with dummy values (`NEXT_PUBLIC_*` is baked into the JS) and must not be
   used. Restore the Supabase project first, or the build still pre-renders pages without data.
5. Runtime secrets (Stripe, Resend, OpenAI, Firecrawl, real `INTERNAL_API_TOKEN`…) are separate: they come from the
   server's `.env` / k8s Secret at `docker run` time, never from CI. Step 5 handles that.

After the first `main` run: GHCR packages are **private** by default. For step 5 either `docker login ghcr.io` with a
PAT (`read:packages`) or make both packages public (package page → Package settings → Change visibility).
Optionally add `Image (amd64)` and `Image (arm64)` to the `protect-main` required checks.

Smoke test (`scripts/docker-smoke-test.sh`, also usable locally / in step 5 against a running compose stack):
1. sidecar `/health` via `docker compose exec` (sidecar isn't published): `crawler_alive` and `pool_alive == pool_size`
2. web `/robots.txt` (Next.js up, no DB)
3. web `/api/health?token=…` (web → sidecar over the compose network) = `healthy`. CI token is a dummy
   (`ci-smoke-test-token`), written to `.env` so compose's `env_file` passes it to the web container.

Verified locally 2026-12-05 (arm64, the same path the arm64 job takes): copy of the tree **without `.env`**, both images
built with only the CI inputs, `compose up --wait` healthy in 12 s, smoke test passes; wrong token fails it.
Not verified: the real GitHub run (needs the merge), runner disk space with the 4 GB sidecar (if it runs out, add a
"free disk space" step), cache size under the 10 GB repo limit.

## How step 5 works

Stand-in for "CI SSHes into the server and deploys". The Mac plays the server.

```bash
scripts/deploy.sh <git sha>        # e.g. $(git rev-parse origin/main), once its Images run has finished
cat .deploy/current_sha            # last SHA that passed the smoke test
docker compose -f docker-compose.deploy.yml down   # stop (TAG must be set: TAG=x works for down/ps)
```

- `docker-compose.deploy.yml`: same services and runtime settings as `docker-compose.yml`, but
  `image: ghcr.io/kevinguii/crawli-{web,sidecar}:${TAG}` and no `build:`. `.env` is `required: true` (runtime
  secrets). Own compose project `crawli-deploy`, so it never replaces the dev stack's containers; both publish port
  3000, so `docker compose down` the dev stack first.
- `scripts/deploy.sh <sha>`: `docker compose pull` → `up -d --wait --wait-timeout 180` → `scripts/docker-smoke-test.sh`
  (exports `COMPOSE_FILE` so the smoke test's `docker compose exec` hits the deploy stack; token read from `.env`
  with `grep`, not `source`). Pass: writes the SHA to `.deploy/current_sha` (gitignored). Fail: redeploys the SHA in
  that file. Exit codes: 0 deployed, 1 failed (rolled back, or nothing to roll back to), 2 rollback also failed.
- On a real server, CI would run exactly this: `ssh deploy@host 'cd /srv/crawli && scripts/deploy.sh $GITHUB_SHA'`.
- No `docker login`: both GHCR packages are public (verified: `docker manifest inspect` works anonymously).

Verified 2026-12-06 on the Mac (arm64):
1. `scripts/deploy.sh 9cb0750…` (PR #5 merge): pulled both images, healthy, smoke test passed, 87 s cold.
2. `scripts/deploy.sh deadbeefdoesnotexist`: pull fails (`not found`) → rolled back to `9cb0750…` → smoke passed,
   exit 1. Running containers kept their original `CREATED` time: a failed pull never stops the old version.
3. `docker image ls`: `ghcr.io/kevinguii/crawli-{web,sidecar}:9cb0750…` with different IDs from the local
   `crawli-*:latest` builds; `Architecture` = arm64 and the `org.opencontainers.image.revision` label = the SHA.

**Not exercised:** an image that pulls and starts but fails the smoke test (containers replaced, then swapped back).
Making one needs a push to GHCR, and CI's own smoke test blocks broken images from being pushed. The code path is
the same `deploy` function, so the risk is small.

**Limits of this rollback** (worth knowing before step 6): it only rolls back **images**. `.env` is shared, so a bad
secret breaks the rollback too (exit 2). Database migrations aren't rolled back either: they must stay
backward-compatible with the previous SHA. And there is downtime during `up` (containers are replaced in place);
zero-downtime needs two copies behind a proxy, which Kubernetes Deployments do for you.

## Findings to handle in later steps

| Finding | Matters for | Where |
|---|---|---|
| ✅ Sidecar URL env var unified on `CRAWL4AI_URL` (`app/api/health/route.ts` read `SIDECAR_URL`) | Step 3 | done; compose sets `http://sidecar:8000` |
| ✅ `NEXT_PUBLIC_*` inlined at build time → 7 `ARG`s in the Dockerfile, passed from `.env` by compose `build.args` | Steps 3–4 | done; CI passes them from repo variables (`vars.*`) |
| ✅ puppeteer Chrome download: `PUPPETEER_SKIP_DOWNLOAD=true` in the deps stage. Left in `dependencies`; standalone tracing keeps it out of the runtime image anyway | Step 3 | done |
| ✅ Chromium `/dev/shm` + memory: compose `shm_size: 1gb`, `mem_limit: 3g`, `init: true` | Step 3 (k8s: step 6) | k8s: emptyDir `medium: Memory` + resource limits |
| Sentry auth token: optional BuildKit secret `sentry_auth_token` in the Dockerfile; neither compose nor CI passes it. **Skipped in step 4**: project archived, no one reads Sentry. To enable: repo secret `SENTRY_AUTH_TOKEN` + `sentry_auth_token=SENTRY_AUTH_TOKEN` under `secret-envs` | Optional | |
| ✅ `.dockerignore` (root + sidecar) excludes `.env*` (incl. `.env.sentry-build-plugin`), `docs/`, `node_modules`, `.git`, venvs | Step 3 | done |
| ✅ Sidecar deps locked: `requirements.lock` (uv, universal, py3.11) | Step 3 | regenerate after editing `requirements.txt` |
| Sidecar holds in-memory state (TTL caches, render semaphore, browser pool) → replicas don't share limits | Step 6 | keep 1 replica or move limits/caches out |
| `/api/health` requires a token → need an open liveness/readiness endpoint | Steps 3, 6 | new route (needs explicit OK: CLAUDE.md protects `/api/`) |
| Host crontabs (alerts, compare refresh, smoke auto-heal) → k8s `CronJob`s + liveness probe; the heartbeat file in `/run/` won't work across containers | Step 6 | |
| ESLint debt: 16 warnings remain, all needing browser verification: 13 React Compiler rules (set to `warn` in `eslint.config.mjs`), 1 `exhaustive-deps` (`PriceSummary.tsx`), 2 `no-img-element` (`Footer.tsx`). Unused-var warnings were cleared 2026-12-05 (dead `SearchHistoryDropdown.tsx` deleted, `^_` ignore pattern added) | Optional | fix with browser verification, then flip rules back to `error` |
| `ruff format` would reformat 10 files; deferred to keep the diff readable | Optional | separate commit if wanted |
| **`next build` needs `SUPABASE_SERVICE_ROLE_KEY`**: `/blog/[slug]` and `/compare/[slug]` pre-render from Supabase. Passed as BuildKit secret `supabase_service_role_key` (compose reads it from `.env`); never in a layer | ✅ Step 4 | repo secret `SUPABASE_SERVICE_ROLE_KEY` → `secret-envs` in `images.yml` |
| `next build` evaluates every route module: `new Stripe()` and `new FirecrawlClient()` throw without keys at import time. Dockerfile sets `build_placeholder` values on the build command only | Optional | lazy-init the clients in `lib/stripe.ts` / `lib/firecrawl.ts`, then drop the placeholders |
| **Supabase project is paused (status `INACTIVE`, 2026-12-05)**: hostname doesn't resolve, DB pages take ~7 s and render without data, the 172 pages pre-rendered at build have no prices | Steps 3–5 | restore in the Supabase dashboard (owner decision), or local Supabase |
| `lib/gitLastModified.ts` shells out to `git`; the image has no git or `.git`, so sitemap `lastmod` = build time (safe fallback) | Optional | |
| ~~Grailed extractor returns 0 cards (`no UserItem_root cards found`)~~ **Fixed 2026-12-05**: Grailed changed its CSS-Module class format; extractor now class-name independent (see PITFALLS) | Not DevOps | done, 24/24 results on 3 live queries in the container |
| ~~ThredUp returns 0 in the container (`Executable doesn't exist at /ms-playwright/chromium-1248`)~~ **Fixed 2026-12-05**: patchright (ThredUp's undetected browser) pins a different Chromium build than playwright; sidecar Dockerfile now also runs `patchright install chromium` | Step 3 | done, image grew to 4.23 GB |
| StockX + Vinted markup drift fixed 2026-12-05; eBay now behind a JS challenge headless can't clear, so it depends on the Firecrawl fallback (`FIRECRAWL_API_KEY`) | Not DevOps | eBay: owner decision, see PITFALLS |
| Root does double duty (Next.js app + project parent). Owner wants it eventually: move the app into `web/` (own Dockerfile), root keeps compose/README/.github/docs + one folder per service | Later, own PR | touches CI paths, docs, CLAUDE.md file refs |
| Known bug (xfail test): eBay `"€12,50"` parses as 1250.0 | Not DevOps | `_ebay_parse_price` |
| ✅ OrbStack installed 2026-12-05 | Step 3 | done |
| ✅ GHCR packages public (anonymous pull works), so deploys need no registry login | Step 5 | done |
| Fork PRs get no secrets, so `images.yml` fails its input check on them | Only if outside contributors appear | gate the job on `github.event.pull_request.head.repo.full_name == github.repository` |

## Session log

- **2026-12-06 (b)**: Step 5 merged (PR #6). Step 6 skipped, program closed. Cleanup: merged branches deleted, local Docker images/build cache pruned, `node_modules` + `.venv-test` removed again (archive state). Images remain in GHCR (public, exercise-mode builds).
- **2026-12-06**: Step 4 marked merged (PR #5, first `main` run green). Cut `devops/deploy-local`; wrote `docker-compose.deploy.yml` + `scripts/deploy.sh` (shellcheck clean). Deployed `9cb0750` from GHCR, then a nonexistent tag → automatic rollback (see "How step 5 works").
- **2026-12-05 (c)**: Step 3 marked merged. Cut `devops/ci-images`; wrote `images.yml` + `scripts/docker-smoke-test.sh` (see "How step 4 works"). Chose native arm64 runners over QEMU / amd64-only. Simulated the main-branch path locally; actionlint (Docker image) clean on both workflows. Sentry token left out. Owner chose exercise mode (no secret/variables): switched the input check to a warning + dummy fallbacks, verified the dummy build + smoke test locally, wrote "Before real prod". OrbStack stopped mid-build once (socket gone); `orb start` fixed it.
- **2026-12-05 (b)**: Owner installed OrbStack, created ruleset `protect-main`. Cut `devops/docker`; wrote both Dockerfiles, `.dockerignore`s, compose, `requirements.lock`; built and ran the stack (see step 3 above). Found the Supabase project paused.
- **2026-12-05**: Overview + concepts (images vs containers, multi-stage/standalone, layer caching,
  compose, CI vs CD, push vs pull deploys, what k8s is). Created branch `devops/ci-docker`. Completed
  step 1 (above). Wrote step 2 workflow; ESLint baselined to 0 errors, unused-var warnings cleared. CI green on PR #1; owner merging. Decided to keep the `push: main` trigger (re-tests the merged result; step 4 builds on it).
