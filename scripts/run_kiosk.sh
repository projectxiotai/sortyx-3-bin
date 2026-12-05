#!/usr/bin/env bash
set -euo pipefail

URL="${1:-http://localhost:5173}"

# Prevent display sleep / blanking and ensure user DBus/audio sockets are reachable
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"
export PULSE_SERVER="${PULSE_SERVER:-unix:${XDG_RUNTIME_DIR}/pulse/native}"

# Disable screen blanking for both X11 and Wayland
xset s off 2>/dev/null || true
xset -dpms 2>/dev/null || true
xset s noblank 2>/dev/null || true
# Wayland: use wlr-randr or similar if available, but Chromium handles this via flags

# Wait for frontend to be reachable
echo "Waiting for Sortyx frontend at ${URL}..."
for i in $(seq 1 120); do
  if curl -fsS "${URL}" >/dev/null 2>&1; then
    echo "Frontend is ready."
    break
  fi
  sleep 2
done

CHROME_BIN=""
for b in chromium-browser chromium google-chrome google-chrome-stable; do
  if command -v "$b" >/dev/null 2>&1; then
    CHROME_BIN="$b"
    break
  fi
done

if [ -z "${CHROME_BIN}" ]; then
  echo "Chromium/Chrome not found. Install with: sudo apt install -y chromium-browser || sudo apt install -y chromium"
  exit 1
fi

PROFILE_DIR="${HOME}/.config/sortyx-kiosk-profile"
mkdir -p "${PROFILE_DIR}"

# Detect Wayland vs X11 session
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -S "${XDG_RUNTIME_DIR}/${WAYLAND_DISPLAY}" ]; then
  echo "Starting Chromium on Wayland..."
  OZONE_FLAGS="--ozone-platform=wayland --enable-features=WaylandWindowDecorations"
else
  echo "Starting Chromium on X11..."
  OZONE_FLAGS="--ozone-platform=x11"
fi

exec "${CHROME_BIN}" \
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
  --enable-gpu-rasterization \
  --ignore-gpu-blocklist \
  --disable-dev-shm-usage \
  --disable-smooth-scrolling \
  --renderer-process-limit=2 \
  --password-store=basic \
  --use-mock-keychain \
  --user-data-dir="${PROFILE_DIR}" \
  "${URL}"