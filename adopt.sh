#!/usr/bin/env bash
###############################################################################
# adopt.sh — Install the observability bundle into a target project
#
# Usage:
#   ./adopt.sh /path/to/your/project
#   ./adopt.sh /path/to/your/project --install-binaries
#   ./adopt.sh /path/to/your/project --dry-run
#
# This script copies the bundle's hooks, configs, scripts, and .gitignore
# into the target project's .github/ directory structure.
#
# Part of the copilot-agents-observability bundle.
###############################################################################
set -euo pipefail

BUNDLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ─── Parse arguments ─────────────────────────────────────────────────────────

TARGET=""
INSTALL_BINARIES=false
DRY_RUN=false

for arg in "$@"; do
  case "$arg" in
    --install-binaries) INSTALL_BINARIES=true ;;
    --dry-run) DRY_RUN=true ;;
    -*) echo "Unknown option: $arg"; exit 1 ;;
    *) TARGET="$arg" ;;
  esac
done

if [[ -z "$TARGET" ]]; then
  echo "Usage: $0 <target-project-path> [--install-binaries] [--dry-run]"
  echo ""
  echo "Installs the copilot-agents-observability bundle into the target project."
  echo ""
  echo "Options:"
  echo "  --install-binaries  Also download otelcol-contrib and prometheus binaries"
  echo "  --dry-run           Show what would be copied without making changes"
  exit 1
fi

TARGET="$(cd "$TARGET" && pwd)"

if [[ ! -d "$TARGET" ]]; then
  echo "ERROR: Target directory does not exist: $TARGET"
  exit 1
fi

echo "========================================"
echo " Observability Bundle — Adoption"
echo "========================================"
echo ""
echo "  Source:  $BUNDLE_DIR"
echo "  Target:  $TARGET"
echo ""

# ─── Helper ──────────────────────────────────────────────────────────────────

copy_file() {
  local src="$1"
  local dest="$2"
  local label="${3:-}"

  if [[ "$DRY_RUN" == true ]]; then
    echo "  [DRY-RUN] $src → $dest"
    return
  fi

  mkdir -p "$(dirname "$dest")"

  if [[ -f "$dest" ]]; then
    echo "  ⚠ EXISTS (skipped): $dest"
    return
  fi

  cp "$src" "$dest"
  echo "  ✓ Copied: $dest"
}

# ─── Copy observability configs ─────────────────────────────────────────────

echo "Copying observability configuration..."
copy_file "$BUNDLE_DIR/config/otel-collector-config.yml" \
  "$TARGET/.github/observability/otel-collector-config.yml"
copy_file "$BUNDLE_DIR/config/prometheus.yml" \
  "$TARGET/.github/observability/prometheus/prometheus.yml"
copy_file "$BUNDLE_DIR/.gitignore" \
  "$TARGET/.github/observability/.gitignore"

# ─── Copy example config ────────────────────────────────────────────────────

echo ""
echo "Copying example configuration..."
copy_file "$BUNDLE_DIR/observability-config.example.json" \
  "$TARGET/.github/observability/observability-config.json"

# ─── Copy scripts ───────────────────────────────────────────────────────────

echo ""
echo "Copying management scripts..."
for script in install-deps.py start.sh stop.sh status.sh; do
  copy_file "$BUNDLE_DIR/scripts/$script" \
    "$TARGET/.github/observability/scripts/$script"
done

# Make shell scripts executable
if [[ "$DRY_RUN" != true ]]; then
  chmod +x "$TARGET/.github/observability/scripts/"*.sh 2>/dev/null || true
fi

# ─── Copy hooks ──────────────────────────────────────────────────────────────

echo ""
echo "Copying hooks..."
for hook in observability-hook.py otel-hook.py hook-failure-report.py; do
  copy_file "$BUNDLE_DIR/hooks/$hook" \
    "$TARGET/.github/hooks/$hook"
done

# ─── Copy example files ─────────────────────────────────────────────────────

echo ""
echo "Copying examples..."
copy_file "$BUNDLE_DIR/config/hooks.json.example" \
  "$TARGET/.github/hooks/hooks.json.example"
copy_file "$BUNDLE_DIR/config/vscode-settings.json.example" \
  "$TARGET/.vscode/settings.json.example"

# ─── Install binaries ───────────────────────────────────────────────────────

if [[ "$INSTALL_BINARIES" == true ]]; then
  echo ""
  echo "Installing binaries..."
  if [[ "$DRY_RUN" == true ]]; then
    echo "  [DRY-RUN] Would run install-deps.py"
  else
    python3 "$TARGET/.github/observability/scripts/install-deps.py"
  fi
fi

# ─── Summary ─────────────────────────────────────────────────────────────────

echo ""
echo "========================================"
echo " Adoption Complete"
echo "========================================"
echo ""
echo "Next steps:"
echo ""
echo "  1. Edit .github/observability/observability-config.json"
echo "     - Set project_name, agent_prefixes, model_cost_rates"
echo ""
echo "  2. Merge hooks.json.example into .github/hooks/hooks.json"
echo "     (or rename if no existing hooks.json)"
echo ""
echo "  3. Add VS Code OTel settings to .vscode/settings.json:"
echo "     - github.copilot.chat.otel.enabled: true"
echo "     - github.copilot.chat.otel.otlpEndpoint: http://localhost:4318"
echo ""
echo "  4. Install binaries (if not done):"
echo "     python3 .github/observability/scripts/install-deps.py"
echo ""
echo "  5. Start the stack:"
echo "     .github/observability/scripts/start.sh"
echo ""
