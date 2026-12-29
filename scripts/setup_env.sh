#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$BASE_DIR"

mkdir -p data

if command -v uv >/dev/null 2>&1; then
  if [ ! -d "$BASE_DIR/venv" ]; then
    uv venv "$BASE_DIR/venv"
  fi
  uv pip install --python "$BASE_DIR/venv/bin/python" -r "$BASE_DIR/requirements.txt"
else
  if [ ! -d "$BASE_DIR/venv" ]; then
    python3 -m venv "$BASE_DIR/venv"
  fi
  "$BASE_DIR/venv/bin/pip" install --upgrade pip
  "$BASE_DIR/venv/bin/pip" install -r "$BASE_DIR/requirements.txt"
fi

echo "OK: environment ready at $BASE_DIR/venv"
