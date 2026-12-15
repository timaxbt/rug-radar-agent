#!/usr/bin/env bash
# Local dev server. Copies the key from the env var named in KEY_VAR (default COINGECKO_API_KEY)
# into COINGECKO_API_KEY without ever printing it.
cd "$(dirname "$0")"
KEY_VAR="${KEY_VAR:-COINGECKO_API_KEY}"
export COINGECKO_API_KEY="${!KEY_VAR}"
[ -n "$COINGECKO_API_KEY" ] || { echo "$KEY_VAR is not set" >&2; exit 1; }
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8821}"
