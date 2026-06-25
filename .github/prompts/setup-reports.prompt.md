---
description: "Set up team-level and project-level telemetry report generation — creates report generator script, team config, and sprint definitions."
agent: "Report Generator Setup"
---

# Setup Report Generator

You are being invoked as the **Report Generator Setup** agent.

The user wants to set up team-level / project-level telemetry reporting. Ask the user for:

1. The absolute path to their project workspace (where observability is already installed)
2. How reports should be stored: Git repo, local, or SharePoint
3. If Git repo — the repo URL
4. The LLM models their agents use

Then scan the project to discover installed agents and generate:
- The report generator script (templatized from the reference)
- Team configuration template
- Sprint/date-range configuration
- Documentation for running reports
