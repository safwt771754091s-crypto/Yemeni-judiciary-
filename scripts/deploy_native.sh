#!/usr/bin/env bash
# Deploy the platform on a host with a native PostgreSQL (no Docker).
#
# Use this when the Docker daemon is unavailable (CI runners, restricted
# sandboxes). It installs PostgreSQL + pgvector if missing, starts the cluster,
# creates the role/database/extension, applies the SQL schema, seeds the bundled
# Yemeni legal corpus, and starts the API.
#
#   ./scripts/deploy_native.sh
#
# Idempotent: safe to re-run after a recycle. PORT defaults to 12000.
set -uo pipefail

cd "$(dirname "$0")/.."
PORT="${PORT:-12000}"
PG_VERSION="${PG_VERSION:-17}"
DB_NAME="${DB_NAME:-legal_ai}"
DB_USER="${DB_USER:-legal}"
DB_PASSWORD="${DB_PASSWORD:-legal}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-5432}"
PY="${PY:-.venv/bin/python}"

log() { printf '\033[36m==>\033[0m %s\n' "$1"; }
die() { printf '\033[31mخطأ:\033[0m %s\n' "$1" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# Every external command is bounded. An unbounded apt-get, psql or pg_ctlcluster
# call - a package index that never answers, a lock that never clears - blocks the
# step until the automation deadline kills the whole run with "command timed out or
# was killed". With a bound the step fails fast and the run reports a real error.
CMD_TIMEOUT="${CMD_TIMEOUT:-120}"
LONG_TIMEOUT="${LONG_TIMEOUT:-600}"
# --kill-after is not a nicety. `timeout` alone sends SIGTERM, and SIGTERM does
# not reach a process that is stopped (state T): it stays queued until the
# process is continued, which never happens. A stopped apt-get therefore holds
# the dpkg lock for ever, every later apt-get waits on that lock, and the run is
# killed at the automation deadline with "command timed out or was killed".
# SIGKILL cannot be deferred, so it always reclaims the lock.
run() { timeout -k 10 "$CMD_TIMEOUT" "$@"; }
run_long() { timeout -k 20 "$LONG_TIMEOUT" "$@"; }

# Readiness waits are bounded by WALL CLOCK, not by iteration count. A loop that
# runs a bounded command each round multiplies that bound by the number of rounds,
# which can outlive the automation deadline and reproduce the "timed out or was
# killed" failure. wait_until() checks the deadline before every attempt.
READY_TIMEOUT="${READY_TIMEOUT:-180}"
wait_until() {
    local deadline=$(( $(date +%s) + READY_TIMEOUT ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        "$@" >/dev/null 2>&1 && return 0
        sleep 2
    done
    return 1
}

# A previous run killed mid-install leaves apt-get stopped with the dpkg lock
# held. Reclaim it, or this run blocks on the same lock before doing any work.
release_package_lock() {
    local holder
    # Anchor on the process name, not the whole command line: `pgrep -f dpkg`
    # also matches this script (its path contains "deploy_native.sh" only, but a
    # caller's command line may not), and killing the wrong process here would
    # take down the run. pgrep -x matches the executable name exactly.
    holder=$(pgrep -x 'apt-get|dpkg|dpkg-preconfigu' 2>/dev/null | head -n 5)
    [ -n "$holder" ] || return 0
    log "تحرير قفل الحزم من عملية معلّقة: $(echo "$holder" | tr '\n' ' ')"
    # shellcheck disable=SC2086
    sudo -n kill -KILL $holder 2>/dev/null || kill -KILL $holder 2>/dev/null
    sleep 1
    sudo -n rm -f /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock \
        /var/cache/apt/archives/lock 2>/dev/null
    sudo -n dpkg --configure -a >/dev/null 2>&1
}

[ -x "$PY" ] || die "لا يوجد بيئة افتراضية في $PY — أنشئها أولاً: python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt"

# 1. PostgreSQL + pgvector ---------------------------------------------------
if ! have psql; then
    log "تثبيت PostgreSQL و pgvector"
    release_package_lock
    # Without noninteractive, debconf opens a dialog and waits on stdin that no
    # automation ever supplies: apt-get then blocks until the run is killed.
    run_long sudo -n env DEBIAN_FRONTEND=noninteractive apt-get update -qq
    run_long sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y postgresql \
        "postgresql-${PG_VERSION}-pgvector" \
        >/tmp/pg_install.log 2>&1 || die "فشل التثبيت أو تجاوز المهلة (${LONG_TIMEOUT}ث) — راجع /tmp/pg_install.log"
fi
log "PostgreSQL مثبَّت"

# 2. Cluster -----------------------------------------------------------------
if ! run sudo -n pg_ctlcluster "$PG_VERSION" main status >/dev/null 2>&1; then
    log "تشغيل عنقود PostgreSQL"
    run sudo -n pg_ctlcluster "$PG_VERSION" main start >/dev/null 2>&1
    sleep 2
fi
run sudo -n pg_ctlcluster "$PG_VERSION" main status >/dev/null 2>&1 \
    || die "عنقود PostgreSQL لا يعمل"
log "قاعدة البيانات تعمل"

# 3. Role / database / extension --------------------------------------------
log "تهيئة الدور وقاعدة البيانات"
run sudo -n -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'" \
    | grep -q 1 \
    || run sudo -n -u postgres psql -c \
        "CREATE ROLE ${DB_USER} LOGIN PASSWORD '${DB_PASSWORD}';" >/dev/null
run sudo -n -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" \
    | grep -q 1 \
    || run sudo -n -u postgres createdb -O "${DB_USER}" "${DB_NAME}"
run sudo -n -u postgres psql -d "${DB_NAME}" -c "CREATE EXTENSION IF NOT EXISTS vector;" >/dev/null
run sudo -n -u postgres psql -d "${DB_NAME}" \
    -c "GRANT ALL ON SCHEMA public TO ${DB_USER}; ALTER DATABASE ${DB_NAME} OWNER TO ${DB_USER};" \
    >/dev/null
log "الدور وقاعدة البيانات وامتداد pgvector جاهزة"

# 4. .env --------------------------------------------------------------------
OWNER_PASSWORD_WAS_GENERATED=0
if [ ! -f .env ]; then
    log "إنشاء .env"
    OWNER_PASSWORD_WAS_GENERATED=1
    cat > .env <<EOF
APP_NAME="Legal AI Platform - Yemen"
APP_ENV=production
LOG_LEVEL=INFO
API_PREFIX=/api/v1

SUPABASE_DB_URL=postgresql://${DB_USER}:${DB_PASSWORD}@${DB_HOST}:${DB_PORT}/${DB_NAME}

# Swap to openai + a key for semantic embeddings / real legal reasoning.
EMBEDDING_PROVIDER=hash
EMBEDDING_MODEL=hash-1536
EMBEDDING_DIM=1536
LLM_PROVIDER=mock
LLM_MODEL=mock-legal-reasoner
LLM_API_KEY=
LLM_TEMPERATURE=0.0
LLM_MAX_TOKENS=4096
LLM_TIMEOUT_SECONDS=120

RETRIEVAL_TOP_K=8
JURISDICTION="الجمهورية اليمنية"
DEFAULT_COURT_NAME="المحكمة الابتدائية"
DEFAULT_CASE_TYPE=مدني

# Secrets are generated, never published. A committed default is equivalent to
# no authentication, and validate_production_settings() refuses to start with one
# — so a fixed default here would make every deploy fail its readiness probe.
JWT_SECRET=$(head -c 48 /dev/urandom | base64 | tr -d '\n=+/')
ACCESS_TOKEN_EXPIRE_MINUTES=720
OWNER_USERNAME=owner
OWNER_PASSWORD=${OWNER_PASSWORD:-$(head -c 24 /dev/urandom | base64 | tr -d '\n=+/')}
OWNER_FULL_NAME="مالك المنصة"

UPLOAD_DIR=./var/uploads
MAX_UPLOAD_MB=25
OCR_ENABLED=false
CLASSIFICATION_MIN_CONFIDENCE=0.35
INTAKE_AUTO_JUDGMENT=true
N8N_ENABLED=false
EOF
fi
set -a; . ./.env; set +a

# 5. Schema ------------------------------------------------------------------
log "تطبيق مخطط SQL"
run_long "$PY" scripts/apply_sql.py >/dev/null 2>&1 \
    || die "فشل تطبيق مخطط SQL أو تجاوز المهلة (${LONG_TIMEOUT}ث)"
log "المخطط جاهز"

# 6. Corpus ------------------------------------------------------------------
COUNT=$(PGPASSWORD="$DB_PASSWORD" run psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
    -tAc "select count(*) from legal_articles;" 2>/dev/null | tr -d '[:space:]')
if [ "${COUNT:-0}" = "0" ]; then
    log "فهرسة المدوّنة القانونية (قد يستغرق دقيقة)"
    PGPASSWORD="$DB_PASSWORD" run_long "$PY" scripts/seed_corpus.py --file app/data/corpus/yemeni_laws.json >/tmp/seed.log 2>&1 \
        || die "فشلت الفهرسة أو تجاوزت المهلة (${LONG_TIMEOUT}ث) — راجع /tmp/seed.log"
    COUNT=$(PGPASSWORD="$DB_PASSWORD" run psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
        -tAc "select count(*) from legal_articles;" 2>/dev/null | tr -d '[:space:]')
fi
log "المدوّنة القانونية: ${COUNT:-0} مادة"

# 7. API ---------------------------------------------------------------------
pkill -f "uvicorn app.main:app" >/dev/null 2>&1
sleep 1
log "تشغيل الخادم على المنفذ $PORT"
nohup "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
    >/tmp/uvicorn.log 2>&1 &

api_ready() { curl -sf -m 3 "http://localhost:$PORT/api/v1/health/ready"; }
if wait_until api_ready; then
    log "المنصة جاهزة ✔ — http://localhost:$PORT  (لوحة الإدارة: /ui/admin.html)"
    # Report the owner credential only after proving it works. A redeploy over an
    # existing database keeps the owner row that was seeded the first time, so a
    # freshly generated password would not log in; printing it regardless would
    # send the operator after a credential the platform has already rejected.
    LOGIN=$(curl -s -m 10 -X POST "http://localhost:$PORT/api/v1/auth/login" \
        -H 'Content-Type: application/json' \
        -d "{\"username\":\"$OWNER_USERNAME\",\"password\":\"$OWNER_PASSWORD\"}" 2>/dev/null)
    case "$LOGIN" in
        *access_token*)
            log "بيانات دخول المالك (محفوظة في .env — غيّرها بعد أول دخول):"
            printf '    اسم المستخدم: %s\n    كلمة المرور : %s\n' \
                "$OWNER_USERNAME" "$OWNER_PASSWORD"
            ;;
        *)
            if [ "$OWNER_PASSWORD_WAS_GENERATED" = "1" ]; then
                log "تنبيه: تعذّر الدخول بكلمة المرور المولّدة — القاعدة تحتوي مالكاً سابقاً."
                log "أعد تعيينها بـ: $PY scripts/reset_owner_password.py"
            fi
            ;;
    esac
else
    die "الخادم لم يستجب — راجع /tmp/uvicorn.log"
fi
