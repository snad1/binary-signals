# binary-signals dashboard

Web dashboard for the Pocket Option DEMO bot and the signal recorder. Epic 1 (foundations) of
[docs/dashboard-backlog.md](../docs/dashboard-backlog.md): read-only reports, a health page, and the Postgres schema
the later epics build on.

> **Not deployed publicly until login (Epic 2) is in.** There is no authentication yet. Run it on localhost or a
> private network only.

## Layout

```
dashboard/
  backend/    FastAPI (Python 3.12): /api/health, /api/summary; SQLAlchemy 2 + Alembic for Postgres
  frontend/   Next.js (App Router, TypeScript, Tailwind v4), dark theme, blue primary
  docker-compose.yml   frontend + backend + postgres, for Coolify
```

The backend imports `po_demo.report` (from the repo root) for every statistic, so the dashboard and the 07:00
Telegram report use the same definitions. A test checks that every number `plain()` prints matches `/api/summary`.

## API

- `GET /api/health`: status (`ok` or `degraded`), version, whether each SQLite source is readable and how it was
  copied, whether Postgres is reachable and its migration revision, and whether the bot's `HALT` file exists.
- `GET /api/summary?from=&to=`: `from` inclusive, `to` exclusive. Each is a UTC epoch (seconds or milliseconds) or
  ISO 8601 (`2026-12-02`, `2026-12-02T07:00:00Z`; no zone means UTC). Both optional; none means all time.
  Returns balance start/end, P&L, P&L per UTC day, ladders finished/won/lost all the way/stopped early, wins per
  Martingale level, deepest level, biggest stake, most staked in one ladder, biggest drop, peak money at risk,
  first-entry win rate vs break-even (with a 95% Wilson interval), and one row per source with skipped late and
  not-on-PO counts.
  - Range rule: a ladder belongs to the range of its aligned entry time (created time if it has none); its orders
    and the signals that opened it go with it. Signals that never became a ladder count at the time they were seen.
  - Range presets (Today, Yesterday, 7 days, 30 days, All time, Custom) are turned into UTC in the frontend, in the
    browser's time zone or UTC (picker on the Overview page). "7 days" and "30 days" include today.

## Reading the bots' live SQLite safely

`po_demo.db` and `signals.db` are WAL databases written all the time by other users (`po-demo`, `root`). The
dashboard never writes to them and never queries them directly:

1. At most every `SNAPSHOT_MAX_AGE_S` (60 s) it copies the source into its own temp dir (`SNAPSHOT_DIR`) and every
   request reads that copy. Copies are swapped in atomically.
2. First choice: open the source with `mode=ro` and use SQLite's online backup API. In WAL mode a reader never
   blocks the writer (tested with a writer using busy timeout 0 while snapshots run: zero write errors).
3. On a read-only bind mount this needs the bot's `-shm` file to exist. When it does not (bot stopped cleanly),
   the `mode=ro` open fails, and the backend falls back to copying the raw `db` + `-wal` files and opening the copy.
   `/api/health` shows which method worked (`sqlite_ro` or `file_copy`) and the last error.
4. If a refresh fails but an older copy exists, the API keeps serving the older copy and health marks it `stale`.

Docker volumes (both read-only):

| Host | Container | Env |
|---|---|---|
| `/opt/po-demo/data` | `/data/po-demo` | `PO_DEMO_DB=/data/po-demo/po_demo.db` |
| `/opt/binary-signals/data` | `/data/binary-signals` | `SIGNALS_DB=/data/binary-signals/signals.db` |

The backend runs as uid 10001; the data files are mode 0644 and the dirs 0755, so it can read them without any
change on the host. Checked on the server with the built image, a temp WAL db on a `:ro` mount and a concurrent
writer: `sqlite_ro` worked with the writer running, `file_copy` took over with no `-shm` present.

## Environment variables

Backend:

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | unset | Postgres URL (`postgres://`, `postgresql://` or `postgresql+psycopg://`). Unset: health says "not configured" and migrations are skipped on start. |
| `PO_DEMO_DB` | `/data/po-demo/po_demo.db` | bot database (read-only) |
| `SIGNALS_DB` | `/data/binary-signals/signals.db` | recorder database (read-only) |
| `SNAPSHOT_DIR` | `/tmp/bsdash-snapshots` | where the copies live |
| `SNAPSHOT_MAX_AGE_S` | `60` | refresh interval |
| `APP_ENV` | `production` | `production` hides `/api/docs` and `/api/openapi.json` |

Frontend: `BACKEND_URL` (default `http://localhost:8000`), read at request time by the `/api/*` proxy route.

Compose: `POSTGRES_PASSWORD` (required), `PO_DEMO_DATA_DIR`, `SIGNALS_DATA_DIR` (host paths, default the `/opt`
data dirs).

## Run locally

Backend (from `dashboard/backend`; `../..` puts `po_demo` on the path):

```bash
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -r requirements-dev.txt
PO_DEMO_DB=/path/to/copy/po_demo.db SIGNALS_DB=/path/to/copy/signals.db APP_ENV=development \
  PYTHONPATH=.:../.. .venv/bin/uvicorn app.main:app --reload --port 8000
```

Use a copy of the databases on your machine, never the live `/opt` files over a network share.

Frontend (from `dashboard/frontend`):

```bash
npm ci
BACKEND_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

## Tests

```bash
# backend: needs Docker for a throwaway postgres:16-alpine (container bsdash-test-pg-*, removed afterwards),
# or set TEST_DATABASE_URL to an empty database
cd dashboard/backend
APP_ENV=testing .venv/bin/python -m pytest -q
.venv/bin/ruff check .

# frontend
cd dashboard/frontend
npm run lint && npm run typecheck && NODE_ENV=test npx vitest run && npm run build
```

Tests use temp files only: the fixture `po_demo.db` is built with the bot's own `Store` in pytest's `tmp_path`.

## Database migrations

```bash
cd dashboard/backend
DATABASE_URL=postgresql://... .venv/bin/alembic upgrade head     # or: downgrade base
```

The backend container runs `alembic upgrade head` on start when `DATABASE_URL` is set (one replica only).
Schema (revision `0001`): `users`, `auth_sessions`, `po_accounts`, `channels`, `settings`, `audit_log`. Secret
columns (`totp_secret_enc`, `session_enc`) hold ciphertext only; the encryption itself arrives with Epic 2/3.

## Deploying with Coolify (binary.snadstudio.com)

Not before Epic 2. When it is time:

1. Coolify: New resource, Docker Compose, this GitHub repo and branch, base directory `/`, compose file
   `/dashboard/docker-compose.yml`. Coolify builds the backend with the repo root as context (it needs `po_demo/`).
2. Environment: set `POSTGRES_PASSWORD` (long random). Leave the data dir defaults unless the paths change.
3. Domain: give only the `frontend` service the domain `https://binary.snadstudio.com` (port 3000). The DNS A
   record already points at 173.212.231.131; Coolify's proxy gets the certificate. `backend` and `postgres` get no
   domain and stay on the internal network; the frontend proxies `/api` to `http://backend:8000`.
4. Deploy, then open `/health`: both data sources should say "Readable", Postgres "Reachable", migration `0001`.
5. Compare Overview > "All time" with the latest 07:00 report: the report is all-time, so the numbers should match
   (up to the ladders that finished between 07:00 and now).

The named volume `bsdash-pg` holds the dashboard database; back it up before Epic 9 moves config into it.
