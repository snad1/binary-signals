# Build context is the repository root (see dashboard/docker-compose.yml), so the image can include po_demo's
# report code: the dashboard imports it instead of copying it, and its numbers stay the same as the 07:00 report.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SNAPSHOT_DIR=/tmp/bsdash-snapshots

WORKDIR /app
COPY dashboard/backend/requirements.txt dashboard/backend/constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

COPY po_demo/*.py ./po_demo/
# The recorder's parser (stdlib, no Telegram code) for the channel onboarding preview, and its claims code (plus
# the sqlite/yaml store helpers it imports) for the Analytics page's channels' claims section.
COPY recorder/bs/__init__.py recorder/bs/parser.py recorder/bs/claims.py recorder/bs/store.py ./recorder/bs/
COPY dashboard/backend/alembic.ini ./
COPY dashboard/backend/migrations ./migrations
COPY dashboard/backend/app ./app

RUN useradd --system --uid 10001 --no-create-home app
USER app

EXPOSE 8000
# Health check with bash builtins only, no Python start: about 0.05 s of CPU per
# check instead of about 2 s for the urllib version on a busy host.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/8000 && printf 'GET /api/healthz HTTP/1.0\\r\\n\\r\\n' >&3 && IFS= read -r -t 4 line <&3 && [[ $line == 'HTTP/1.'?' 200'* ]]"]

# Migrations run on start when a database is configured; one backend replica only.
CMD ["sh", "-c", "[ -z \"$DATABASE_URL\" ] || alembic upgrade head; exec uvicorn --factory app.main:create_app --host 0.0.0.0 --port 8000"]
