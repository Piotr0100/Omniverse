#!/usr/bin/env bash
# install.sh - Bootstrap a machine for the NVIDIA Omniverse DSX Blueprint.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BLUEPRINT_REPO="https://github.com/NVIDIA-Omniverse-blueprints/omniverse-dsx-blueprint-for-ai-factories.git"
BLUEPRINT_DIR="${SCRIPT_DIR}/blueprint"

log()  { printf '\033[1;34m[install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

log "Step 1/4 - Checking prerequisites"
"${SCRIPT_DIR}/scripts/check-prereqs.sh"

log "Step 2/4 - Installing system dependencies"
"${SCRIPT_DIR}/scripts/install-deps.sh"

log "Step 3/4 - Cloning DSX Blueprint"
if [[ -d "${BLUEPRINT_DIR}/.git" ]]; then
  log "Blueprint already cloned at ${BLUEPRINT_DIR} - pulling latest"
  git -C "${BLUEPRINT_DIR}" pull --ff-only
else
  git clone --depth=1 "${BLUEPRINT_REPO}" "${BLUEPRINT_DIR}"
fi

log "Step 4/4 - Creating .env from template if missing"
if [[ ! -f "${SCRIPT_DIR}/.env" ]]; then
  cp "${SCRIPT_DIR}/.env.example" "${SCRIPT_DIR}/.env"
  warn "Edit .env and set NVIDIA_API_KEY before running the blueprint."
fi

cat <<EOF

Install complete.

Next steps:
  1. Edit .env and set NVIDIA_API_KEY (get one from build.nvidia.com).
  2. source .env
  3. cd blueprint && ./repo.sh build          # first-time build
  4. In terminal 1:  ./run_streaming.sh       # Kit app (5-8 min first start)
  5. In terminal 2:  ./run_web.sh             # web portal
  6. Open the third URL printed by run_web.sh in your browser.
EOF
