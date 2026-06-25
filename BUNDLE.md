---
name: Copilot Agents — Observability Bundle
description: Plug-and-play OpenTelemetry + Prometheus observability package for VS Code Copilot agent pipelines — delivers per-agent metrics collection, cost tracking, latency analysis, and team-level HTML reporting with zero manual instrumentation. One install command, any agent architecture.
authors:
  - Vamsi Krishna Hari <vamsikrishna_hari@epam.com>
---


## Summary

**See exactly what your AI agents cost, how long they take, and where the tokens go — without changing a single line of agent code.**

The Copilot Agents Observability Bundle is a reusable, vendor-neutral telemetry package that turns any VS Code Copilot agent pipeline into a fully instrumented system. Drop it into a project — orchestrator-subagent, agent-to-agent handoff, or single agent — and get per-agent cost tracking, token breakdowns, tool usage analytics, latency percentiles, and team-level HTML dashboards out of the box.

Modern AI agent pipelines are expensive and opaque. Teams run multi-agent orchestrations costing $5–$50 per ticket, but have no visibility into which agent consumed what, which model is over-priced, or where tool calls dominate wall-clock time. This bundle closes that gap with automatic, non-intrusive telemetry that hooks into the VS Code Copilot event system.

---

## What it does

- **Automatic per-agent metrics.** Tokens (input/output/cache), cost (by model), duration, tool usage count and latency, LLM call p50/p95, TTFT — all collected via PreToolUse/PostToolUse hooks without touching agent code.
- **Three aggregation levels.** Ticket/Pipeline, Session, or Agent-level telemetry — pick the granularity that fits your workflow.
- **Any agent architecture.** Works with Orchestrator→Subagent, Agent-to-Agent Handoff, and Single Agent patterns. The setup agent auto-detects and configures accordingly.
- **Interactive setup agent.** An AI-powered installer that interviews you, scans your repo, and produces a tailored configuration — no manual config editing required.
- **Team-level reporting.** Generate self-contained HTML dashboards with per-team tabs, sprint filtering, cost breakdowns by model, agent phase coverage, and tool usage charts.
- **Non-intrusive.** Hooks fire automatically; agents don't know they're being observed. Hook failures are isolated and never block the pipeline.
- **Resumable and idempotent.** Filesystem-based state (marker files, PIDs) means crashes or restarts pick up cleanly. Starting already-running processes is a no-op.

---

## Why teams use it

- **Cost visibility.** Know exactly how much each ticket costs before the invoice arrives. Break down spend by model, agent, and pipeline phase.
- **Performance tuning.** Identify the slowest agents, the most expensive model calls, and the tools that dominate wall-clock time. Use p50/p95 latency data to spot regressions.
- **Budget control.** Set model cost rates and track cumulative spend across sprints. Compare actual vs. expected token consumption.
- **Team dashboards.** Share HTML reports across the team — no server required. Filter by sprint, team, or date range. Upload to Git or SharePoint.
- **Audit trail.** Every pipeline run produces a JSON telemetry report (source of truth) and a markdown summary. Incremental — never overwrites previous data.
- **Zero friction.** One install command, five minutes to first metrics. No code changes to existing agents. Works with any repo that has a package manager.

---

## Getting started

### Pre-requisites

- **VS Code** with GitHub Copilot Chat
- **Python 3.9+**
- **macOS or Linux** (arm64 or amd64)
- **This bundle repo** cloned locally
- **Target agent repo** cloned locally

### Onboarding via Prompts

The bundle ships with ready-to-use prompt files under `.github/prompts/`. Open the Copilot Chat panel and run:

| Prompt | What it does |
|--------|--------------|
| `onboard` | Full guided onboarding — interviews you, scans your repo, installs & configures everything |
| `scan-repo` | Scan a target repo to preview agents, hooks, and existing setup before installing |
| `verify-setup` | Check health of an installed observability stack |
| `setup-reports` | Add team-level / project-level HTML report generation after initial install |

#### Quick Start

1. Open this bundle workspace in VS Code
2. Open Copilot Chat and run the `onboard` prompt
3. Answer the setup questions (workspace path, agent pattern, aggregation level, etc.)
4. The agent scans your repo, installs the telemetry stack, and presents next steps

### Verify

```bash
# Check binary health
.github/observability/scripts/status.sh

# Start the stack
.github/observability/scripts/start.sh

# Run your agents — telemetry is collected automatically

# View telemetry
cat outputs/<feature_id>/<feature_id>_telemetry_report.json
```

---

## Components

### Entry-point Agent

| Agent | What it does |
|-------|---------------|
| `Observability Setup Agent` | Interactive orchestrator — interviews customer, scans repo, delegates to subagents, produces tailored telemetry setup. |

### Subagents

| Agent | What it does |
|-------|---------------|
| `Repo Scanner` | Read-only scan of customer's repo — discovers agents, hooks, state files, VS Code settings, and existing observability setup. |
| `Telemetry Configurator` | Installs the bundle — reads source configs/hooks/scripts, creates them in the target, generates observability-config.json, wires hooks, updates VS Code settings. |
| `Report Generator Setup` | Creates team-level report generator script, team/sprint config templates, and reporting documentation. |

### Onboarding Prompts

| Prompt | What it does |
|--------|--------------|
| `onboard` | Full guided onboarding — invokes the Observability Setup Agent for end-to-end install |
| `scan-repo` | Standalone repo scan — preview agents, hooks, and existing setup before installing |
| `verify-setup` | Health check an installed observability stack |
| `setup-reports` | Add team/project-level HTML report generation after initial install |

### Hooks (installed into target project)

| Hook | What it does |
|------|---------------|
| `observability-hook.py` | Process lifecycle manager — starts/stops OTel Collector and Prometheus. Idempotent, checks PIDs and health endpoints. |
| `otel-hook.py` | Per-agent metrics collector — captures baseline on PreToolUse, computes delta on PostToolUse, writes JSON/Markdown reports. |
| `hook-failure-report.py` | Failure diagnostics — aggregates hook failure markers and log tails for post-pipeline inspection. |

### Management Scripts

| Script | What it does |
|--------|---------------|
| `install-deps.py` | Downloads otelcol-contrib and prometheus binaries for the current OS/arch. |
| `start.sh` | Starts the observability stack (OTel Collector + Prometheus). |
| `stop.sh` | Stops the stack gracefully via PID files. |
| `status.sh` | Health check — verifies processes, ports, and service endpoints. |

### Configuration

| File | What it does |
|------|---------------|
| `observability-config.json` | Central config — project name, agent prefixes, model cost rates, aggregation level, paths, timezone. |
| `otel-collector-config.yml` | OTel Collector pipelines — OTLP receivers, batch processing, Prometheus exporter. |
| `prometheus.yml` | Prometheus scrape config — targets the OTel Collector metrics endpoint. |

---

## Architecture

```
┌──────────────────────┐
│   VS Code + Copilot  │
│   Chat (OTel SDK)    │
└─────────┬────────────┘
          │ OTLP/HTTP :4318
          ▼
┌──────────────────────┐
│   OTel Collector     │──── Metrics ──▶  Prometheus :9090
│   (receive, process, │──── Traces  ──▶  stdout (debug)
│    export)           │
└──────────────────────┘
          ▲
          │ PreToolUse / PostToolUse
┌──────────────────────┐
│   otel-hook.py       │──── Baseline Δ ──▶ telemetry_report.json
│   (VS Code Hook)     │──── Per-agent  ──▶ telemetry_report.md
└──────────────────────┘
```

### Metrics Collected

| Metric | Type | Description |
|--------|------|-------------|
| `gen_ai.client.token.usage` | Histogram | Token counts (input/output) by model |
| `gen_ai.client.operation.duration` | Histogram | LLM call duration (seconds) |
| `copilot_chat.tool.call.count` | Counter | Tool invocations by name |
| `copilot_chat.tool.call.duration` | Histogram | Tool latency (ms) |
| `copilot_chat.agent.invocation.duration` | Histogram | Agent end-to-end duration |
| `copilot_chat.time_to_first_token` | Histogram | Time to first SSE token |

### Per-Agent KPIs

- Token consumption (input/output/cache) by model, by agent, by agent+model
- Cost estimate (USD) by model with configurable pricing rates
- Agent execution duration
- Tool call count and duration (by agent, by tool)
- LLM call latency percentiles (p50, p95)
- Time-to-first-token percentiles (p50, p95)
- Human wait time tracking (vscode_askQuestions)
- Pipeline-level aggregations (total cost, total duration, wall-clock time)

---

## APM Distribution

Build distributable archives for sharing the bundle:

```bash
# Build tar.gz + zip + sha256
bash apm/scripts/build-apm-package.sh

# Verify checksums and required contents
bash apm/scripts/verify-apm-package.sh
```

---

## Telemetry Output

### JSON Report (`<feature_id>_telemetry_report.json`)

The JSON report is the source of truth — incrementally updated after each agent run:

```json
{
  "feature_id": "TICKET-123",
  "service": "copilot-chat",
  "agents": [
    {
      "agent_name": "My Pipeline Builder",
      "duration_seconds": 300,
      "tokens": { "input": 15000, "output": 8000 },
      "cost": { "total_cost": 0.165 },
      "tool_usage": { "read_file": 12, "grep_search": 5 },
      "latency": { "llm_call_p50": "1.2", "llm_call_p95": "3.5" }
    }
  ],
  "pipeline_duration_seconds": 1200,
  "token_consumption_by_model": { ... },
  "cost_by_model": { ... }
}
```

### Markdown Report (`telemetry_report.md`)

Human-readable tables: per-agent KPIs, cost breakdown, tool usage, latency stats.

### HTML Dashboard (via Report Generator)

Self-contained HTML with:
- Team tabs, sprint filters
- Per-ticket KPI table
- Agent phase coverage matrix
- Cost/token/latency charts
- Tool usage distribution
