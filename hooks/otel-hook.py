#!/usr/bin/env python3
"""
otel-hook.py — VS Code Agent Hook for OpenTelemetry Metrics Collection

Handles PreToolUse, PostToolUse, and SessionStart hook events to collect
per-agent OTel metrics from Prometheus around each runSubagent invocation.

Configuration is loaded from observability-config.json in the observability
directory. Agent prefixes, pricing, and output paths are all configurable.

Input:  JSON via stdin (VS Code hook protocol)
Output: JSON via stdout (hook response)

Lifecycle:
  SessionStart                       → records session baseline
  PreToolUse  (tool_name=runSubagent) → records baseline metrics snapshot
  PostToolUse (tool_name=runSubagent) → queries metrics delta, writes telemetry
  Stop                                → session cleanup

Part of the copilot-agents-observability bundle.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import traceback
from pathlib import Path
from datetime import datetime, timezone, timedelta


# ─── Configuration Loading ──────────────────────────────────────────────────

def _find_project_root() -> Path:
    """Walk up from script location to find the project root."""
    candidate = Path(__file__).resolve().parent
    for _ in range(10):
        if (candidate / ".github").is_dir():
            return candidate
        candidate = candidate.parent
    return Path(__file__).resolve().parent.parent.parent


def _load_config() -> dict:
    """Load observability-config.json."""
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

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", CONFIG.get("prometheus_url", "http://localhost:9090"))
OTEL_SERVICE = os.environ.get("OTEL_SERVICE", "copilot-chat")
PROJECT_NAME = CONFIG.get("project_name", "copilot-agents")

OBS_DIR = PROJECT_ROOT / CONFIG.get("observability_dir", ".github/observability")
STATE_DIR = Path(os.environ.get("OTEL_HOOK_STATE_DIR", str(OBS_DIR / ".hook-state")))
LOG_DIR = OBS_DIR / ".logs"
HOOK_FAILURE_FILE = STATE_DIR / "otel_hook_last_failure.json"
HOOK_FAILURE_EVENTS_FILE = STATE_DIR / "hook_failures.ndjson"

# Configurable agent prefixes — empty list means track ALL runSubagent calls
PIPELINE_AGENT_PREFIXES = CONFIG.get("agent_prefixes", [])

# Feature ID resolution strategy
FEATURE_ID_SOURCE = CONFIG.get("feature_id_source", "auto")

# Human wait tracking
ENABLE_HUMAN_WAIT = CONFIG.get("enable_human_wait_tracking", True)

# Timezone for log timestamps
TZ_OFFSET_HOURS = 0
TZ_NAME = CONFIG.get("timezone", "UTC")
if TZ_NAME == "UTC":
    LOCAL_TZ = timezone.utc
else:
    # Simple offset parsing for common timezones
    _tz_offsets = {
        "Asia/Kolkata": 5.5, "IST": 5.5,
        "America/New_York": -5, "EST": -5, "EDT": -4,
        "America/Chicago": -6, "CST": -6, "CDT": -5,
        "America/Los_Angeles": -8, "PST": -8, "PDT": -7,
        "Europe/London": 0, "GMT": 0, "BST": 1,
        "Europe/Berlin": 1, "CET": 1, "CEST": 2,
    }
    TZ_OFFSET_HOURS = _tz_offsets.get(TZ_NAME, 0)
    LOCAL_TZ = timezone(timedelta(hours=TZ_OFFSET_HOURS))

LOG_RETENTION = CONFIG.get("log_retention", 3)

# Default model cost rates from config (can be overridden by env vars)
DEFAULT_MODEL_COST_RATES = CONFIG.get("model_cost_rates", {
    "claude-opus-4.6": {"input": 5.00, "output": 25.00},
    "claude-sonnet-4": {"input": 3.00, "output": 15.00},
    "gpt-4.1": {"input": 0.00, "output": 0.00},
    "gpt-4o-mini": {"input": 0.00, "output": 0.00},
})

# External pricing sources
_pricing_cfg = CONFIG.get("pricing_sources", {})
MODEL_PRICING_URL = os.environ.get("OTEL_MODEL_PRICING_URL", _pricing_cfg.get("url", "")).strip()
MODEL_PRICING_FILE = os.environ.get("OTEL_MODEL_PRICING_FILE", _pricing_cfg.get("file", "")).strip()
MODEL_PRICING_JSON = os.environ.get("OTEL_MODEL_PRICING_JSON", _pricing_cfg.get("json", "")).strip()

# Model pricing aliases for normalization
MODEL_PRICING_ALIASES: dict[str, str] = {}

# Active pricing table (populated at runtime)
MODEL_COST_RATES: dict[str, dict[str, float]] = {}
_UNKNOWN_PRICING_MODELS: set[str] = set()

# Metric fallback patterns
METRIC_FALLBACKS = {
    "copilot_gen_ai_client_token_usage_sum": [
        "gen_ai_client_token_usage_sum",
        "copilot_gen_ai_client_token_usage_total",
    ],
    "copilot_copilot_chat_tool_call_count_total": [
        "copilot_chat_tool_call_count_total",
        "gen_ai_tool_call_count_total",
    ],
    "copilot_copilot_chat_tool_call_duration_sum": [
        "copilot_chat_tool_call_duration_sum",
    ],
    "copilot_gen_ai_client_operation_duration_count": [
        "gen_ai_client_operation_duration_count",
    ],
    "copilot_gen_ai_client_operation_duration_bucket": [
        "gen_ai_client_operation_duration_bucket",
    ],
    "copilot_copilot_chat_time_to_first_token_bucket": [
        "copilot_chat_time_to_first_token_bucket",
    ],
    "copilot_copilot_chat_agent_invocation_duration_count": [
        "copilot_chat_agent_invocation_duration_count",
    ],
}

_resolved_metrics: dict[str, str] = {}
_log_file = None


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _init_file_logger():
    """Initialize the persistent file logger."""
    global _log_file
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "otel-hook.log"
    if log_path.exists():
        for i in range(LOG_RETENTION, 0, -1):
            older = LOG_DIR / f"otel-hook.log.{i}"
            newer = LOG_DIR / f"otel-hook.log.{i - 1}" if i > 1 else log_path
            if i == LOG_RETENTION and older.exists():
                older.unlink()
            if newer.exists():
                newer.rename(LOG_DIR / f"otel-hook.log.{i}")
        for extra in sorted(LOG_DIR.glob("otel-hook.log.*")):
            try:
                idx = int(extra.suffix.lstrip('.'))
                if idx > LOG_RETENTION:
                    extra.unlink()
            except ValueError:
                pass
    _log_file = open(log_path, "a")
    _log_file.write(f"\n{'='*80}\n")
    _log_file.write(f"otel-hook session started at {now_local()}\n")
    _log_file.write(f"{'='*80}\n")
    _log_file.flush()


def log(msg: str):
    """Log to stderr and to persistent file."""
    timestamp = now_local()
    formatted = f"[{PROJECT_NAME}/otel-hook {timestamp}] {msg}"
    print(formatted, file=sys.stderr)
    if _log_file:
        try:
            _log_file.write(f"{formatted}\n")
            _log_file.flush()
        except Exception:
            pass


def log_error(msg: str, exc: Exception | None = None):
    """Log an error with optional traceback."""
    log(f"ERROR: {msg}")
    if exc:
        tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
        for line in tb:
            log(f"  {line.rstrip()}")


def record_failure(event: str, message: str, details: dict | None = None):
    """Persist latest failure details."""
    payload = {
        "hook": "otel-hook",
        "event": event,
        "message": message,
        "details": details or {},
        "timestamp": now_utc(),
        "log_file": str(LOG_DIR / "otel-hook.log"),
    }
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        HOOK_FAILURE_FILE.write_text(json.dumps(payload, indent=2))
        with open(HOOK_FAILURE_EVENTS_FILE, "a") as f:
            f.write(json.dumps(payload) + "\n")
    except OSError as e:
        log(f"WARNING: Failed to write failure marker: {e}")


def clear_failure_marker(reason: str):
    """Clear latest failure marker."""
    try:
        if HOOK_FAILURE_FILE.exists():
            HOOK_FAILURE_FILE.unlink()
            log(f"Cleared failure marker ({reason})")
    except OSError:
        pass


def hook_response(event: str, context: str = "") -> dict:
    if not context:
        return {"continue": True}
    return {"continue": True, "hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}


def get_field(data: dict, *keys, default=""):
    for key in keys:
        if key in data:
            return data[key]
    return default


def now_local() -> str:
    return datetime.now(LOCAL_TZ).strftime("%Y-%m-%dT%H:%M:%S%z")


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_epoch() -> float:
    return time.time()


def is_pipeline_agent(agent_type: str) -> bool:
    """Check if this agent should be tracked.
    If agent_prefixes is empty, all agents are tracked."""
    if not agent_type:
        return False
    if not PIPELINE_AGENT_PREFIXES:
        return True
    return any(agent_type.startswith(prefix) for prefix in PIPELINE_AGENT_PREFIXES)


def safe_filename(name: str) -> str:
    return name.replace(" ", "_").replace("/", "_").replace(".", "_")


def normalize_model_name(model: str) -> str:
    if not model:
        return ""
    normalized = model.strip().lower().replace("_", "-")
    normalized = re.sub(r"\s+", "-", normalized)
    normalized = re.sub(r"[^a-z0-9.\-]", "-", normalized)
    normalized = re.sub(r"-+", "-", normalized).strip("-")
    return normalized


def resolve_pricing_model(model: str) -> str:
    normalized = normalize_model_name(model)
    if not normalized:
        return normalized
    if normalized in MODEL_PRICING_ALIASES:
        return MODEL_PRICING_ALIASES[normalized]
    return normalized


def http_get(url: str, timeout: int = 5) -> dict | None:
    import urllib.request
    import urllib.error
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        log(f"HTTP GET failed for {url}: {e}")
        return None


def _extract_pricing_map(raw: object) -> dict:
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("models"), dict):
        return raw["models"]
    return raw


def _coerce_pricing_map(raw: object, source_name: str) -> dict[str, dict[str, float]]:
    pricing_map = _extract_pricing_map(raw)
    if not pricing_map:
        return {}
    coerced: dict[str, dict[str, float]] = {}
    for model_name, rates in pricing_map.items():
        if not isinstance(rates, dict):
            continue
        try:
            input_rate = float(rates.get("input", 0))
            output_rate = float(rates.get("output", 0))
        except (TypeError, ValueError):
            continue
        canonical_model = resolve_pricing_model(str(model_name))
        if canonical_model:
            coerced[canonical_model] = {"input": input_rate, "output": output_rate}
    return coerced


def load_model_cost_rates() -> dict[str, dict[str, float]]:
    """Load model pricing from configured sources and merge over defaults."""
    rates = dict(DEFAULT_MODEL_COST_RATES)
    if MODEL_PRICING_FILE:
        try:
            raw = json.loads(Path(MODEL_PRICING_FILE).read_text())
            file_rates = _coerce_pricing_map(raw, f"file:{MODEL_PRICING_FILE}")
            if file_rates:
                rates.update(file_rates)
        except (OSError, json.JSONDecodeError) as e:
            log(f"WARNING: Failed to load pricing file: {e}")
    if MODEL_PRICING_JSON:
        try:
            raw = json.loads(MODEL_PRICING_JSON)
            json_rates = _coerce_pricing_map(raw, "env:OTEL_MODEL_PRICING_JSON")
            if json_rates:
                rates.update(json_rates)
        except json.JSONDecodeError as e:
            log(f"WARNING: Failed to parse pricing JSON: {e}")
    if MODEL_PRICING_URL:
        remote = http_get(MODEL_PRICING_URL)
        if remote:
            url_rates = _coerce_pricing_map(remote, f"url:{MODEL_PRICING_URL}")
            if url_rates:
                rates.update(url_rates)
    return rates


# ─── Prometheus Helpers ──────────────────────────────────────────────────────

def prom_query(query: str, ts: float | None = None) -> dict | None:
    import urllib.parse
    url = f"{PROMETHEUS_URL}/api/v1/query?query={urllib.parse.quote(query)}"
    if ts:
        url += f"&time={ts}"
    result = http_get(url)
    if result and result.get("status") == "error":
        log(f"Prometheus error: {result.get('error', 'unknown')} | query={query}")
        return None
    return result


def prom_scalar(query: str, ts: float | None = None) -> str:
    result = prom_query(query, ts)
    if not result:
        return "N/A"
    try:
        results = result.get("data", {}).get("result", [])
        if results:
            return results[0]["value"][1]
    except (KeyError, IndexError):
        pass
    return "N/A"


def prom_by_label(query: str, label: str, ts: float | None = None) -> list[tuple[str, str]]:
    result = prom_query(query, ts)
    if not result:
        return []
    try:
        results = result.get("data", {}).get("result", [])
        return [(r["metric"].get(label, "unknown"), r["value"][1])
                for r in sorted(results, key=lambda x: float(x["value"][1]), reverse=True)]
    except (KeyError, IndexError):
        return []


def resolve_metric(primary_name: str) -> str:
    return _resolved_metrics.get(primary_name, primary_name)


def discover_metrics() -> dict[str, list[str]]:
    """Discover all copilot-related metric names in Prometheus."""
    global _resolved_metrics
    result = prom_query('{__name__=~"copilot_.*"}')
    if not result:
        return {}
    metric_names: set[str] = set()
    try:
        for r in result.get("data", {}).get("result", []):
            name = r.get("metric", {}).get("__name__", "")
            if name:
                metric_names.add(name)
    except (KeyError, TypeError):
        return {}

    for primary, fallbacks in METRIC_FALLBACKS.items():
        if primary in metric_names:
            _resolved_metrics[primary] = primary
        else:
            resolved = False
            for fb in fallbacks:
                if fb in metric_names:
                    _resolved_metrics[primary] = fb
                    resolved = True
                    break
            if not resolved:
                _resolved_metrics[primary] = primary

    log(f"Metric discovery: {len(metric_names)} copilot metrics found")
    return {"found": sorted(metric_names)}


def discover_session_id() -> str | None:
    for metric in [resolve_metric("copilot_gen_ai_client_token_usage_sum"),
                   "copilot_gen_ai_client_operation_duration_count"]:
        result = prom_query(f'topk(1, {metric})')
        if result:
            try:
                results = result.get("data", {}).get("result", [])
                if results:
                    sid = results[0]["metric"].get("session_id")
                    if sid:
                        return sid
            except (KeyError, IndexError):
                continue
    return None


def load_or_discover_session_id() -> str:
    sid_file = STATE_DIR / "pipeline_session_id"
    if sid_file.exists():
        sid = sid_file.read_text().strip()
        if sid:
            return sid
    sid = discover_session_id() or ""
    if sid:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        sid_file.write_text(sid)
    return sid


def sid_filter(session_id: str) -> str:
    if session_id:
        return f',session_id="{session_id}"'
    return ""


def prom_tokens_by_model(sf: str = "", ts: float | None = None) -> dict[str, dict[str, str]]:
    metric = resolve_metric("copilot_gen_ai_client_token_usage_sum")
    result = prom_query(f"sum by (gen_ai_request_model, gen_ai_token_type) ({metric}{{{sf.lstrip(',')}}})", ts)
    if not result:
        return {}
    models: dict[str, dict[str, str]] = {}
    try:
        for r in result.get("data", {}).get("result", []):
            model = r["metric"].get("gen_ai_request_model", "unknown")
            token_type = r["metric"].get("gen_ai_token_type", "unknown")
            models.setdefault(model, {})[token_type] = r["value"][1]
    except (KeyError, IndexError):
        pass
    return models


def prom_tool_counts(sf: str = "", ts: float | None = None) -> dict[str, str]:
    metric = resolve_metric("copilot_copilot_chat_tool_call_count_total")
    result = prom_query(f"sum by (gen_ai_tool_name) ({metric}{{{sf.lstrip(',')}}})", ts)
    if not result:
        return {}
    tools: dict[str, str] = {}
    try:
        for r in result.get("data", {}).get("result", []):
            tools[r["metric"].get("gen_ai_tool_name", "unknown")] = r["value"][1]
    except (KeyError, IndexError):
        pass
    return tools


def prom_tool_duration_total(sf: str = "", ts: float | None = None) -> str:
    metric = resolve_metric("copilot_copilot_chat_tool_call_duration_sum")
    return prom_scalar(f"sum({metric}{{{sf.lstrip(',')}}})", ts)


def prom_tool_duration_by_tool(sf: str = "", ts: float | None = None) -> dict[str, str]:
    metric = resolve_metric("copilot_copilot_chat_tool_call_duration_sum")
    result = prom_query(f"sum by (gen_ai_tool_name) ({metric}{{{sf.lstrip(',')}}})", ts)
    if not result:
        return {}
    tools: dict[str, str] = {}
    try:
        for r in result.get("data", {}).get("result", []):
            tools[r["metric"].get("gen_ai_tool_name", "unknown")] = r["value"][1]
    except (KeyError, IndexError):
        pass
    return tools


def prom_llm_calls_by_model(sf: str = "", ts: float | None = None) -> dict[str, str]:
    metric = resolve_metric("copilot_gen_ai_client_operation_duration_count")
    result = prom_query(f"sum by (gen_ai_request_model) ({metric}{{{sf.lstrip(',')}}})", ts)
    if not result:
        return {}
    models: dict[str, str] = {}
    try:
        for r in result.get("data", {}).get("result", []):
            models[r["metric"].get("gen_ai_request_model", "unknown")] = r["value"][1]
    except (KeyError, IndexError):
        pass
    return models


# ─── Cost Computation ────────────────────────────────────────────────────────

def compute_cost(tokens: float, model: str, token_type: str) -> float:
    global MODEL_COST_RATES
    if not MODEL_COST_RATES:
        MODEL_COST_RATES = load_model_cost_rates()
    canonical_model = resolve_pricing_model(model)
    rates = MODEL_COST_RATES.get(canonical_model)
    if not rates:
        if canonical_model not in _UNKNOWN_PRICING_MODELS:
            _UNKNOWN_PRICING_MODELS.add(canonical_model)
            log(f"WARNING: No pricing for model '{model}' (canonical='{canonical_model}')")
        rates = {"input": 0.15, "output": 0.60}
    rate_per_million = rates.get(token_type, 0)
    return (tokens / 1_000_000) * rate_per_million


def compute_delta_numeric(baseline_val: str, current_val: str) -> float:
    try:
        b = float(baseline_val) if baseline_val not in ("N/A", "") else 0
        c = float(current_val) if current_val not in ("N/A", "") else 0
        return max(c - b, 0)
    except (ValueError, TypeError):
        return 0


def check_stack() -> bool:
    import urllib.request
    import urllib.error
    try:
        req = urllib.request.Request(f"{PROMETHEUS_URL}/-/ready")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


# ─── Feature ID Resolution ──────────────────────────────────────────────────

def find_feature_id(cwd: str) -> str | None:
    """Resolve active feature_id based on configured strategy."""
    # Strategy: file — read from state file
    fid_file = STATE_DIR / "active_feature_id"
    if fid_file.exists():
        try:
            fid = fid_file.read_text().strip()
            if fid:
                return fid
        except OSError:
            pass

    # Strategy: env — from environment variable
    if FEATURE_ID_SOURCE == "env" or not FEATURE_ID_SOURCE:
        env_fid = os.environ.get("FEATURE_ID", "").strip()
        if env_fid:
            return env_fid

    # Strategy: auto — scan outputs directories for latest tracker
    if FEATURE_ID_SOURCE in ("auto", "file"):
        candidates = [
            Path(cwd), Path(cwd).resolve(),
            *(p for p in Path(cwd).resolve().parents if (p / ".github").is_dir()),
            Path(__file__).resolve().parent.parent.parent,
        ]
        for root in candidates:
            # Check standard agent workflow outputs
            for outputs_rel in [
                ".github/agents/agents-workflow/outputs",
                CONFIG.get("outputs_dir", "outputs"),
            ]:
                outputs_dir = root / outputs_rel
                if outputs_dir.exists():
                    trackers = list(outputs_dir.glob("*/orchestration_tracker.md"))
                    if trackers:
                        latest = max(trackers, key=lambda p: p.stat().st_mtime)
                        return latest.parent.name

    return None


# ─── State Management ────────────────────────────────────────────────────────

def save_state(key: str, data: dict):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file = STATE_DIR / f"{safe_filename(key)}.json"
    try:
        state_file.write_text(json.dumps(data, indent=2))
    except OSError as e:
        log_error(f"Failed to save state to {state_file}", e)


def load_state(key: str) -> dict | None:
    state_file = STATE_DIR / f"{safe_filename(key)}.json"
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text())
            state_file.unlink()
            return data
        except json.JSONDecodeError as e:
            log_error(f"Corrupt state file {state_file}", e)
            state_file.unlink(missing_ok=True)
        except OSError as e:
            log_error(f"Failed to read state file {state_file}", e)
    return None


def parse_iso8601_utc(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ─── Baseline Capture ────────────────────────────────────────────────────────

def capture_baseline() -> dict:
    """Capture current metric values as a baseline for delta calculation."""
    baseline = {"timestamp": now_epoch(), "iso": now_utc()}
    if not check_stack():
        baseline["stack_available"] = False
        log("WARNING: Stack unavailable — baseline will have no metric data")
        return baseline

    baseline["stack_available"] = True

    if not _resolved_metrics:
        discover_metrics()

    session_id = load_or_discover_session_id()
    baseline["session_id"] = session_id
    sf = sid_filter(session_id)

    token_metric = resolve_metric("copilot_gen_ai_client_token_usage_sum")
    tool_count_metric = resolve_metric("copilot_copilot_chat_tool_call_count_total")
    agent_metric = resolve_metric("copilot_copilot_chat_agent_invocation_duration_count")

    baseline["tokens_input"] = prom_scalar(f"sum({token_metric}{{gen_ai_token_type='input'{sf}}})")
    baseline["tokens_output"] = prom_scalar(f"sum({token_metric}{{gen_ai_token_type='output'{sf}}})")
    baseline["tool_calls"] = prom_scalar(f"sum({tool_count_metric}{{{sf.lstrip(',')}}})")
    baseline["agent_invocations"] = prom_scalar(f"sum({agent_metric}{{{sf.lstrip(',')}}})")
    baseline["tokens_by_model"] = prom_tokens_by_model(sf)
    baseline["tool_counts_by_tool"] = prom_tool_counts(sf)
    baseline["tool_duration_total"] = prom_tool_duration_total(sf)
    baseline["tool_duration_by_tool"] = prom_tool_duration_by_tool(sf)
    baseline["llm_calls_by_model"] = prom_llm_calls_by_model(sf)

    return baseline


# ─── Telemetry Report Writing ───────────────────────────────────────────────

def resolve_outputs_dir(feature_id: str, cwd: str) -> Path:
    """Resolve the outputs directory for a feature."""
    cwd_path = Path(cwd).resolve()
    workspace_root = cwd_path
    for candidate in [cwd_path, *cwd_path.parents]:
        for outputs_rel in [
            ".github/agents/agents-workflow/outputs",
            CONFIG.get("outputs_dir", "outputs"),
        ]:
            if (candidate / outputs_rel).is_dir():
                workspace_root = candidate
                outputs_dir = workspace_root / outputs_rel / feature_id
                outputs_dir.mkdir(parents=True, exist_ok=True)
                return outputs_dir

    # Fallback
    workspace_root = Path(__file__).resolve().parent.parent.parent
    outputs_dir = workspace_root / CONFIG.get("outputs_dir", "outputs") / feature_id
    outputs_dir.mkdir(parents=True, exist_ok=True)
    return outputs_dir


def build_agent_json_entry(
    agent_name: str, start_iso: str, end_iso: str, duration_s: float,
    baseline: dict, stack_available: bool,
) -> dict:
    """Build a structured JSON entry for one agent run."""
    entry: dict = {
        "agent_name": agent_name,
        "start_time": start_iso,
        "end_time": end_iso,
        "duration_seconds": round(duration_s, 2),
        "stack_available": stack_available,
    }
    if not stack_available:
        return entry

    session_id = baseline.get("session_id", "")
    sf = sid_filter(session_id)
    entry["session_id"] = session_id

    # Token deltas
    token_metric = resolve_metric("copilot_gen_ai_client_token_usage_sum")
    cur_in = prom_scalar(f"sum({token_metric}{{gen_ai_token_type='input'{sf}}})")
    cur_out = prom_scalar(f"sum({token_metric}{{gen_ai_token_type='output'{sf}}})")
    delta_in = compute_delta_numeric(baseline.get("tokens_input", "N/A"), cur_in)
    delta_out = compute_delta_numeric(baseline.get("tokens_output", "N/A"), cur_out)
    entry["tokens"] = {"input": delta_in, "output": delta_out, "total": delta_in + delta_out}

    # Tokens by model
    cur_by_model = prom_tokens_by_model(sf)
    base_by_model = baseline.get("tokens_by_model", {})
    all_models = set(list(cur_by_model.keys()) + list(base_by_model.keys()))
    tokens_by_model = {}
    for model in sorted(all_models):
        cur = cur_by_model.get(model, {})
        base = base_by_model.get(model, {})
        d_in = compute_delta_numeric(base.get("input", "N/A"), cur.get("input", "N/A"))
        d_out = compute_delta_numeric(base.get("output", "N/A"), cur.get("output", "N/A"))
        if d_in > 0 or d_out > 0:
            tokens_by_model[model] = {"input": d_in, "output": d_out, "total": d_in + d_out}
    entry["tokens_by_model"] = tokens_by_model

    # Cost by model
    cost_by_model = {}
    agent_cost_in = agent_cost_out = 0
    for model, toks in tokens_by_model.items():
        c_in = compute_cost(toks["input"], model, "input")
        c_out = compute_cost(toks["output"], model, "output")
        cost_by_model[model] = {"input_cost": round(c_in, 6), "output_cost": round(c_out, 6), "total_cost": round(c_in + c_out, 6)}
        agent_cost_in += c_in
        agent_cost_out += c_out
    entry["cost_by_model"] = cost_by_model
    entry["cost"] = {"input_cost": round(agent_cost_in, 6), "output_cost": round(agent_cost_out, 6), "total_cost": round(agent_cost_in + agent_cost_out, 6)}

    # Tool usage
    cur_tools = prom_tool_counts(sf)
    base_tools = baseline.get("tool_counts_by_tool", {})
    tool_usage = {}
    tool_total = 0
    for tool in sorted(set(list(cur_tools.keys()) + list(base_tools.keys()))):
        delta = compute_delta_numeric(base_tools.get(tool, "0"), cur_tools.get(tool, "0"))
        if delta > 0:
            tool_usage[tool] = int(delta)
            tool_total += int(delta)
    entry["tool_usage"] = tool_usage
    entry["tool_usage_total"] = tool_total

    # Tool duration
    cur_dur_total = prom_tool_duration_total(sf)
    base_dur_total = baseline.get("tool_duration_total", "0")
    entry["tool_call_duration_total"] = round(compute_delta_numeric(base_dur_total, cur_dur_total), 2)

    cur_dur_by_tool = prom_tool_duration_by_tool(sf)
    base_dur_by_tool = baseline.get("tool_duration_by_tool", {})
    tool_dur = {}
    for tool in sorted(set(list(cur_dur_by_tool.keys()) + list(base_dur_by_tool.keys()))):
        delta = compute_delta_numeric(base_dur_by_tool.get(tool, "0"), cur_dur_by_tool.get(tool, "0"))
        if delta > 0:
            tool_dur[tool] = round(delta, 2)
    entry["tool_call_duration_by_tool"] = tool_dur

    # LLM calls
    cur_llm = prom_llm_calls_by_model(sf)
    base_llm = baseline.get("llm_calls_by_model", {})
    llm_calls = {}
    for model in sorted(set(list(cur_llm.keys()) + list(base_llm.keys()))):
        delta = compute_delta_numeric(base_llm.get(model, "0"), cur_llm.get(model, "0"))
        if delta > 0:
            llm_calls[model] = int(delta)
    entry["llm_calls_by_model"] = llm_calls

    # Latency percentiles
    window = max(int(duration_s), 30)
    sf_bare = sf.lstrip(',')
    op_dur = resolve_metric("copilot_gen_ai_client_operation_duration_bucket")
    ttft = resolve_metric("copilot_copilot_chat_time_to_first_token_bucket")
    entry["latency"] = {
        "llm_call_p50": prom_scalar(f"histogram_quantile(0.50, sum(rate({op_dur}{{{sf_bare}}}[{window}s])) by (le))"),
        "llm_call_p95": prom_scalar(f"histogram_quantile(0.95, sum(rate({op_dur}{{{sf_bare}}}[{window}s])) by (le))"),
        "ttft_p50": prom_scalar(f"histogram_quantile(0.50, sum(rate({ttft}{{{sf_bare}}}[{window}s])) by (le))"),
        "ttft_p95": prom_scalar(f"histogram_quantile(0.95, sum(rate({ttft}{{{sf_bare}}}[{window}s])) by (le))"),
    }

    return entry


def update_telemetry_json(outputs_dir: Path, feature_id: str, agent_entry: dict):
    """Incrementally update the telemetry JSON report."""
    json_file = outputs_dir / f"{feature_id}_telemetry_report.json"

    if json_file.exists():
        try:
            report = json.loads(json_file.read_text())
        except (json.JSONDecodeError, OSError):
            report = {}
    else:
        report = {}

    report.setdefault("feature_id", feature_id)
    report.setdefault("service", OTEL_SERVICE)
    report.setdefault("prometheus_url", PROMETHEUS_URL)
    report.setdefault("cost_rates", MODEL_COST_RATES)
    report.setdefault("agents", [])
    report.setdefault("human_interactions", [])

    entry_sid = agent_entry.get("session_id", "")
    if entry_sid and not report.get("session_id"):
        report["session_id"] = entry_sid

    if not report.get("pipeline_started_at"):
        report["pipeline_started_at"] = agent_entry.get("start_time", now_utc())

    report["agents"].append(agent_entry)
    report["last_updated"] = now_utc()

    # Recompute aggregations
    agents = report["agents"]
    total_duration = sum(a.get("duration_seconds", 0) for a in agents)
    report["pipeline_duration_seconds"] = round(total_duration, 2)
    report["total_agent_execution_seconds"] = round(total_duration, 2)

    human = report.get("human_interactions", [])
    total_human = sum(i.get("wait_duration_seconds", 0) for i in human)
    report["human_interaction_count"] = len(human)
    report["total_human_wait_seconds"] = round(total_human, 2)

    start_dt = parse_iso8601_utc(report.get("pipeline_started_at", ""))
    end_candidates = [parse_iso8601_utc(a.get("end_time", "")) for a in agents]
    end_candidates.extend(parse_iso8601_utc(i.get("end_time", "")) for i in human)
    end_candidates = [dt for dt in end_candidates if dt is not None]
    if start_dt and end_candidates:
        report["total_wall_clock_seconds"] = round((max(end_candidates) - start_dt).total_seconds(), 2)
    else:
        report["total_wall_clock_seconds"] = round(total_duration + total_human, 2)

    report["duration_by_agent"] = {a["agent_name"]: a.get("duration_seconds", 0) for a in agents}

    # Token aggregations
    tokens_by_agent = {}
    for a in agents:
        t = a.get("tokens", {})
        tokens_by_agent[a["agent_name"]] = {"input": t.get("input", 0), "output": t.get("output", 0), "total": t.get("total", 0)}
    report["token_consumption_by_agent"] = tokens_by_agent

    model_agg: dict[str, dict[str, float]] = {}
    for a in agents:
        for model, toks in a.get("tokens_by_model", {}).items():
            agg = model_agg.setdefault(model, {"input": 0, "output": 0, "total": 0})
            agg["input"] += toks.get("input", 0)
            agg["output"] += toks.get("output", 0)
            agg["total"] += toks.get("total", 0)
    report["token_consumption_by_model"] = model_agg

    # Cost aggregations
    cost_model_agg: dict[str, dict[str, float]] = {}
    for a in agents:
        for model, costs in a.get("cost_by_model", {}).items():
            agg = cost_model_agg.setdefault(model, {"input_cost": 0, "output_cost": 0, "total_cost": 0})
            agg["input_cost"] += costs.get("input_cost", 0)
            agg["output_cost"] += costs.get("output_cost", 0)
            agg["total_cost"] += costs.get("total_cost", 0)
    for model in cost_model_agg:
        for k in cost_model_agg[model]:
            cost_model_agg[model][k] = round(cost_model_agg[model][k], 6)
    report["cost_by_model"] = cost_model_agg

    cost_by_agent = {}
    for a in agents:
        c = a.get("cost", {})
        cost_by_agent[a["agent_name"]] = {"input_cost": c.get("input_cost", 0), "output_cost": c.get("output_cost", 0), "total_cost": c.get("total_cost", 0)}
    report["cost_by_agent"] = cost_by_agent

    p_in = sum(c.get("input_cost", 0) for c in cost_by_agent.values())
    p_out = sum(c.get("output_cost", 0) for c in cost_by_agent.values())
    report["pipeline_cost"] = {"input_cost": round(p_in, 6), "output_cost": round(p_out, 6), "total_cost": round(p_in + p_out, 6)}

    # Tool aggregations
    report["tool_call_duration_overall"] = round(sum(a.get("tool_call_duration_total", 0) for a in agents), 2)
    report["tool_usage_count_total"] = sum(a.get("tool_usage_total", 0) for a in agents)

    json_file.write_text(json.dumps(report, indent=2))
    log(f"Telemetry JSON updated → {json_file}")


def update_human_wait_json(outputs_dir: Path, feature_id: str, interaction_entry: dict):
    """Incrementally update telemetry JSON with human wait interactions."""
    json_file = outputs_dir / f"{feature_id}_telemetry_report.json"
    if json_file.exists():
        try:
            report = json.loads(json_file.read_text())
        except (json.JSONDecodeError, OSError):
            report = {}
    else:
        report = {}

    report.setdefault("feature_id", feature_id)
    report.setdefault("service", OTEL_SERVICE)
    report.setdefault("agents", [])
    report.setdefault("human_interactions", [])

    if not report.get("pipeline_started_at"):
        report["pipeline_started_at"] = interaction_entry.get("start_time", now_utc())

    report["human_interactions"].append(interaction_entry)
    report["last_updated"] = now_utc()

    interactions = report["human_interactions"]
    total_human = sum(i.get("wait_duration_seconds", 0) for i in interactions)
    report["human_interaction_count"] = len(interactions)
    report["total_human_wait_seconds"] = round(total_human, 2)

    json_file.write_text(json.dumps(report, indent=2))


def write_telemetry_entry(
    feature_id: str, agent_name: str, start_iso: str, end_iso: str,
    duration_s: float, baseline: dict, cwd: str,
) -> str:
    """Query current metrics, compute deltas, write MD + JSON report."""
    try:
        outputs_dir = resolve_outputs_dir(feature_id, cwd)
        stack_available = baseline.get("stack_available", False) and check_stack()

        agent_entry = build_agent_json_entry(agent_name, start_iso, end_iso, duration_s, baseline, stack_available)
        update_telemetry_json(outputs_dir, feature_id, agent_entry)

        # Write markdown report
        telemetry_file = outputs_dir / "telemetry_report.md"
        tokens = agent_entry.get("tokens", {})
        delta_in = f"{tokens.get('input', 0):,.0f}" if tokens else "N/A"
        delta_out = f"{tokens.get('output', 0):,.0f}" if tokens else "N/A"
        delta_tools = str(agent_entry.get("tool_usage_total", "N/A"))
        agent_cost = agent_entry.get("cost", {})

        def fmt_s(v):
            if v in ("N/A", "+Inf"):
                return "N/A"
            try:
                return f"{float(v):.2f}s"
            except (ValueError, TypeError):
                return v

        latency = agent_entry.get("latency", {})
        model_rows = "\n".join(
            f"| {m} | {t['input']:,.0f} | {t['output']:,.0f} |"
            for m, t in sorted(agent_entry.get("tokens_by_model", {}).items())
        ) or "| (no data) | — | — |"
        tool_rows = "\n".join(
            f"| {n} | {v} |"
            for n, v in sorted(agent_entry.get("tool_usage", {}).items(), key=lambda x: x[1], reverse=True)
        ) or "| (no data) | — |"
        cost_rows = "\n".join(
            f"| {m} | ${c['input_cost']:.4f} | ${c['output_cost']:.4f} | ${c['total_cost']:.4f} |"
            for m, c in sorted(agent_entry.get("cost_by_model", {}).items())
        ) or "| (no data) | — | — | — |"

        entry = f"""### Agent: {agent_name}

- **Window:** {start_iso} → {end_iso} ({duration_s:.0f}s)

| Metric | p50 | p95 |
|-|-|-|
| LLM Call Duration | {fmt_s(latency.get('llm_call_p50', 'N/A'))} | {fmt_s(latency.get('llm_call_p95', 'N/A'))} |
| Time to First Token | {fmt_s(latency.get('ttft_p50', 'N/A'))} | {fmt_s(latency.get('ttft_p95', 'N/A'))} |

| Type | Count |
|-|-|
| Input Tokens (Δ) | {delta_in} |
| Output Tokens (Δ) | {delta_out} |

| Model | Input (Δ) | Output (Δ) |
|-|-|-|
{model_rows}

| Tool | Invocations |
|-|-|
{tool_rows}

| Model | Input Cost | Output Cost | Total Cost |
|-|-|-|-|
{cost_rows}
| **Agent Total** | **${agent_cost.get('input_cost', 0):.4f}** | **${agent_cost.get('output_cost', 0):.4f}** | **${agent_cost.get('total_cost', 0):.4f}** |

---
"""

        if not telemetry_file.exists():
            header = f"""# OpenTelemetry Telemetry Report

- **Feature ID:** {feature_id}
- **Service:** {OTEL_SERVICE}
- **Prometheus:** {PROMETHEUS_URL}

---

"""
            telemetry_file.write_text(header)

        with open(telemetry_file, "a") as f:
            f.write(entry)

        return (
            f"📡 OTel [{agent_name}] dur={duration_s:.0f}s "
            f"tokens=Δ{delta_in}in/Δ{delta_out}out tools=Δ{delta_tools} "
            f"cost=${agent_cost.get('total_cost', 0):.4f}"
        )
    except Exception as e:
        log_error(f"Failed to write telemetry for {agent_name}", e)
        return f"⚠️ Telemetry write failed for {agent_name}: {e}"


# ─── Hook Event Handlers ────────────────────────────────────────────────────

def handle_pre_tool_use(hook_input: dict) -> dict:
    """PreToolUse: capture baseline when runSubagent is about to be called."""
    try:
        tool_name = get_field(hook_input, "tool_name", "toolName")

        # Human wait tracking
        if ENABLE_HUMAN_WAIT and tool_name in ("vscode/askQuestions", "vscode_askQuestions"):
            tool_use_id = get_field(hook_input, "tool_use_id", "toolUseId")
            cwd = get_field(hook_input, "cwd", default=os.getcwd())
            feature_id = find_feature_id(cwd)
            if feature_id and tool_use_id:
                save_state(f"ask_{tool_use_id}", {
                    "feature_id": feature_id,
                    "tool_use_id": tool_use_id,
                    "start_time": now_utc(),
                })
            return {"continue": True}

        if tool_name != "runSubagent":
            return {"continue": True}

        tool_input = get_field(hook_input, "tool_input", "toolInput", default={})
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except (json.JSONDecodeError, TypeError):
                tool_input = {}
        agent_name = get_field(tool_input, "agentName", "agent_name", "agent")
        tool_use_id = get_field(hook_input, "tool_use_id", "toolUseId")
        cwd = get_field(hook_input, "cwd", default=os.getcwd())

        log(f"PreToolUse/runSubagent: agent={agent_name}")

        feature_id = find_feature_id(cwd)
        baseline = capture_baseline()
        baseline["agent_type"] = agent_name
        baseline["tool_use_id"] = tool_use_id
        baseline["feature_id"] = feature_id
        baseline["cwd"] = cwd

        save_state(f"tooluse_{tool_use_id}", baseline)

        if not baseline.get("stack_available"):
            record_failure("PreToolUse", "Prometheus unavailable during baseline capture",
                         {"feature_id": feature_id, "tool_use_id": tool_use_id})
            return hook_response("PreToolUse", "[OTel][FAILED] Prometheus unavailable for baseline")

        clear_failure_marker("PreToolUse baseline captured")
        return {"continue": True}

    except Exception as e:
        log_error("PreToolUse handler crashed", e)
        record_failure("PreToolUse", f"Handler crashed: {e}")
        return hook_response("PreToolUse", f"[OTel][FAILED] Hook crashed: {e}")


def handle_post_tool_use(hook_input: dict) -> dict:
    """PostToolUse: compute metrics delta when runSubagent completes."""
    try:
        tool_name = get_field(hook_input, "tool_name", "toolName")

        # Human wait tracking
        if ENABLE_HUMAN_WAIT and tool_name in ("vscode/askQuestions", "vscode_askQuestions"):
            tool_use_id = get_field(hook_input, "tool_use_id", "toolUseId")
            cwd = get_field(hook_input, "cwd", default=os.getcwd())
            ask_state = load_state(f"ask_{tool_use_id}")
            if ask_state:
                start_iso = ask_state.get("start_time", now_utc())
                end_iso = now_utc()
                start_dt = parse_iso8601_utc(start_iso)
                end_dt = parse_iso8601_utc(end_iso)
                wait = (end_dt - start_dt).total_seconds() if start_dt and end_dt and end_dt >= start_dt else 0
                feature_id = ask_state.get("feature_id") or find_feature_id(cwd)
                if feature_id:
                    outputs_dir = resolve_outputs_dir(feature_id, cwd)
                    update_human_wait_json(outputs_dir, feature_id, {
                        "sequence": int(time.time() * 1000),
                        "tool_name": tool_name,
                        "start_time": start_iso,
                        "end_time": end_iso,
                        "wait_duration_seconds": round(wait, 2),
                    })
            return {"continue": True}

        if tool_name != "runSubagent":
            return {"continue": True}

        tool_input = get_field(hook_input, "tool_input", "toolInput", default={})
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except (json.JSONDecodeError, TypeError):
                tool_input = {}
        agent_name = get_field(tool_input, "agentName", "agent_name", "agent")
        tool_use_id = get_field(hook_input, "tool_use_id", "toolUseId")
        cwd = get_field(hook_input, "cwd", default=os.getcwd())

        log(f"PostToolUse/runSubagent: agent={agent_name}")

        baseline = load_state(f"tooluse_{tool_use_id}")
        if not baseline:
            log(f"WARNING: No baseline for tool_use_id={tool_use_id}")
            record_failure("PostToolUse", "No baseline found", {"tool_use_id": tool_use_id, "agent_name": agent_name})
            return hook_response("PostToolUse", "[OTel][FAILED] No baseline found for runSubagent")

        end_iso = now_utc()
        start_iso = baseline.get("iso", end_iso)
        duration_s = now_epoch() - baseline.get("timestamp", now_epoch())
        feature_id = baseline.get("feature_id") or find_feature_id(cwd)

        if not feature_id:
            record_failure("PostToolUse", "No feature_id", {"tool_use_id": tool_use_id, "agent_name": agent_name})
            return hook_response("PostToolUse", "[OTel][FAILED] Could not determine feature_id")

        summary = write_telemetry_entry(feature_id, agent_name, start_iso, end_iso, duration_s, baseline, cwd)
        log(summary)
        if baseline.get("stack_available"):
            clear_failure_marker("PostToolUse telemetry updated")
        return {"continue": True}

    except Exception as e:
        log_error("PostToolUse handler crashed", e)
        record_failure("PostToolUse", f"Handler crashed: {e}")
        return hook_response("PostToolUse", f"[OTel][FAILED] Hook crashed: {e}")


def handle_session_start(hook_input: dict) -> dict:
    """SessionStart: capture initial baseline."""
    try:
        cwd = get_field(hook_input, "cwd", default=os.getcwd())
        feature_id = find_feature_id(cwd)
        baseline = capture_baseline()
        baseline["feature_id"] = feature_id
        baseline["cwd"] = cwd
        save_state("session_baseline", baseline)
        log(f"Session baseline captured (feature={feature_id})")
        return {"continue": True}
    except Exception as e:
        log_error("SessionStart handler crashed", e)
        return {"continue": True}


def handle_stop(hook_input: dict) -> dict:
    """Stop: cleanup session state."""
    log("Stop: session cleanup")
    return {"continue": True}


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    _init_file_logger()

    global MODEL_COST_RATES
    MODEL_COST_RATES = load_model_cost_rates()

    try:
        raw_input = sys.stdin.read()
        hook_input = json.loads(raw_input) if raw_input.strip() else {}
    except json.JSONDecodeError as e:
        log(f"ERROR: Failed to parse hook input: {e}")
        record_failure("Unknown", f"Parse error: {e}")
        print(json.dumps({"continue": True}))
        return

    event = get_field(hook_input, "hookEventName", "hook_event_name", "event")
    log(f"Event: {event}")

    try:
        if event == "PreToolUse":
            result = handle_pre_tool_use(hook_input)
        elif event == "PostToolUse":
            result = handle_post_tool_use(hook_input)
        elif event == "SessionStart":
            result = handle_session_start(hook_input)
        elif event == "Stop":
            result = handle_stop(hook_input)
        else:
            result = {"continue": True}
    except Exception as e:
        record_failure(event or "Unknown", f"Unhandled exception: {e}")
        log_error(f"Unhandled exception in {event}", e)
        result = hook_response(event or "Unknown", f"[OTel][FAILED] Hook crashed: {e}")

    print(json.dumps(result))


if __name__ == "__main__":
    main()
