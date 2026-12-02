#!/usr/bin/env bash
# 本地一键演示：用项目 venv（若存在）以全新临时 SQLite 启动服务，跑 demo_flow.py，最后关闭服务。
# 生产/交付路径请使用：docker compose up --build，然后 python scripts/demo_flow.py
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="$(command -v python3)"
fi
if ! "$PYTHON" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  echo "当前 Python 缺少 fastapi/uvicorn。请先：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  echo "或直接使用 Docker Compose：docker compose up --build" >&2
  exit 1
fi

DEMO_DB_DIR="$(mktemp -d)"
export PLATE_DB_PATH="$DEMO_DB_DIR/plates.db"
export SEED_DEMO=1
export PORT="${PORT:-8000}"
BASE_URL="${BASE_URL:-http://127.0.0.1:${PORT}}"

echo "[demo.sh] 使用临时数据库：$PLATE_DB_PATH"
"$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" >"$DEMO_DB_DIR/uvicorn.log" 2>&1 &
SERVER_PID=$!
cleanup() {
  kill -TERM "$SERVER_PID" 2>/dev/null || true
  sleep 1
  kill -KILL "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
  echo "[demo.sh] 服务日志：$DEMO_DB_DIR/uvicorn.log；数据库：$PLATE_DB_PATH（临时目录，退出后保留于 $DEMO_DB_DIR）"
}
trap cleanup EXIT

for _ in $(seq 1 60); do
  if "$PYTHON" -c "import urllib.request; urllib.request.urlopen('$BASE_URL/api/health', timeout=2)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

"$PYTHON" scripts/demo_flow.py "$BASE_URL"
