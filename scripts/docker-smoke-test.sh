#!/usr/bin/env bash
# Smoke test for the running docker compose stack (web + sidecar).
# Used by .github/workflows/images.yml (step 4) and for local/deploy checks (step 5).
#
#   docker compose up -d --wait
#   INTERNAL_API_TOKEN=... scripts/docker-smoke-test.sh
#
# Checks only that things are up and wired together. No live scraping:
# marketplaces block datacenter IPs and change markup, so it would be flaky.
set -euo pipefail # exit on any error, unset variable, or failure inside a pipe

TOKEN="${INTERNAL_API_TOKEN:?set INTERNAL_API_TOKEN (must match the web container env)}"
WEB_URL="${WEB_URL:-http://localhost:3000}"

echo "── 1/3 sidecar /health (Chromium pool up)"
# The sidecar isn't published to the host, so run the check inside its container.
docker compose exec -T sidecar python -c '
import json, sys, urllib.request
d = json.load(urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=10))
print(d)
ok = d["crawler_alive"] and d["pool_alive"] == d["pool_size"]
sys.exit(0 if ok else "sidecar unhealthy")
'

echo "── 2/3 web /robots.txt (Next.js server up)"
# -f: fail on HTTP >= 400. -sS: quiet, but still print errors.
curl -fsS "$WEB_URL/robots.txt" | head -n 3

echo "── 3/3 web → sidecar (/api/health over the compose network)"
curl -sS "$WEB_URL/api/health?token=$TOKEN" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(d)
sys.exit(0 if d.get("status") == "healthy" else "/api/health not healthy (JSON above)")
'

echo "── smoke test passed"
