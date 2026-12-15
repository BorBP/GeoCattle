#!/bin/sh
set -eu

# Claves derivadas de SESSION_SECRET: todas las instancias obtienen las mismas.
derive() {
    python -c 'import hashlib, hmac, os, sys; print(hmac.new(os.environ["SESSION_SECRET"].encode(), sys.argv[1].encode(), hashlib.sha256).hexdigest())' "$1"
}
APP_DATABASE_PASSWORD="$(derive app-database)"
INGEST_KEY="$(derive ingest)"
DEMO_PASSWORD="$(derive demo-owner)"
export APP_DATABASE_PASSWORD INGEST_KEY DEMO_PASSWORD
export DEMO_ADMIN_DATABASE_URL="${DEMO_ADMIN_DATABASE_URL:-$DATABASE_URL_UNPOOLED}"

DATABASE_URL="$(python -m geocattle.demo_prepare)"
export DATABASE_URL
# La API no necesita la conexión administrativa.
unset DEMO_ADMIN_DATABASE_URL DATABASE_URL_UNPOOLED

python -m geocattle.worker &
python -m geocattle.demo &
exec uvicorn geocattle.main:app --host 0.0.0.0 --port "$PORT" --workers 1 --proxy-headers --forwarded-allow-ips '*'
