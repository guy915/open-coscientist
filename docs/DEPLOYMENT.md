# Deployment (production hosting)

See the [configuration reference](CONFIGURATION.md) for environment controls
and defaults beyond the sample files.

How the deployed services are built and configured. The load-bearing
invariants are also summarised in the [root AGENTS.md](../AGENTS.md)
Production hosting section; keep the two in sync when either changes.

[LAUNCH.md](LAUNCH.md) covers release validation, backup and restore, and
repository publication. The VM's setup lives in
[`deploy/oracle/`](../deploy/oracle/cloud-init.yaml); secrets and the
Cloudflare settings live on the hosts, not in this repository. Read the
intended environment back before relying on any value below.

## Services

| Layer | Platform | URL |
|---|---|---|
| Frontend (Vite/React) | Cloudflare Worker `open-coscientist` | https://open-coscientist.com |
| API (FastAPI) | Oracle Cloud VM, Compose service `api` | https://api.open-coscientist.com |
| MCP server | same VM, Compose service `mcp` | Compose network only, port 8888 |

The frontend uses `wrangler.jsonc`. The API and MCP run with Docker Compose on
one Oracle Cloud Always Free Arm VM (`VM.Standard.A1.Flex`, 2 OCPU, 12 GB,
200 GB boot volume, Ubuntu 24.04, region `eu-amsterdam-1`), with exactly one
API container. [`deploy/oracle/cloud-init.yaml`](../deploy/oracle/cloud-init.yaml)
is the whole host setup: packages, the Compose file, the deploy timer and the
host settings below. A Cloudflare Tunnel (`cloudflared` in the same Compose
project) is the only ingress; the VM publishes no ports and Cloudflare proxies
`api.open-coscientist.com` to the tunnel.

The worker runs embedded in the API process; there is no separate worker
service. The single-writer SQLite store bounds worker width
(`worker_pool_size`, see `app/AGENTS.md`).

## Images

The VM builds both images from the repository's root Dockerfiles
(`Dockerfile.api`, `Dockerfile.mcp`). They install the hash-pinned runtime
closures in [`requirements/`](../requirements/README.md) before installing
local source without dependency resolution, and pin the base image by digest.
Build contexts exclude local secrets, databases, session notes and generated
artifacts; keep those exclusions when adding an image or context.

- **API.** The entrypoint (`scripts/api-entrypoint.sh`) honors an injected
  `PORT` (default 8008) and passes `--timeout-graceful-shutdown 20`
  so open SSE streams cannot hold shutdown until the platform kills the
  process; Compose waits 30 seconds (`stop_grace_period`). With the four
  `LITESTREAM_R2_*` credentials set it runs the API under the backup
  supervisor and Litestream (below); without them it serves directly. The image has a `HEALTHCHECK` on `/health`, installs
  `tesseract-ocr` (image and PDF-figure OCR; uploads fail without it, and the
  test suite fakes the dependency), and defaults `COSCIENTIST_DB_PATH` to
  `/app/data/coscientist.db`, the persistent bind mount. It serves
  `co_scientist.serving:create_app`, which reads the visitor header only
  from peers in `COSCIENTIST_TRUSTED_PROXY_CIDRS`; without that variable, the
  socket peer is the host bucket ([trusted visitor addresses](TRUSTED-PROXY.md)).
- **MCP.** Deliberately ignores `PORT` and pins 8888 on IPv4 (`0.0.0.0`): an
  asyncio listener on `::` is IPv6-only, and the Compose network is IPv4. It
  runs as the unprivileged `coscientist` user.

## Oracle host

Secrets live only on the VM, in `/etc/coscientist/api.env`, `mcp.env` and
`tunnel.env` (`TUNNEL_TOKEN`), mode 600; they never enter this repository.
Compose sets the routing values itself (`MCP_SERVER_URL=http://mcp:8888/mcp`,
`COSCIENTIST_DB_PATH`, the trusted proxy settings) and mounts
`/srv/coscientist/data` at `/app/data`. Reach the VM over SSH with the
owner's key; nothing else listens publicly.

**Deploys.** `coscientist-deploy.timer` runs `/usr/local/bin/coscientist-deploy`
every two minutes. When `origin/main` has moved it resets the checkout, pulls
`cloudflared`, builds both images while the old containers keep serving, then,
if the API image changed, drains the running API through the quiesce barrier
below (from inside the container, at most 15 minutes) and runs
`docker compose up -d`. The builds leave out provenance attestations, so a
merge that changes nothing in an image keeps its ID and restarts nothing. `coscientist-deploy --force` rebuilds without a new
commit. Stop the timer before editing the env files, and drain first when a
change will recreate the API container.

**Host settings** (all in cloud-init): JSON-file logs capped at 3 × 20 MB per
container; Docker `live-restore`, so a Docker package update does not restart
the containers; `vm.swappiness=10` with a 2 GB swap file; journald capped at
200 MB; unattended security upgrades. `oracle-idle-ballast.service` holds
3 GB in `/dev/shm`: Oracle reclaims Always Free instances whose CPU, network
and memory all stay under 20% for seven days, and this keeps memory above that
line. Size it to about a quarter of the VM's memory if the shape changes.

**Free-tier limits.** Oracle's Always Free allowance for Arm VMs is 2 OCPU and
12 GB in total. Oracle disables an account's Arm VMs when they exceed it after
the free trial, and deletes them 30 days later, so do not enlarge the VM
without a paid account. Since the trial ended on 31 December 2026 the VM's
network has measured about 50 Mbit/s in both directions. A full backup
snapshot (about 400 MB) then takes about three minutes to upload.

**Generated programs.** The API container has
`security_opt: writable-cgroups=true` (Docker 28+) and
`COSCIENTIST_CGROUP_ROOT=/sys/fs/cgroup/sandbox`. With the default private
cgroup namespace this makes only the container's own cgroup writable; the
entrypoint moves the API into a leaf (`/app`) and creates the sandbox subtree
with cpu, memory and pids enabled. It grants no capabilities and is not
`privileged`. `docker exec` (healthcheck, drain) lands in the leaf.

**Cloudflare.** The `coscientist` tunnel is locally configured
(`tunnel run --url http://api:8008`). The zone serves TLS 1.2 or newer with
Full (strict) SSL, a cache rule never caches `api.open-coscientist.com`, and a
notification policy emails the owner when the tunnel is degraded or down.
Cloudflare closes a response that sends nothing for 100 seconds; event streams
send a keepalive comment every 15 seconds.

### Releasing a change to the API

Before an API deployment, the deploy script sends
`POST /api/deployment/quiesce` with `X-Logs-Token` and polls the same URL with
GET until `ready: true`. This process-wide barrier
refuses new research mutations and task claims while accepted requests and tasks finish,
including provider streams, accounting and checkpoint persistence. A single
zero-reservation spend snapshot cannot close the race with the next call.
Event streams close without a terminal run status; readiness waits for their
HTTP responses to finish, and reconnecting readers resume from persisted events.
The next process opens deployment admission automatically. For a manual
restart, also pause public admission first with `PUT /api/launch-control`
(`drain: false`), verify the new process's config and health, then reopen it.
Readiness fences research work; routine privacy and backup maintenance drain
separately during shutdown rather than forming part of this barrier.

### Invariants: do not clean these up

**The API container runs as root (`user: "0:0"` in Compose).** Both images
create a non-root `coscientist` user, but the data directory is a root-owned
bind mount over `/app/data` that the image's `chown` cannot reach. An
unprivileged API cannot write SQLite, dies in its lifespan hook before
binding a port, and every deploy fails its healthcheck regardless of content.
Making the API genuinely unprivileged needs a root entrypoint that chowns the
mounted directory and then drops privileges.

**The API runs at exactly one replica.** The store is SQLite in WAL mode with
`synchronous=NORMAL` (`platform/db/__init__.py`). That pairing never corrupts
the database but can lose the last few commits on an OS crash, a trade that
is only sound single-writer. Nothing in the code refuses a second replica,
and a second process writing the same file is unserialized concurrent
writes that WAL locking does not make safe across volume backends. Growing
past one replica is a store migration (Postgres or similar), not a tuning
knob. See [OPERATIONS.md](OPERATIONS.md).

## Frontend

Cloudflare builds from repository root `/`, branch `main`, with
`NODE_VERSION=24.19.0` and `BUN_VERSION=1.3.14`. Set the build command to
`cd app/frontend && bun install --frozen-lockfile && bun run build`
(`tsc`, `vite build`, prerender) and the deploy command to
`npx --yes wrangler@4.79.0 deploy` from the root. The config is
`wrangler.jsonc`, Worker name `open-coscientist`, assets directory
`app/frontend/dist`. Build-time variables (read at build, not
runtime): `VITE_API_BASE_URL=https://api.open-coscientist.com`, and
`VITE_SENTRY_DSN` when error tracking is on (see
[MONITORING.md](MONITORING.md)). Only `VITE_` variables belong on the
frontend host; everything there is compiled into public assets.

- **Cloudflare** (`wrangler.jsonc`): a Worker (`app/frontend/worker.mjs`)
  serves prerendered home, privacy and curated example pages at their clean
  URLs. Chat, run and operations deep links use a private shell with
  `noindex` metadata and headers; unknown pages and missing assets return 404.
  `app/frontend/public/_headers` sets
  the headers below. CI checks the config and runs `worker.test.mjs`.
- Headers: `/assets/*` is cached for a year and immutable; every path sends
  `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin`,
  a `Permissions-Policy` that denies camera, microphone, geolocation and
  payment, and a Content-Security-Policy. `/` and `*.html` are `no-cache`.
  The policy's `connect-src` names the API origin: a new API domain needs a
  `_headers` change as well as `VITE_API_BASE_URL`. Its `frame-ancestors`
  allows frames only on the site itself and on `https://guy915.github.io`
  (the Steel talk's live demo), so there is no `X-Frame-Options` header. An
  embedding page can add `?theme=light` or `?theme=dark` to pick the theme.

## Database replication (optional)

Setting `LITESTREAM_R2_BUCKET`, `LITESTREAM_R2_ENDPOINT`,
`LITESTREAM_R2_ACCESS_KEY_ID` and `LITESTREAM_R2_SECRET_ACCESS_KEY` on the
API (optionally `LITESTREAM_R2_PATH`, default `api/coscientist`) turns on
continuous replication of the SQLite file to Cloudflare R2 (`litestream.yml`).
On start the entrypoint restores the database from the replica only when the
data directory has none, and fails closed on a network or corrupt-backup error rather
than starting empty. While Litestream runs, the API disables SQLite's
automatic and shutdown checkpoints and the config keeps the WAL high-water
mark (`truncate-page-n: 0`), because Litestream owns checkpointing and a
truncating checkpoint can stall serving writers. App connections also keep the
WAL when the last one closes (`SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`). SQLite would
otherwise delete it while Litestream is paused or restarting, and Litestream
would upload the whole database again. Replication does not replace tested
restores ([backup and restore](LAUNCH.md#backup-and-restore)).

R2 bills uploads and lists as Class A operations, with 1 million free a month.
Anything that writes to the database on a timer therefore costs requests all
day. Keep Litestream at 0.5.21 or later: older releases list the bucket about
600 times an hour even when the database is idle.

The entrypoint starts the API under `platform/db/backup_service.py`. The
supervisor runs `litestream replicate`. When the database file exists, and
then every 24 hours, it pauses replication, forces a snapshot, restores it into a scratch file and runs `PRAGMA integrity_check`.
A failed check pauses new research ([launch control](LAUNCH-CONTROL.md)),
reports one error to Sentry when a DSN is set, and retries after one hour. A
success does not resume admission. The result is written to
`<database>.backup-status.json` beside the database. If replication stops, the
supervisor stops the API so that Docker restarts the container.

## API configuration

Non-secret routing and storage variables for the `api` service. Compose sets
the first four; `api.env` holds the rest:

```
MCP_SERVER_URL=http://mcp:8888/mcp
COSCIENTIST_DB_PATH=/app/data/coscientist.db
COSCIENTIST_TRUSTED_PROXY_CIDRS=172.30.0.0/24      # the Compose network
COSCIENTIST_TRUSTED_PROXY_HEADER=cf-connecting-ip  # see TRUSTED-PROXY.md
ALLOWED_ORIGINS=https://open-coscientist.com
COSCIENTIST_RUN_RETENTION_DAYS=0
```

The zero run-retention setting disables scheduled deletion of completed runs;
document retention remains separate (`COSCIENTIST_DOCUMENT_RETENTION_DAYS`).
Give each deployment its own data directory and R2 prefix so a restore cannot import
another deployment's research data. Keep `LITESTREAM_R2_*`, provider, Sentry
and OTLP settings on the services that use them.

API error tracking uses `SENTRY_DSN` and `SENTRY_ENVIRONMENT`; tracing uses
`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` and
`OTEL_SERVICE_NAME` ([MONITORING.md](MONITORING.md)). These are backend
settings, distinct from the public build-time `VITE_SENTRY_DSN`.

- **CORS.** `ALLOWED_ORIGINS` is a comma-separated allowlist and enables
  credentialed CORS. When unset, `main.py` uses `DEFAULT_ALLOWED_ORIGINS`
  (the local dev origins and the public site). Set it explicitly to an empty
  value and the API falls back to `Access-Control-Allow-Origin: *` without
  credentials, so any origin can call it from a browser.
- **Models.** The defaults are declared in
  `engine/src/co_scientist/core/config.py` and the per-model facts (routing,
  fallbacks, price) in `engine/src/co_scientist/platform/llm/profile/`.
  Production can override the four role variables (`MODEL_NAME`,
  `SUPERVISOR_MODEL_NAME`, `CHAT_MODEL_NAME`, `SEMANTIC_SAFETY_MODEL`); a
  default change reaches production only when those variables are unset or
  changed. Leave `CLAIM_VERIFIER_MODEL` unset so claim assessment inherits the
  worker model, and keep `COSCIENTIST_REQUIRE_FREE_MODELS` off so explicit
  BYOK stays available.
- **Secrets** (values never enter this repository or document): the provider
  keys (`OPENROUTER_API_KEY`, and any other provider in use), and:
  - `BYOK_ENCRYPTION_KEY`, which encrypts bring-your-own-key credentials for
    the run lifetime; BYOK is unavailable without it.
  - `LOGS_ADMIN_TOKEN`, the operator token for the app-wide persisted-log
    view, sent as `X-Logs-Token`. Without it, no caller gets that view;
    loopback callers get no operator access.
- **MCP shared secret.** `COSCIENTIST_MCP_SHARED_SECRET` must be identical on
  both services. When set, every MCP call except the plain `/` status route
  must carry it in `X-MCP-Shared-Secret` or receive 401
  (`engine/mcp_server/auth_middleware.py`); the engine client adds the header
  (`platform/retrieval/mcp_client/__init__.py`). When it is unset, MCP refuses
  every call except `/`. Only local development can opt out, with
  `COSCIENTIST_MCP_ALLOW_UNAUTHENTICATED_LOCAL=1` and a loopback peer. Read
  back its presence on both services without exposing it. MCP
  is server-to-server only and allows no browser origin.
- **MCP service variables** (`mcp.env`): `COSCIENTIST_MCP_PORT=8888`, the search keys
  (`WEB_SEARCH_PROVIDER` with `BRAVE_API_KEY` or `TAVILY_API_KEY`),
  `OPENALEX_API_KEY`, and `ENTREZ_EMAIL`/`ENTREZ_API_KEY`; see
  `engine/mcp_server/.env.example`.

### Science skills

The skills bundle is enabled on the API image and only for hypothesis
drafting. `Dockerfile.api` copies `vendor/science-skills/` and sets
`COSCIENTIST_SKILLS_DIR`; keep the COPY and the ENV together, because the
variable is the entire gate and the catalogue is empty without it.
`WorkspaceSession.skills_enabled` defaults off and only the drafting pass
sets it (the simulation reviewer measured worse with the bundle). Scripts run
under a purpose-built interpreter at `/app/skills-venv/bin/python`
(`COSCIENTIST_SKILLS_PYTHON`) built with `polite-http` and `python-dotenv`;
`uv run` cannot work because uv's cache holds a `.git` directory the sandbox
refuses. The heavy AlphaGenome and Predicting-the-Past closure is
deliberately not installed, and the catalogue withholds skills whose
dependencies or scripts are absent rather than advertising them. Script
execution also needs the cgroup boundary below. Rationale: `engine/AGENTS.md`.

### Completion email

Public completion email is disabled until recipient verification and durable
delivery admission exist. There is no SMTP sender or transport configuration.
`/status` reports `email_notifications_available=false`; legacy queued
`notification.email` tasks finish with `status=disabled` without sending mail.

### Generated commands

Generated draft programs have no network access; source retrieval uses the
guarded MCP boundary. Linux confines each command with Landlock (explicit
workspace and immutable runtime read roots), seccomp, and its own cgroup v2
with a 512 MiB memory (no swap), 64-process and one-CPU ceiling. Descendants join the
cgroup before untrusted code starts and are killed on completion, timeout,
cancellation or workspace close. Set `COSCIENTIST_CGROUP_ROOT` only to a
writable, operator-delegated cgroup v2 subtree providing `cgroup.kill`,
`memory.max`, `memory.swap.max`, `pids.max` and `cpu.max`. Landlock ABI 3 is required, available
in upstream Linux 6.2+; the LSM must be enabled.

Verify both capabilities:

```
python -c "from co_scientist.platform.sandbox import sandbox_backend, command_lifecycle_available; print(sandbox_backend(), command_lifecycle_available())"
```

A filesystem backend alone does not enable execution. When either capability
is missing (including macOS without a lifecycle boundary), command tools and
runnable skills are withheld and research continues without generated
programs. Do not assume the host delegates cgroups, and do not grant the API
broad host privileges to make the probe pass.
