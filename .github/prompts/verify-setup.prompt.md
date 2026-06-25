---
description: "Check the health of an installed observability stack — verifies OTel Collector, Prometheus, hooks, and configuration."
agent: "Observability Setup Agent"
---

# Verify Observability Setup

The user wants to verify their observability installation. Do NOT run the full onboarding flow.

Instead:

1. Ask the user for the path to their project workspace
2. Check the following:
   - `<workspace>/.github/observability/` directory exists with required files
   - `<workspace>/.github/hooks/` has observability hooks installed
   - `<workspace>/.vscode/settings.json` has OTel settings enabled
   - `<workspace>/.github/observability/observability-config.json` exists and is valid
3. Run the status script if the stack is installed:
   ```bash
   <workspace>/.github/observability/scripts/status.sh
   ```
4. Report what's working and what's missing or misconfigured
5. Offer to fix any issues found
