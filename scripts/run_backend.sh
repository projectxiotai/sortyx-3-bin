#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${SCRIPT_DIR}/backend"

# shellcheck disable=SC1091
source "${SCRIPT_DIR}/scripts/ensure_rpi_venv.sh"
sortyx_prepare_venv "${SCRIPT_DIR}"

cd "${BACKEND_DIR}"

export PYTHONUNBUFFERED=1
USER_UID="$(id -u)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/${USER_UID}}"
if [ -S "${XDG_RUNTIME_DIR}/bus" ] && [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
  export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
fi
if [ -z "${PULSE_SERVER:-}" ]; then
  export PULSE_SERVER="unix:${XDG_RUNTIME_DIR}/pulse/native"
fi

# Invoke python -m uvicorn directly so relocated .venv paths never break shebangs
exec "${SORTYX_VENV_PYTHON}" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
