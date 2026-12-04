#!/usr/bin/env bash
# ==============================================================================
# Sortyx 2.0 — Raspberry Pi OS Kiosk Auto-Start Launcher
# ==============================================================================
# Starts the FastAPI backend, built frontend preview, and fullscreen Chromium
# kiosk with PipeWire/PulseAudio environment variables intact.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="${SCRIPT_DIR}/backend"
FRONTEND_DIR="${SCRIPT_DIR}/frontend"

echo "=========================================================="
echo " Starting Sortyx 2.0 Smart Waste Management System"
echo " Working directory: ${SCRIPT_DIR}"
echo "=========================================================="

# Export display & user PipeWire/PulseAudio environment BEFORE launching backend & browser
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [ -S "${XDG_RUNTIME_DIR}/bus" ] && [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
    export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
fi
export PULSE_SERVER="${PULSE_SERVER:-unix:${XDG_RUNTIME_DIR}/pulse/native}"

# Prevent display sleep / screensaver on Raspberry Pi OS
xset s off 2>/dev/null || true
xset -dpms 2>/dev/null || true
xset s noblank 2>/dev/null || true

BACKEND_PID=""
FRONTEND_PID=""
cleanup() {
    kill ${BACKEND_PID:-} ${FRONTEND_PID:-} 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# 1. Prepare Python Virtual Environment & Start FastAPI Backend
echo "[1/3] Starting Sortyx 2.0 FastAPI Backend..."
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/scripts/ensure_rpi_venv.sh"
sortyx_prepare_venv "${SCRIPT_DIR}"

cd "${BACKEND_DIR}"
"${SORTYX_VENV_PYTHON}" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 &
BACKEND_PID=$!
echo "Backend started (PID: ${BACKEND_PID})"

echo "Waiting for backend API on port 8000..."
MAX_WAIT=30
WAIT_COUNT=0
until curl -fsS http://localhost:8000/api/status >/dev/null 2>&1 || [ "${WAIT_COUNT}" -eq "${MAX_WAIT}" ]; do
    sleep 1
    WAIT_COUNT=$((WAIT_COUNT + 1))
done

if [ "${WAIT_COUNT}" -eq "${MAX_WAIT}" ]; then
    echo "Warning: Backend took longer than expected, proceeding..."
else
    echo "Backend is live and responding."
fi

# 2. Ensure Native ARM64 Node Modules & Built Production Bundle, Then Serve Preview
echo "[2/3] Starting Frontend Server on port 5173..."
cd "${FRONTEND_DIR}"
bash "${SCRIPT_DIR}/scripts/run_frontend.sh" &
FRONTEND_PID=$!
echo "Frontend started (PID: ${FRONTEND_PID})"

echo "Waiting for frontend server on port 5173..."
FE_WAIT=0
until curl -fsS http://localhost:5173 >/dev/null 2>&1 || [ "${FE_WAIT}" -eq 30 ]; do
    sleep 1
    FE_WAIT=$((FE_WAIT + 1))
done

# 3. Launch Chromium in Fullscreen Kiosk Mode
echo "[3/3] Opening Chromium Fullscreen Kiosk..."
CHROME_BIN=""
for b in chromium-browser chromium google-chrome; do
    if command -v "$b" >/dev/null 2>&1; then
        CHROME_BIN="$b"
        break
    fi
done

if [ -n "${CHROME_BIN}" ]; then
    PROFILE_DIR="${HOME}/.config/sortyx-kiosk-profile"
    mkdir -p "${PROFILE_DIR}"
    if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -S "${XDG_RUNTIME_DIR}/${WAYLAND_DISPLAY}" ]; then
        OZONE_FLAGS="--ozone-platform=wayland --enable-features=WaylandWindowDecorations"
    else
        OZONE_FLAGS="--ozone-platform=x11"
    fi
    "${CHROME_BIN}" \
        ${OZONE_FLAGS} \
        --kiosk \
        --start-fullscreen \
        --noerrdialogs \
        --disable-infobars \
        --disable-session-crashed-bubble \
        --disable-restore-session-state \
        --disable-features=TranslateUI \
        --check-for-update-interval=31536000 \
        --autoplay-policy=no-user-gesture-required \
        --enable-speech-dispatcher \
        --overscroll-history-navigation=0 \
        --disable-pinch \
        --no-first-run \
        --password-store=basic \
        --use-mock-keychain \
        --user-data-dir="${PROFILE_DIR}" \
        "http://localhost:5173"
else
    echo "Chromium not found in PATH. Open http://localhost:5173 in your browser."
    wait "${FRONTEND_PID}"
fi
