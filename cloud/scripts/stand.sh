#!/usr/bin/env bash
# The whole way of a customer on this computer, with real models and a payment that costs nothing.
#
#   ./cloud/scripts/stand.sh          go on with the stand's account
#   ./cloud/scripts/stand.sh --fresh  begin as a new person (the vendors' keys pasted in /admin are kept)
#
# Environment: PORT (8750). Its data lives in cloud/.cloud-data/stand, apart from dev.sh's.
set -euo pipefail

CLOUD="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$CLOUD/.venv/bin/python"
DATA="$CLOUD/.cloud-data/stand"
PORT="${PORT:-8750}"

[[ -x "$PY" ]] || { echo "Run ./cloud/scripts/dev.sh once first: it makes cloud/.venv."; exit 1; }
[[ -x "$CLOUD/../.venv/bin/python" ]] || { echo "The Kvist core is not installed (the repository's .venv, see README.md)."; exit 1; }
(cd "$CLOUD/frontend" && node build.mjs >/dev/null)

mkdir -p "$DATA"
SECRETS="$DATA/secrets.env"
if [[ ! -f "$SECRETS" ]]; then
  (umask 077; {
    echo "KVIST_CLOUD_SESSION_SECRET=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(48))')"
    echo "KVIST_CLOUD_MASTER_KEY=$("$PY" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  } > "$SECRETS")
fi
KEEP_KEYS=""
if [[ "${1:-}" == "--fresh" && -f "$DATA/cloud.db" ]]; then
  # The last stand is kept once more, in stand.prev: its projects may hold something worth looking at.
  rm -rf "$DATA.prev"
  mv "$DATA" "$DATA.prev"
  mkdir -p "$DATA"
  cp -p "$DATA.prev/secrets.env" "$SECRETS"
  KEEP_KEYS="$DATA.prev/cloud.db"
fi
# shellcheck disable=SC1090
source "$SECRETS"

echo "Kvist Cloud, stand: http://127.0.0.1:$PORT   phone page: http://127.0.0.1:$PORT/m/"
echo "  Models: paste your OpenRouter key (or a vendor's own) at http://127.0.0.1:$PORT/admin (Model vendors)."
echo "  Real models spend real money at the vendor; the payment page is a stand-in."
# A clean environment: this computer's own may name the real GitHub, Platega and database (cloud/.env does too).
exec env -i PATH="$PATH" HOME="$HOME" LANG="${LANG:-C.UTF-8}" \
  XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-}" DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-}" \
  KVIST_CLOUD_ENV_FILE=/dev/null KVIST_CLOUD_DATA_DIR="$DATA" PUBLIC_URL="http://127.0.0.1:$PORT" \
  KVIST_CLOUD_SESSION_SECRET="$KVIST_CLOUD_SESSION_SECRET" KVIST_CLOUD_MASTER_KEY="$KVIST_CLOUD_MASTER_KEY" \
  AUTH_DEV_LOGIN=true ALLOW_LOCAL_ENDPOINTS=true ADMIN_GITHUB_LOGINS=dev \
  BILLING_ENABLED=true PLATEGA_MERCHANT_ID=00000000-0000-4000-8000-000000000000 PLATEGA_SECRET=stand-only-not-a-secret \
  PLATEGA_PRICE_START=1290 PLATEGA_PRICE_PRO=3290 PLATEGA_PRICE_MAX=8290 PLATEGA_PRICE_HOURS=450 \
  PLATEGA_PRICE_REMOTE=3990 PLATEGA_PAYMENT_METHODS=2,13 STAND_KEEP_KEYS="$KEEP_KEYS" LOG_LEVEL="${LOG_LEVEL:-warning}" \
  "$PY" "$CLOUD/scripts/stand.py"
