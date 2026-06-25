#!/usr/bin/env bash
###############################################################################
# start.sh — Start the observability stack (OTel Collector + Prometheus)
#
# Part of the copilot-agents-observability bundle.
###############################################################################
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OBS_DIR="$(dirname "$SCRIPT_DIR")"
PID_DIR="$OBS_DIR/.pids"
LOG_DIR="$OBS_DIR/.logs"
PROM_DATA_DIR="$OBS_DIR/.prom-data"
LOCAL_BIN="$OBS_DIR/.bin"

mkdir -p "$PID_DIR" "$LOG_DIR" "$PROM_DATA_DIR"

echo "========================================"
echo " Copilot Agents — Observability Stack"
echo "========================================"
echo ""

# ─── Resolve binaries (local .bin/ first, then PATH) ─────────────────────────

resolve_binary() {
  local name="$1"
  if [[ -x "$LOCAL_BIN/$name" ]]; then
    echo "$LOCAL_BIN/$name"
    return 0
  fi
  if command -v "$name" &>/dev/null; then
    command -v "$name"
    return 0
  fi
  return 1
}

OTELCOL_BIN=$(resolve_binary "otelcol-contrib" 2>/dev/null) || {
  echo "ERROR: otelcol-contrib not found. Run: python3 $SCRIPT_DIR/install-deps.py"
  exit 1
}

PROM_BIN=$(resolve_binary "prometheus" 2>/dev/null) || {
  echo "ERROR: prometheus not found. Run: python3 $SCRIPT_DIR/install-deps.py"
  exit 1
}

# ─── Check if already running ────────────────────────────────────────────────

is_running() {
  local pidfile="$PID_DIR/$1.pid"
  if [[ -f "$pidfile" ]]; then
    local pid
    pid=$(cat "$pidfile")
    if kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    rm -f "$pidfile"
  fi
  return 1
}

# ─── Start OTel Collector ────────────────────────────────────────────────────

if is_running "otelcol"; then
  echo "  ✓ OTel Collector already running (PID $(cat "$PID_DIR/otelcol.pid"))"
else
  echo "  Starting OTel Collector..."
  "$OTELCOL_BIN" --config="$OBS_DIR/otel-collector-config.yml" \
    > "$LOG_DIR/otelcol.log" 2>&1 &
  echo $! > "$PID_DIR/otelcol.pid"
  echo "  ✓ OTel Collector started (PID $!)"
fi

# ─── Start Prometheus ────────────────────────────────────────────────────────

if is_running "prometheus"; then
  echo "  ✓ Prometheus already running (PID $(cat "$PID_DIR/prometheus.pid"))"
else
  echo "  Starting Prometheus..."
  "$PROM_BIN" \
    --config.file="$OBS_DIR/prometheus/prometheus.yml" \
    --storage.tsdb.path="$PROM_DATA_DIR" \
    --web.listen-address=":9090" \
    --storage.tsdb.retention.time=7d \
    > "$LOG_DIR/prometheus.log" 2>&1 &
  echo $! > "$PID_DIR/prometheus.pid"
  echo "  ✓ Prometheus started (PID $!)"
fi

# ─── Health checks ───────────────────────────────────────────────────────────

echo ""
echo "Waiting for services to be ready..."
sleep 3

check_service() {
  local name="$1"
  local url="$2"
  if curl -sf "$url" > /dev/null 2>&1; then
    echo "  ✓ $name is ready"
    return 0
  else
    echo "  ✗ $name is not yet ready"
    return 1
  fi
}

check_service "OTel Collector" "http://localhost:13133" || true
check_service "Prometheus" "http://localhost:9090/-/ready" || true

echo ""
echo "Stack is running. Prometheus UI: http://localhost:9090"
echo ""
