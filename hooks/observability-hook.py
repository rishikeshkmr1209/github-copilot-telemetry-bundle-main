#!/usr/bin/env python3
"""
observability-hook.py — VS Code Agent Hook for Observability Process Lifecycle

Manages local otel-collector and prometheus processes around the agent
pipeline lifecycle. Reads configuration from observability-config.json.

Events handled:
  SessionStart  → Start processes if not already running
  Stop          → Stop processes when pipeline ends

The hook is idempotent — starting already-running processes is a no-op,
and stopping already-stopped processes is safe.

Input:  JSON via stdin (VS Code hook protocol)
Output: JSON via stdout (hook response)

Part of the copilot-agents-observability bundle.
"""

from __future__ import annotations

import json
import os
import re
import sys
import subprocess
import signal
import time
from pathlib import Path


# ─── Configuration Loading ──────────────────────────────────────────────────

def _find_project_root() -> Path:
    """Walk up from script location to find the project root (contains .github/)."""
    candidate = Path(__file__).resolve().parent
    for _ in range(10):
        if (candidate / ".github").is_dir():
            return candidate
        candidate = candidate.parent
    return Path(__file__).resolve().parent.parent.parent


def _load_config() -> dict:
    """Load observability-config.json from the observability directory."""
    project_root = _find_project_root()
    config_candidates = [
        project_root / ".github" / "observability" / "observability-config.json",
        Path(__file__).resolve().parent.parent / "observability" / "observability-config.json",
    ]
    for config_path in config_candidates:
        if config_path.exists():
            try:
                return json.loads(config_path.read_text())
            except (json.JSONDecodeError, OSError):
                pass
    return {}


CONFIG = _load_config()
PROJECT_ROOT = _find_project_root()

# ─── Derived Configuration ──────────────────────────────────────────────────

OBS_DIR = PROJECT_ROOT / CONFIG.get("observability_dir", ".github/observability")
PID_DIR = OBS_DIR / ".pids"
LOG_DIR = OBS_DIR / ".logs"
PROM_DATA_DIR = OBS_DIR / ".prom-data"
LOCAL_BIN_DIR = OBS_DIR / ".bin"
HOOK_STATE_DIR = OBS_DIR / ".hook-state"
HOOK_LOG_FILE = LOG_DIR / "observability-hook.log"
HOOK_FAILURE_FILE = HOOK_STATE_DIR / "observability_hook_last_failure.json"
HOOK_FAILURE_EVENTS_FILE = HOOK_STATE_DIR / "hook_failures.ndjson"

OTEL_CONFIG = OBS_DIR / "otel-collector-config.yml"
PROM_CONFIG = OBS_DIR / "prometheus" / "prometheus.yml"

PROJECT_NAME = CONFIG.get("project_name", "copilot-agents")
LOG_RETENTION = CONFIG.get("log_retention", 3)
TZ_NAME = CONFIG.get("timezone", "UTC")

ACTIVE_PIPELINE_STATUSES = set(CONFIG.get("active_pipeline_statuses", ["in_progress", "pending_finalization"]))
STALE_MARKER_MAX_AGE_SECS = CONFIG.get("stale_marker_max_age_secs", 300)

HEALTH_CHECKS = [
    (hc["name"], hc["url"])
    for hc in CONFIG.get("health_checks", [
        {"name": "OTel Collector", "url": "http://localhost:13133"},
        {"name": "Prometheus", "url": "http://localhost:9090/-/ready"},
    ])
]


# ─── Helpers ─────────────────────────────────────────────────────────────────

def log(msg: str):
    """Log to stderr and persist to a hook log file."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    line = f"[{PROJECT_NAME}/observability-hook {ts}] {msg}"
    print(line, file=sys.stderr)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(HOOK_LOG_FILE, "a") as f:
            f.write(f"{line}\n")
    except OSError:
        pass


def record_failure(event: str, message: str, details: dict | None = None):
    """Persist a hook failure marker and append to consolidated failure events."""
    payload = {
        "hook": "observability-hook",
        "event": event,
        "message": message,
        "details": details or {},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        "log_file": str(HOOK_LOG_FILE),
    }
    try:
        HOOK_STATE_DIR.mkdir(parents=True, exist_ok=True)
        HOOK_FAILURE_FILE.write_text(json.dumps(payload, indent=2))
        with open(HOOK_FAILURE_EVENTS_FILE, "a") as f:
            f.write(json.dumps(payload) + "\n")
        log(f"Failure marker written: {HOOK_FAILURE_FILE}")
    except OSError as e:
        log(f"WARNING: Failed to persist failure marker: {e}")


def clear_failure_marker(reason: str):
    """Clear the latest failure marker when hook health is restored."""
    try:
        if HOOK_FAILURE_FILE.exists():
            HOOK_FAILURE_FILE.unlink()
            log(f"Cleared failure marker ({reason})")
    except OSError as e:
        log(f"WARNING: Failed to clear failure marker: {e}")


def hook_response(event: str, context: str = "") -> dict:
    """Return a standard continue response, optionally with additionalContext."""
    if not context:
        return {"continue": True}
    return {
        "continue": True,
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        },
    }


def get_field(data: dict, *keys, default=""):
    """Get a field from a dict trying multiple key variants."""
    for key in keys:
        if key in data:
            return data[key]
    return default


def get_tracker_status(feature_id: str) -> str | None:
    """Read orchestration status from a tracker file if it exists.

    Looks for orchestration_tracker.md in the outputs directory structure.
    Returns None if no tracker is found (non-pipeline projects)."""
    # Try standard outputs locations
    candidates = [
        PROJECT_ROOT / ".github" / "agents" / "agents-workflow" / "outputs" / feature_id / "orchestration_tracker.md",
        PROJECT_ROOT / CONFIG.get("outputs_dir", "outputs") / feature_id / "orchestration_tracker.md",
    ]

    for tracker_file in candidates:
        if not tracker_file.exists():
            continue
        try:
            contents = tracker_file.read_text()
        except OSError:
            continue

        patterns = [
            r"(?im)^\s*[-*]?\s*\**status\**\s*\**\s*:\s*\**\s*([a-z_]+)\s*\**\s*$",
            r"(?im)^\s*\|\s*status\s*\|\s*([a-z_]+)\s*\|",
        ]
        for pattern in patterns:
            match = re.search(pattern, contents)
            if match:
                return match.group(1).strip().lower()

    return None


def remove_stale_active_markers(feature_id: str):
    """Best-effort cleanup for stale pipeline markers."""
    stale_candidates = [
        HOOK_STATE_DIR / "active_feature_id",
        HOOK_STATE_DIR / "pipeline_session_id",
    ]
    for marker in stale_candidates:
        try:
            if marker.exists():
                marker.unlink()
                log(f"Removed stale marker: {marker.name} (feature={feature_id})")
        except OSError as e:
            log(f"WARNING: Failed to remove stale marker {marker}: {e}")


def evaluate_active_marker_state() -> tuple[str, str | None, str | None, int | None]:
    """Evaluate active marker state.

    Returns: (state, feature_id, status, age_secs)
      - state='none'            → no active marker
      - state='active'          → marker exists and tracker says active
      - state='stale_status'    → marker exists but tracker status is terminal
      - state='unknown_recent'  → marker exists, status unknown, marker is recent
      - state='unknown_stale'   → marker exists, status unknown, marker is stale
    """
    active_file = HOOK_STATE_DIR / "active_feature_id"
    if not active_file.exists():
        return "none", None, None, None

    feature_id = active_file.read_text().strip()
    if not feature_id:
        return "none", None, None, None

    status = get_tracker_status(feature_id)
    if status in ACTIVE_PIPELINE_STATUSES:
        return "active", feature_id, status, None
    if status:
        return "stale_status", feature_id, status, None

    try:
        age_secs = max(0, int(time.time() - active_file.stat().st_mtime))
    except OSError:
        age_secs = STALE_MARKER_MAX_AGE_SECS + 1

    if age_secs <= STALE_MARKER_MAX_AGE_SECS:
        return "unknown_recent", feature_id, None, age_secs
    return "unknown_stale", feature_id, None, age_secs


def resolve_binary(name: str) -> str | None:
    """Resolve the full path to a binary, checking local .bin/ first, then PATH."""
    local_bin = LOCAL_BIN_DIR / name
    if local_bin.exists() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    try:
        result = subprocess.run(["which", name], capture_output=True, timeout=5)
        if result.returncode == 0:
            return result.stdout.decode().strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def is_running(name: str) -> bool:
    """Check if a process is running by its PID file."""
    pidfile = PID_DIR / f"{name}.pid"
    if pidfile.exists():
        try:
            pid = int(pidfile.read_text().strip())
            os.kill(pid, 0)
            return True
        except (ValueError, ProcessLookupError, PermissionError):
            pidfile.unlink(missing_ok=True)
    return False


def start_process(name: str, cmd: list[str], logfile: str) -> tuple[bool, str]:
    """Start a process in the background, save its PID."""
    PID_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    log_path = LOG_DIR / logfile
    _rotate_logs(logfile)

    child_env = os.environ.copy()
    if TZ_NAME != "UTC":
        child_env["TZ"] = TZ_NAME

    try:
        with open(log_path, "w") as lf:
            proc = subprocess.Popen(
                cmd, stdout=lf, stderr=subprocess.STDOUT,
                start_new_session=True, env=child_env,
            )
        pidfile = PID_DIR / f"{name}.pid"
        pidfile.write_text(str(proc.pid))
        return True, f"{name} started (PID {proc.pid})"
    except FileNotFoundError:
        return False, f"{cmd[0]} command not found"
    except Exception as e:
        return False, f"Failed to start {name}: {e}"


def _rotate_logs(logfile: str):
    """Rotate log files, keeping the last LOG_RETENTION runs."""
    log_path = LOG_DIR / logfile
    if not log_path.exists():
        return
    for i in range(LOG_RETENTION, 0, -1):
        older = LOG_DIR / f"{logfile}.{i}"
        newer = LOG_DIR / f"{logfile}.{i - 1}" if i > 1 else log_path
        if i == LOG_RETENTION and older.exists():
            older.unlink()
        if newer.exists():
            newer.rename(LOG_DIR / f"{logfile}.{i}")
    for extra in sorted(LOG_DIR.glob(f"{logfile}.*")):
        try:
            idx = int(extra.suffix.lstrip('.'))
            if idx > LOG_RETENTION:
                extra.unlink()
        except ValueError:
            pass


def stop_process(name: str) -> tuple[bool, str]:
    """Stop a process by its PID file."""
    pidfile = PID_DIR / f"{name}.pid"
    if not pidfile.exists():
        return True, f"{name} is not running"
    try:
        pid = int(pidfile.read_text().strip())
        os.kill(pid, signal.SIGTERM)
        for _ in range(10):
            try:
                os.kill(pid, 0)
                time.sleep(0.2)
            except ProcessLookupError:
                break
        pidfile.unlink(missing_ok=True)
        return True, f"{name} stopped (PID {pid})"
    except (ValueError, ProcessLookupError):
        pidfile.unlink(missing_ok=True)
        return True, f"{name} was not running (stale PID)"
    except PermissionError:
        return False, f"Permission denied stopping {name}"


def health_check() -> list[tuple[str, bool]]:
    """Run health checks against all services."""
    import urllib.request
    results = []
    for name, url in HEALTH_CHECKS:
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5) as resp:
                results.append((name, resp.status == 200))
        except Exception:
            results.append((name, False))
    return results


# ─── Hook Event Handlers ────────────────────────────────────────────────────

def handle_session_start(hook_input: dict) -> dict:
    """SessionStart: ensure observability processes are running."""
    event_name = "SessionStart"
    log("SessionStart: checking observability stack...")

    # Self-heal stale markers from previous runs
    marker_state, marker_feature_id, marker_status, marker_age = evaluate_active_marker_state()
    if marker_state == "stale_status":
        log(f"SessionStart self-heal: stale marker for '{marker_feature_id}' (status '{marker_status}')")
        remove_stale_active_markers(marker_feature_id)
    elif marker_state == "unknown_stale":
        log(f"SessionStart self-heal: stale marker for '{marker_feature_id}' (age={marker_age}s)")
        remove_stale_active_markers(marker_feature_id)

    # Check binaries
    otelcol_path = resolve_binary("otelcol-contrib")
    prom_path = resolve_binary("prometheus")

    if not otelcol_path:
        message = "otelcol-contrib is not installed. Run: python3 .github/observability/scripts/install-deps.py"
        log("otelcol-contrib not found")
        record_failure(event_name, message)
        return hook_response(event_name, f"[Observability][FAILED] {message}")

    if not prom_path:
        message = "prometheus is not installed. Run: python3 .github/observability/scripts/install-deps.py"
        log("prometheus not found")
        record_failure(event_name, message)
        return hook_response(event_name, f"[Observability][FAILED] {message}")

    otelcol_running = is_running("otelcol")
    prom_running = is_running("prometheus")

    log(f"Resolved binaries: otelcol={otelcol_path}, prometheus={prom_path}")

    if otelcol_running and prom_running:
        log("Both processes already running")
        checks = health_check()
        healthy_count = sum(1 for _, ok in checks if ok)
        total = len(checks)
        for name, ok in checks:
            log(f"  {'✓' if ok else '✗'} {name}")
        if healthy_count < total:
            record_failure(event_name, "Stack running but degraded.", {"healthy": healthy_count, "total": total})
            return hook_response(event_name, f"[Observability][FAILED] Degraded ({healthy_count}/{total})")
        clear_failure_marker("SessionStart healthy")
        return hook_response(event_name, f"[Observability] Stack running ({healthy_count}/{total} healthy)")

    # Start OTel Collector
    started_services = []
    if not otelcol_running:
        if not OTEL_CONFIG.exists():
            message = f"Config not found: {OTEL_CONFIG}"
            record_failure(event_name, message)
            return hook_response(event_name, f"[Observability][FAILED] {message}")
        ok, msg = start_process("otelcol", [otelcol_path, f"--config={OTEL_CONFIG}"], "otelcol.log")
        log(msg)
        if not ok:
            record_failure(event_name, f"Failed to start OTel Collector: {msg}")
            return hook_response(event_name, f"[Observability][FAILED] {msg}")
        started_services.append("OTel Collector")
    else:
        started_services.append("OTel Collector (already running)")

    # Start Prometheus
    if not prom_running:
        PROM_DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not PROM_CONFIG.exists():
            message = f"Config not found: {PROM_CONFIG}"
            record_failure(event_name, message)
            return hook_response(event_name, f"[Observability][FAILED] {message}")
        ok, msg = start_process("prometheus", [
            prom_path,
            f"--config.file={PROM_CONFIG}",
            f"--storage.tsdb.path={PROM_DATA_DIR}",
            "--web.listen-address=:9090",
            "--storage.tsdb.retention.time=7d",
        ], "prometheus.log")
        log(msg)
        if not ok:
            record_failure(event_name, f"Failed to start Prometheus: {msg}")
            return hook_response(event_name, f"[Observability][FAILED] {msg}")
        started_services.append("Prometheus")
    else:
        started_services.append("Prometheus (already running)")

    # Wait and check health
    time.sleep(3)
    checks = health_check()
    healthy_count = sum(1 for _, ok in checks if ok)
    total = len(checks)
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")

    if healthy_count < total:
        message = f"Started but degraded ({healthy_count}/{total}). Check {HOOK_LOG_FILE}."
        record_failure(event_name, message, {"services": started_services})
        return hook_response(event_name, f"[Observability][FAILED] {message}")

    clear_failure_marker("SessionStart healthy")
    return hook_response(
        event_name,
        f"[Observability] Stack started ({healthy_count}/{total} healthy). "
        "Prometheus :9090, OTel Collector :4317/:4318",
    )


def handle_stop(hook_input: dict) -> dict:
    """Stop: shut down observability processes when pipeline ends.

    Only stops if there is no active pipeline running (checked via active_feature_id
    marker and tracker status)."""
    event_name = "Stop"
    log("Stop: checking if pipeline is still active...")

    marker_state, feature_id, status, age_secs = evaluate_active_marker_state()
    if marker_state == "active":
        log(f"Pipeline '{feature_id}' status '{status}' — keeping stack running")
        return hook_response(
            event_name,
            f"[Observability] Pipeline '{feature_id}' active — stack kept running.",
        )

    if marker_state == "stale_status":
        log(f"Stale marker for '{feature_id}' (status '{status}')")
        remove_stale_active_markers(feature_id)
    elif marker_state == "unknown_recent":
        log(f"Pipeline marker '{feature_id}' recent ({age_secs}s) — keeping stack running")
        return hook_response(
            event_name,
            f"[Observability] Pipeline '{feature_id}' marker recent — stack kept running.",
        )
    elif marker_state == "unknown_stale":
        log(f"Stale marker for '{feature_id}' (age={age_secs}s)")
        remove_stale_active_markers(feature_id)

    log("No active pipeline — shutting down observability stack...")

    stopped = []
    stop_failures = []
    for name in ["otelcol", "prometheus"]:
        if is_running(name):
            ok, msg = stop_process(name)
            log(msg)
            if ok:
                stopped.append(name)
            else:
                stop_failures.append(f"{name}: {msg}")
        else:
            log(f"{name} is not running")

    if stop_failures:
        message = "; ".join(stop_failures)
        record_failure(event_name, "Failed to stop services.", {"failures": stop_failures})
        return hook_response(event_name, f"[Observability][FAILED] {message}")

    if stopped:
        log(f"Stopped: {', '.join(stopped)}")

    clear_failure_marker("Stop clean shutdown")
    return {"continue": True}


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    try:
        raw_input = sys.stdin.read()
        hook_input = json.loads(raw_input) if raw_input.strip() else {}
    except json.JSONDecodeError as e:
        log(f"ERROR: Failed to parse hook input: {e}")
        record_failure("Unknown", f"Failed to parse hook input: {e}")
        print(json.dumps({"continue": True}))
        return

    event = get_field(hook_input, "hookEventName", "hook_event_name", "event")
    log(f"Event: {event}")

    try:
        if event == "SessionStart":
            result = handle_session_start(hook_input)
        elif event == "Stop":
            result = handle_stop(hook_input)
        else:
            log(f"Ignoring event: {event}")
            result = {"continue": True}
    except Exception as e:
        record_failure(event or "Unknown", f"Unhandled exception: {e}")
        log(f"ERROR: Unhandled exception: {e}")
        result = hook_response(event or "Unknown", f"[Observability][FAILED] Hook crashed: {e}")

    print(json.dumps(result))


if __name__ == "__main__":
    main()
