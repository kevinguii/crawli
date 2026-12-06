# syntax=docker/dockerfile:1
# Next.js app image, multi-stage: deps → build → small runtime image.
# Build:  docker compose build web    (passes the NEXT_PUBLIC_* args from .env)
# Only the last stage becomes the image; the first two are thrown away.

# Node 22 = same as CI. bookworm-slim (glibc) rather than alpine (musl), so
# native packages like sharp and lightningcss use their standard builds.
ARG NODE_IMAGE=node:22-bookworm-slim

# ── Stage 1: install dependencies ────────────────────────────────────────────
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
# puppeteer is in dependencies but only a marketing script uses it; without
# this its install script downloads ~150 MB of Chrome we never use.
ENV PUPPETEER_SKIP_DOWNLOAD=true
# Copy only the manifests: this layer (and the slow npm ci) stays cached until
# package.json or package-lock.json changes.
COPY package.json package-lock.json ./
# npm ci = exact versions from the lockfile. Includes devDependencies, which the
# build needs (typescript, tailwind). They don't reach the final image.
RUN npm ci --no-audit --no-fund

# ── Stage 2: build ───────────────────────────────────────────────────────────
FROM ${NODE_IMAGE} AS builder
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1

# NEXT_PUBLIC_* values are pasted into the JavaScript at BUILD time, so they
# must exist now; setting them when the container starts does nothing.
# ARG = a build-time variable (`--build-arg` / compose `build.args`).
# ENV copies it into the environment `next build` sees. They're public (shipped
# to every browser), so being visible in this build stage is fine. Never pass a
# secret as an ARG: it's stored in the image history.
ARG NEXT_PUBLIC_SITE_URL
ARG NEXT_PUBLIC_SUPABASE_URL
ARG NEXT_PUBLIC_SUPABASE_ANON_KEY
ARG NEXT_PUBLIC_TURNSTILE_SITE_KEY
ARG NEXT_PUBLIC_GA_ID
ARG NEXT_PUBLIC_GSC_VERIFICATION
ARG NEXT_PUBLIC_SENTRY_DSN
ENV NEXT_PUBLIC_SITE_URL=$NEXT_PUBLIC_SITE_URL \
    NEXT_PUBLIC_SUPABASE_URL=$NEXT_PUBLIC_SUPABASE_URL \
    NEXT_PUBLIC_SUPABASE_ANON_KEY=$NEXT_PUBLIC_SUPABASE_ANON_KEY \
    NEXT_PUBLIC_TURNSTILE_SITE_KEY=$NEXT_PUBLIC_TURNSTILE_SITE_KEY \
    NEXT_PUBLIC_GA_ID=$NEXT_PUBLIC_GA_ID \
    NEXT_PUBLIC_GSC_VERIFICATION=$NEXT_PUBLIC_GSC_VERIFICATION \
    NEXT_PUBLIC_SENTRY_DSN=$NEXT_PUBLIC_SENTRY_DSN

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Secrets the build needs, as BuildKit secret mounts: each is visible to this
# one RUN command only and is never written into a layer or the image history
# (unlike ARG/ENV). docker-compose.yml passes them from .env.
#   supabase_service_role_key (REQUIRED): `next build` pre-renders /blog and
#     /compare pages, which read price data from Supabase.
#   sentry_auth_token (optional): uploads source maps; skipped if absent.
#
# Placeholder keys: `next build` loads every route module, and two SDK clients
# are created at module load and throw with no key: `new Stripe()` in
# lib/stripe.ts and `new FirecrawlClient()` in lib/firecrawl.ts. Setting them on
# this one command keeps them out of the final image; the real keys come from
# the runtime env when the server starts.
RUN --mount=type=secret,id=supabase_service_role_key,env=SUPABASE_SERVICE_ROLE_KEY,required=true \
    --mount=type=secret,id=sentry_auth_token,env=SENTRY_AUTH_TOKEN \
    STRIPE_SECRET_KEY=build_placeholder \
    FIRECRAWL_API_KEY=build_placeholder \
    npm run build

# ── Stage 3: runtime ─────────────────────────────────────────────────────────
FROM ${NODE_IMAGE} AS runner
WORKDIR /app
# HOSTNAME=0.0.0.0: listen on every interface, not just inside the container.
# Docker sets HOSTNAME to the container ID by default, so override it.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# The official node image already has an unprivileged `node` user (uid 1000).
# standalone/ = server.js + the traced subset of node_modules.
COPY --from=builder --chown=node:node /app/.next/standalone ./
# standalone leaves out static assets (normally served by a CDN), so copy them.
COPY --from=builder --chown=node:node /app/.next/static ./.next/static
COPY --from=builder --chown=node:node /app/public ./public
# lib/blog.ts reads content/blog/*.md from disk at request time.
COPY --from=builder --chown=node:node /app/content ./content

USER node
EXPOSE 3000

# robots.txt is a cheap route with no database or sidecar call, so it only
# tests "is the Node server up". No curl in slim images; use node's fetch.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD node -e "fetch('http://127.0.0.1:3000/robots.txt').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "server.js"]
