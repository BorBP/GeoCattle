#!/bin/sh
set -eu

# Claves derivadas de SESSION_SECRET: todas las instancias obtienen las mismas.
eval "$(python -c '
import hashlib, hmac, os
for name in ("APP_DATABASE_PASSWORD", "INGEST_KEY", "DEMO_PASSWORD"):
    print(f"export {name}=" + hmac.new(os.environ["SESSION_SECRET"].encode(), name.encode(), hashlib.sha256).hexdigest())
')"
export DEMO_ADMIN_DATABASE_URL="${DEMO_ADMIN_DATABASE_URL:-$DATABASE_URL_UNPOOLED}"

# Armar la plantilla de una versión nueva puede superar el plazo de arranque de la plataforma.
# En ese caso se responde 503 por mientras, para que la instancia alcance a terminar.
(sleep 15; exec python -c '
import http.server, os
class Preparing(http.server.BaseHTTPRequestHandler):
    def reply(self):
        body = "{\"detail\":\"La demo se está preparando.\"}".encode()
        self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Retry-After", "10")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = reply
http.server.ThreadingHTTPServer(("0.0.0.0", int(os.environ["PORT"])), Preparing).serve_forever()
') &
placeholder=$!

DATABASE_URL="$(python -m geocattle.demo_prepare)"
export DATABASE_URL
kill "$placeholder" 2>/dev/null || true
wait "$placeholder" 2>/dev/null || true
# La API no necesita la conexión administrativa.
unset DEMO_ADMIN_DATABASE_URL DATABASE_URL_UNPOOLED

# Parten después para no competir con el arranque de la API.
(sleep 8; exec python -m geocattle.worker) &
(sleep 8; exec python -m geocattle.demo) &
exec uvicorn geocattle.main:app --host 0.0.0.0 --port "$PORT" --workers 1 --proxy-headers --forwarded-allow-ips '*'
