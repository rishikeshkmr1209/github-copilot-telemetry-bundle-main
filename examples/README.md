# Observability Bundle — Examples

This directory contains complete, ready-to-use examples showing how to integrate the observability bundle into your own VS Code Copilot agent pipeline.

## Contents

| File | Description |
|------|-------------|
| `generic-orchestrator.agent.md` | A generic orchestrator agent with full observability integration — hooks config, subagent invocation, failure handling, finalization |
| `example-analyzer.agent.md` | Example worker agent: analyzes requirements |
| `example-builder.agent.md` | Example worker agent: implements code changes |
| `example-verifier.agent.md` | Example worker agent: verifies implementation |
| `pipeline-config.json` | Example pipeline configuration with model assignments and pipeline variants |
| `hooks.json` | Ready-to-use hooks.json with observability hooks wired in |

## How to Use

1. **Copy** the files you need into your project's `.github/agents/` directory
2. **Customize** the agent names, descriptions, and prompt templates to match your workflow
3. **Onboard** by running the `onboard` prompt from the bundle workspace in Copilot Chat — the setup agent installs the observability infrastructure automatically
4. **Wire** the hooks — the setup agent creates or merges `hooks.json` for you during onboarding

## Key Patterns Demonstrated

### Observability Hook Integration
- `SessionStart` and `Stop` hooks manage the OTel Collector + Prometheus lifecycle
- `PreToolUse` and `PostToolUse` hooks capture per-agent metrics baselines and deltas
- Hooks fire automatically on every `runSubagent` call — no manual metric collection needed

### Hook Failure Handling
- Conditional hook bootstrap: only re-initialize if failure markers or dead processes are detected
- Hook failure diagnostics via `hook-failure-report.py` during finalization
- User-facing failure surfacing with retry/abort options

### Pipeline Initialization & Cleanup
- Stale hook state cleanup before pipeline start
- `active_feature_id` registration for hook→output correlation
- Full state cleanup during finalization

### Finalization Protocol
- Hook failure report generation and user notification
- Orchestration tracker update with final metrics
- Hook state cleanup
- Final pipeline summary with telemetry references
