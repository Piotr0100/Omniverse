#!/usr/bin/env bash
# check-prereqs.sh - Verify hardware and software for the DSX Blueprint.
set -euo pipefail

pass() { printf '  \033[0;32mOK\033[0m    %s\n' "$*"; }
fail() { printf '  \033[0;31mFAIL\033[0m  %s\n' "$*"; FAILED=1; }
warn() { printf '  \033[0;33mWARN\033[0m  %s\n' "$*"; }

FAILED=0

# --- OS -----------------------------------------------------------------
if [[ -r /etc/os-release ]]; then
  . /etc/os-release
  case "${ID}:${VERSION_ID}" in
    ubuntu:22.04|ubuntu:24.04) pass "OS: ${PRETTY_NAME}";;
    ubuntu:*)                  warn "OS: ${PRETTY_NAME} (only 22.04/24.04 are supported)";;
    *)                         fail "OS: ${PRETTY_NAME} - Ubuntu 22.04 or 24.04 required";;
  esac
else
  fail "Cannot read /etc/os-release"
fi

# --- RAM ----------------------------------------------------------------
RAM_GB=$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo)
if (( RAM_GB >= 60 )); then
  pass "RAM: ${RAM_GB} GB"
else
  warn "RAM: ${RAM_GB} GB (64 GB recommended)"
fi

# --- Disk ---------------------------------------------------------------
DISK_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
if (( DISK_GB >= 1000 )); then
  pass "Disk: ${DISK_GB} GB free on /"
else
  warn "Disk: ${DISK_GB} GB free on / (1 TB recommended)"
fi

# --- GPU / driver -------------------------------------------------------
if command -v nvidia-smi >/dev/null 2>&1; then
  DRIVER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)
  GPU=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)
  pass "GPU: ${GPU} (driver ${DRIVER})"
  if dpkg --compare-versions "${DRIVER}" ge "570.169" 2>/dev/null; then
    pass "Driver >= 570.169"
  else
    warn "Driver ${DRIVER} < 570.169 - upgrade recommended"
  fi
else
  fail "nvidia-smi not found - NVIDIA driver required"
fi

# --- Tooling ------------------------------------------------------------
for cmd in git curl; do
  if command -v "${cmd}" >/dev/null 2>&1; then
    pass "${cmd} available"
  else
    fail "${cmd} not installed"
  fi
done

if command -v git-lfs >/dev/null 2>&1; then
  pass "git-lfs available"
else
  warn "git-lfs missing - install-deps.sh will add it"
fi

if command -v docker >/dev/null 2>&1; then
  pass "docker $(docker --version | awk '{print $3}' | tr -d ,)"
else
  warn "docker missing - install-deps.sh will add it"
fi

if command -v node >/dev/null 2>&1; then
  NODE_MAJOR=$(node -v | sed 's/^v\([0-9]*\).*/\1/')
  if (( NODE_MAJOR >= 20 )); then
    pass "node $(node -v)"
  else
    warn "node $(node -v) < 20 - install-deps.sh will upgrade"
  fi
else
  warn "node missing - install-deps.sh will add Node 20.x"
fi

exit "${FAILED}"
