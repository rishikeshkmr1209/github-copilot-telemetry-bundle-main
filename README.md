# Copilot Agents — Observability Bundle

Reusable OpenTelemetry + Prometheus observability package for VS Code Copilot agent pipelines. Drop this bundle into any project to get per-agent metrics collection, cost tracking, and telemetry reporting out of the box.

## What's Included

```
observability-bundle/
├── bundle.json                        # Manifest with versions, ports, config schema
├── BUNDLE.md                          # Bundle marketplace descriptor
├── observability-config.example.json  # Template configuration file
├── .github/
│   ├── agents/
│   │   ├── telemetry-setup.agent.md   # Main onboarding orchestrator agent
│   │   ├── repo-scanner.agent.md      # Repo discovery subagent
│   │   ├── telemetry-configurator.agent.md  # Installation subagent
│   │   └── report-generator-setup.agent.md  # Reporting setup subagent
│   └── prompts/
│       ├── onboard.prompt.md          # Full guided onboarding workflow
│       ├── scan-repo.prompt.md        # Repo scan before install
│       ├── verify-setup.prompt.md     # Health check installed stack
│       └── setup-reports.prompt.md    # Team-level reporting setup
├── config/
│   ├── otel-collector-config.yml      # OTel Collector pipelines & exporters
│   ├── prometheus.yml                 # Prometheus scrape configuration
│   ├── hooks.json.example             # Example hooks.json wiring
│   └── vscode-settings.json.example   # VS Code OTel settings
├── hooks/
│   ├── observability-hook.py          # Process lifecycle (start/stop otelcol + prometheus)
│   ├── otel-hook.py                   # Per-agent metric collection via PreToolUse/PostToolUse
│   └── hook-failure-report.py         # Failure marker aggregation for diagnostics
├── scripts/
│   ├── install-deps.py                # Download otelcol-contrib + prometheus binaries
│   ├── start.sh                       # Start the observability stack
│   ├── stop.sh                        # Stop the observability stack
│   └── status.sh                      # Health check
├── examples/
│   ├── README.md                      # Examples guide
│   ├── generic-orchestrator.agent.md  # Full orchestrator with observability integration
│   ├── example-analyzer.agent.md      # Example worker: requirement analysis
│   ├── example-builder.agent.md       # Example worker: code implementation
│   ├── example-verifier.agent.md      # Example worker: verification
│   ├── hooks.json                     # Ready-to-use hooks config
│   └── pipeline-config.json           # Pipeline config with model assignments
└── .gitignore                         # Runtime state directories to ignore
```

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
│   otel-hook.py       │──── Baseline Δ queries ──▶ telemetry_report.json
│   (VS Code Hook)     │──── Per-agent metrics   ──▶ telemetry_report.md
└──────────────────────┘
```

### Metrics Collected

| Metric | Type | Description |
|--------|------|-------------|
| `gen_ai.client.operation.duration` | Histogram | LLM call duration (seconds) |
| `gen_ai.client.token.usage` | Histogram | Token counts (input/output) |
| `copilot_chat.tool.call.count` | Counter | Tool invocations by name |
| `copilot_chat.tool.call.duration` | Histogram | Tool latency (ms) |
| `copilot_chat.agent.invocation.duration` | Histogram | Agent end-to-end duration |
| `copilot_chat.time_to_first_token` | Histogram | Time to first SSE token |

### Per-Agent KPIs (computed by otel-hook.py)

- Token consumption by model, by agent, by agent+model
- Agent execution duration
- Tool call count and duration (by agent, by tool)
- Cost estimate by model (input/output, configurable rates)
- LLM call latency percentiles (p50, p95)
- Time-to-first-token percentiles
- Human wait time tracking (vscode_askQuestions)
- Pipeline-level aggregations (total cost, total duration, wall-clock time)

## Quick Start

### Onboard via Agents (Recommended)

This bundle is designed to be onboarded through its built-in agents and prompts. Open this workspace in VS Code, then use Copilot Chat:

| Prompt | What it does |
|--------|--------------|
| `onboard` | Full guided setup — interviews you, scans your repo, installs & configures the telemetry stack |
| `scan-repo` | Preview a target repo's agents, hooks, and existing setup before installing |
| `verify-setup` | Check health of an installed observability stack |
| `setup-reports` | Add team-level / project-level HTML report generation |

#### First Run

1. Open this bundle workspace in VS Code
2. Open Copilot Chat and run the `onboard` prompt
3. Answer the setup questions (workspace path, agent pattern, aggregation level, reporting)
4. The agent scans your repo, installs the telemetry stack, and presents next steps

### Post-Install: Start & Use

After the agent completes installation:

```bash
# Install binaries
python3 .github/observability/scripts/install-deps.py

# Start the stack
.github/observability/scripts/start.sh

# Check health
.github/observability/scripts/status.sh

# Use Copilot agents normally — telemetry is collected automatically

# Stop when done
.github/observability/scripts/stop.sh
```

## Configuration Reference

All configuration is driven by `observability-config.json` placed in your project's `.github/observability/` directory.

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `project_name` | string | `"copilot-agents"` | Name used in log prefixes and report headers |
| `observability_dir` | string | `".github/observability"` | Relative path to the observability runtime directory |
| `hooks_dir` | string | `".github/hooks"` | Relative path where hooks are installed |
| `outputs_dir` | string | `"outputs/"` | Relative path for telemetry report output |
| `agent_prefixes` | string[] | `[]` | Agent name prefixes to track for telemetry. Empty = track all `runSubagent` calls |
| `feature_id_source` | string | `"auto"` | How to resolve feature_id: `"file"`, `"env"`, or `"auto"` |
| `model_cost_rates` | object | `{}` | Per-model token pricing: `{ "model": { "input": usd, "output": usd } }` |
| `prometheus_url` | string | `"http://localhost:9090"` | Prometheus query endpoint |
| `health_checks` | object[] | *auto* | Custom health check endpoints: `[{ "name": "...", "url": "..." }]` |
| `log_retention` | number | `3` | Number of log file rotations to keep |
| `timezone` | string | `"UTC"` | Timezone for log timestamps (e.g., `"Asia/Kolkata"`) |
| `active_pipeline_statuses` | string[] | `["in_progress", "pending_finalization"]` | Tracker statuses that indicate an active pipeline |
| `stale_marker_max_age_secs` | number | `300` | Max age before an unknown-status marker is considered stale |
| `enable_human_wait_tracking` | boolean | `true` | Track human wait time for `vscode_askQuestions` calls |
| `pricing_sources` | object | `{}` | External pricing: `{ "file": "...", "json": "...", "url": "..." }` |

### Environment Variable Overrides

| Variable | Overrides |
|----------|-----------|
| `PROMETHEUS_URL` | `prometheus_url` |
| `OTEL_SERVICE` | Service name in telemetry (default: `copilot-chat`) |
| `OTEL_MODEL_PRICING_FILE` | Path to pricing JSON file |
| `OTEL_MODEL_PRICING_JSON` | Inline pricing JSON string |
| `OTEL_MODEL_PRICING_URL` | Remote pricing JSON endpoint |
| `OTEL_HOOK_STATE_DIR` | Override hook state directory |

## Useful Prometheus Queries

```promql
# Average agent duration over last hour
sum(copilot_copilot_chat_agent_invocation_duration_sum) / sum(copilot_copilot_chat_agent_invocation_duration_count)

# Token usage rate (per minute)
sum(rate(copilot_gen_ai_client_token_usage_sum[5m])) * 60

# Top 5 most called tools
topk(5, sum by (gen_ai_tool_name) (copilot_copilot_chat_tool_call_count_total))

# Tool error rate
sum(rate(copilot_copilot_chat_tool_call_count_total{error_type!=""}[5m])) /
sum(rate(copilot_copilot_chat_tool_call_count_total[5m]))

# p95 LLM call duration by model
histogram_quantile(0.95, sum by (gen_ai_request_model, le) (rate(copilot_gen_ai_client_operation_duration_bucket[5m])))

# Cost estimate by model (requires custom recording rules)
sum by (gen_ai_request_model) (copilot_gen_ai_client_token_usage_sum)
```

## Telemetry Output

### JSON Report (`<feature_id>_telemetry_report.json`)

The JSON report is the source of truth, incrementally updated after each agent run:

```json
{
  "feature_id": "TICKET-123",
  "service": "copilot-chat",
  "agents": [
    {
      "agent_name": "My Agent",
      "start_time": "2026-05-28T10:00:00Z",
      "end_time": "2026-05-28T10:05:00Z",
      "duration_seconds": 300,
      "tokens": { "input": 15000, "output": 8000, "total": 23000 },
      "tokens_by_model": { "claude-sonnet-4": { "input": 15000, "output": 8000 } },
      "cost": { "input_cost": 0.045, "output_cost": 0.12, "total_cost": 0.165 },
      "tool_usage": { "read_file": 12, "grep_search": 5 },
      "tool_usage_total": 17,
      "latency": { "llm_call_p50": "1.2s", "llm_call_p95": "3.5s" }
    }
  ],
  "pipeline_cost": { "total_cost": 0.42 },
  "pipeline_duration_seconds": 900
}
```

### Markdown Report (`telemetry_report.md`)

Human-readable report with per-agent sections containing latency tables, token usage breakdowns, tool call summaries, and cost estimates.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| No metrics in Prometheus | Verify `github.copilot.chat.otel.enabled` is `true` and reload VS Code |
| Port 4318 conflict | Stop any other OTLP receiver: `lsof -i :4318` |
| Collector not starting | Check logs: `cat .github/observability/.logs/otelcol.log` |
| Prometheus not scraping | Verify targets: http://localhost:9090/targets |
| Stale PID files | Delete `.github/observability/.pids/` and restart |
| Hook not firing | Ensure hook is registered in `.github/hooks/hooks.json` |
| Missing telemetry for agent | Check `otel-hook.log` — agent name may not match `agent_prefixes` |
| N/A metrics everywhere | Run `status.sh` — stack may not be running |

## Security Notes

- OTel monitoring is **off by default** — no data emitted until explicitly enabled
- No prompt content captured by default — only metadata (model, tokens, durations)
- All data stays local — no phone-home
- Session IDs, model names, and token counts are not personally identifiable
- Pricing data is resolved locally — no external calls unless `OTEL_MODEL_PRICING_URL` is set

## Compatibility

- **VS Code:** 1.100+ with GitHub Copilot Chat extension
- **OS:** macOS (arm64, amd64), Linux (arm64, amd64)
- **Python:** 3.9+
- **OTel Collector:** 0.151.0 (bundled installer)
- **Prometheus:** 3.4.1 (bundled installer)

## References

- [VS Code: Monitor agent usage with OpenTelemetry](https://code.visualstudio.com/docs/copilot/guides/monitoring-agents)
- [OTel GenAI Semantic Conventions](https://github.com/open-telemetry/semantic-conventions/tree/main/docs/gen-ai)
- [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/)
- [Prometheus Documentation](https://prometheus.io/docs/)
