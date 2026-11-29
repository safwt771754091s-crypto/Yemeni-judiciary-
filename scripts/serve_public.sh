#!/usr/bin/env bash
# Bring the whole stack up in one shot: Docker engine, pgvector, corpus, API.
#
# Written because the sandbox environment is recycled periodically, which wipes
# the Docker daemon, the database volume and the running server together. Run
# this after every recycle instead of the four manual steps.
#
#   ./scripts/serve_public.sh
#
# PORT defaults to 12000, the port the public sandbox URL forwards to.
set -uo pipefail

cd "$(dirname "$0")/.."
PORT="${PORT:-12000}"

log() { printf '\033[36m==>\033[0m %s\n' "$1"; }
die() { printf '\033[31mخطأ:\033[0m %s\n' "$1" >&2; exit 1; }

# Every external command is bounded, so a docker daemon that never starts, a
# compose pull that never finishes or a psql that never answers fails the step
# instead of blocking until the automation deadline kills the whole run.
CMD_TIMEOUT="${CMD_TIMEOUT:-120}"
LONG_TIMEOUT="${LONG_TIMEOUT:-600}"
run() { timeout -k 10 "$CMD_TIMEOUT" "$@"; }
run_long() { timeout -k 20 "$LONG_TIMEOUT" "$@"; }

# Readiness waits are bounded by WALL CLOCK, not by iteration count. An iteration
# that calls a bounded command can itself take CMD_TIMEOUT seconds, so a
# 30-iteration loop over a 120s command can block for an hour before it gives up -
# longer than the automation deadline, which is the same "timed out or was killed"
# symptom the per-command bound was meant to remove. wait_until() checks the
# deadline *before* each attempt, so the whole wait can never outlive it.
READY_TIMEOUT="${READY_TIMEOUT:-180}"
wait_until() {
    local deadline=$(( $(date +%s) + READY_TIMEOUT ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        "$@" >/dev/null 2>&1 && return 0
        sleep 2
    done
    return 1
}

# 1. Docker engine -----------------------------------------------------------
if ! run sudo -n docker info >/dev/null 2>&1; then
    log "تشغيل محرك Docker"
    nohup sudo -n dockerd >/tmp/dockerd.log 2>&1 &
    docker_up() { run sudo -n docker info; }
    wait_until docker_up || die "لم يبدأ Docker خلال ${READY_TIMEOUT}ث — راجع /tmp/dockerd.log"
fi
log "Docker يعمل"

# 2. pgvector ----------------------------------------------------------------
# The container name is "<compose-project>-postgres-1", and the project name
# follows the directory (or COMPOSE_PROJECT_NAME), so it is not safe to hardcode.
# Resolve the postgres service by its Compose label instead.
pg_container() {
    run sudo -n docker ps -q -f label=com.docker.compose.service=postgres 2>/dev/null | head -n1
}

if [ -z "$(pg_container)" ]; then
    log "تشغيل قاعدة البيانات"
    run_long sudo -n docker compose up -d postgres >/dev/null 2>&1
fi
db_ready() {
    CID="$(pg_container)"
    [ -n "$CID" ] && run sudo -n docker exec "$CID" pg_isready -U legal -d legal_ai
}
wait_until db_ready || die "قاعدة البيانات لا تستجيب خلال ${READY_TIMEOUT}ث"
CID="$(pg_container)"
log "قاعدة البيانات جاهزة"

# The host port is whatever Compose published (5433 in docker-compose.yml, to
# avoid clashing with a host Postgres). A stale .env may still point at 5432,
# which would make the seed and the API fail to connect, so override it for the
# processes this script launches.
DB_PORT="$(run sudo -n docker port "$CID" 5432/tcp 2>/dev/null | head -n1 | sed 's/.*://')"
DB_PORT="${DB_PORT:-5433}"
export SUPABASE_DB_URL="postgresql://legal:legal@127.0.0.1:${DB_PORT}/legal_ai"
log "عنوان قاعدة البيانات: ${SUPABASE_DB_URL}"

# Offline mode (OFFLINE=1): make no outbound call at all. The hosted model is
# replaced by the deterministic offline reasoner and embeddings by the local
# hash provider, so the platform runs on an isolated network. Exported vars
# override .env (pydantic-settings ranks the environment above the dotenv file),
# and this is set before seeding so indexing is offline too.
if [ "${OFFLINE:-0}" = "1" ]; then
    export LLM_PROVIDER=mock
    export EMBEDDING_PROVIDER=hash
    export N8N_ENABLED=false
    log "وضع عدم الاتصال: المزوّد المحلي فقط (LLM_PROVIDER=mock)"
fi

# 3. Corpus ------------------------------------------------------------------
# The volume is recreated empty on every recycle, so seed whenever it is empty.
COUNT=$(run sudo -n docker exec "$CID" psql -U legal -d legal_ai -tAc \
    "select count(*) from legal_articles;" 2>/dev/null | tr -d '[:space:]')
if [ "${COUNT:-0}" = "0" ]; then
    log "فهرسة المدوّنة القانونية (قد يستغرق دقيقة)"
    run_long .venv/bin/python scripts/seed_corpus.py >/tmp/seed.log 2>&1 \
        || die "فشلت الفهرسة أو تجاوزت المهلة (${LONG_TIMEOUT}ث) — راجع /tmp/seed.log"
    COUNT=$(run sudo -n docker exec "$CID" psql -U legal -d legal_ai -tAc \
        "select count(*) from legal_articles;" 2>/dev/null | tr -d '[:space:]')
fi
log "المدوّنة القانونية: ${COUNT:-0} مادة"

# 4. API ---------------------------------------------------------------------
pkill -f "uvicorn app.main:app" >/dev/null 2>&1
sleep 1
log "تشغيل الخادم على المنفذ $PORT"
nohup .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
    >/tmp/uvicorn.log 2>&1 &

api_ready() { curl -sf -m 3 "http://localhost:$PORT/api/v1/health/ready"; }
wait_until api_ready || die "الخادم لم يستجب خلال ${READY_TIMEOUT}ث — راجع /tmp/uvicorn.log"
log "المنصة جاهزة ✔"
