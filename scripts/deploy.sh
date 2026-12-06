#!/usr/bin/env bash
# Deploy one commit's images from GHCR, smoke-test them, roll back if they fail.
# This is what CI would run over SSH on a real server (step 5 of docs/DEVOPS_PLAN.md).
#
#   scripts/deploy.sh <git sha>
#
# 1. pull ghcr.io/kevinguii/crawli-{web,sidecar}:<sha>
# 2. docker compose up -d --wait   (runtime secrets from .env)
# 3. scripts/docker-smoke-test.sh
# 4. pass → record <sha> in .deploy/current_sha
#    fail → redeploy the SHA in .deploy/current_sha (the last good one)
set -euo pipefail

NEW_TAG="${1:?usage: scripts/deploy.sh <git sha>}"
# Tags only allow these characters; also stops anything odd reaching the shell or compose.
[[ "$NEW_TAG" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "invalid tag: $NEW_TAG" >&2; exit 1; }

cd "$(dirname "$0")/.." # repo root: compose file, .env and .deploy/ live here

# Every `docker compose` below (including the ones inside the smoke test) uses the deploy file.
export COMPOSE_FILE=docker-compose.deploy.yml
STATE_DIR=.deploy
STATE_FILE="$STATE_DIR/current_sha" # last SHA that passed the smoke test (gitignored)

[[ -f .env ]] || { echo ".env missing: the deploy needs the runtime secrets" >&2; exit 1; }

# The smoke test calls /api/health with this token; it must match what the web container reads.
# Read just this one line rather than `source .env` (which would execute it as shell code).
if [[ -z "${INTERNAL_API_TOKEN:-}" ]]; then
  INTERNAL_API_TOKEN="$(grep -E '^INTERNAL_API_TOKEN=' .env | tail -n1 | cut -d= -f2- | tr -d '"'"'"'')"
fi
[[ -n "$INTERNAL_API_TOKEN" ]] || { echo "INTERNAL_API_TOKEN not set in .env" >&2; exit 1; }
export INTERNAL_API_TOKEN

PREV_TAG="$(cat "$STATE_FILE" 2>/dev/null || true)"

# Pull, start, smoke-test one tag. Returns non-zero at the first failing step.
deploy() {
  export TAG="$1"
  echo "══ pull $TAG"
  docker compose pull || return 1
  echo "══ up $TAG"
  # --wait: block until every container is running and its HEALTHCHECK passes.
  docker compose up -d --wait --wait-timeout 180 || return 1
  echo "══ smoke test $TAG"
  scripts/docker-smoke-test.sh || return 1
}

echo "deploying $NEW_TAG (currently deployed: ${PREV_TAG:-nothing})"

if deploy "$NEW_TAG"; then
  mkdir -p "$STATE_DIR"
  echo "$NEW_TAG" > "$STATE_FILE"
  echo "✅ deployed $NEW_TAG"
  exit 0
fi

echo "❌ deploy of $NEW_TAG failed" >&2

if [[ -z "$PREV_TAG" ]]; then
  echo "no previous deploy recorded in $STATE_FILE, nothing to roll back to" >&2
  exit 1
fi
if [[ "$PREV_TAG" == "$NEW_TAG" ]]; then
  echo "failed tag is the recorded one; not rolling back to itself" >&2
  exit 1
fi

echo "↩  rolling back to $PREV_TAG" >&2
if deploy "$PREV_TAG"; then
  echo "↩  rolled back to $PREV_TAG (healthy). $NEW_TAG is NOT deployed." >&2
  exit 1 # the requested deploy still failed; CI must show red
fi

echo "🔥 rollback to $PREV_TAG ALSO failed: stack is down or unhealthy, fix by hand" >&2
docker compose ps >&2 || true
exit 2
