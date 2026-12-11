#!/usr/bin/env bash
set -euo pipefail

PTZ_PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PTZ_PYTHON="$PTZ_PROJECT_DIR/.venv/bin/python"

if [[ ! -x "$PTZ_PYTHON" ]]; then
  echo "Ambiente Python não encontrado em $PTZ_PROJECT_DIR/.venv" >&2
  echo "Consulte o README.md para instalar as dependências." >&2
  exit 1
fi

exec "$PTZ_PYTHON" "$PTZ_PROJECT_DIR/app.py" "$@"
