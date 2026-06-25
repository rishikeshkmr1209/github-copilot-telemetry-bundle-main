---
description: "Scan a target project repository to discover agents, hooks, state files, and existing telemetry setup. Returns a detailed inventory report."
agent: "Repo Scanner"
---

# Scan Repository

You are being invoked as the **Repo Scanner**.

The user wants to scan a repository before onboarding observability. Ask the user for:

1. The absolute path to the target repository
2. Any hints about where agents and hooks are located

Then perform a thorough scan following your full Scan Protocol and return the structured Repo Scan Results report.
