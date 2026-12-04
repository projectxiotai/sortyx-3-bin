#!/usr/bin/env bash
# ==============================================================================
# Sortyx 2.0 — Raspberry Pi Autostart Installer (systemd + kiosk)
# ==============================================================================
# Run once on the Raspberry Pi:
#   chmod +x autostart/install_autostart.sh
#   sudo bash autostart/install_autostart.sh
#
# This installs and enables:
#   - sortyx-backend.service  : FastAPI backend (background, detection/classification)
#   - sortyx-frontend.service : Frontend web server (Vite preview)
#   - sortyx-kiosk.service    : Chromium fullscreen kiosk at http://localhost:5173
# ==============================================================================
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo bash autostart/install_autostart.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
UNIT_SRC_DIR="${SCRIPT_DIR}/deploy/systemd"
UNIT_DST_DIR="/etc/systemd/system"

echo "=========================================================="
echo " Installing Sortyx 2.0 services"
echo " Project dir : ${SCRIPT_DIR}"
echo " Run user    : ${RUN_USER}"
echo "=========================================================="

# Make launcher scripts executable
chmod +x "${SCRIPT_DIR}/scripts/run_backend.sh" \
         "${SCRIPT_DIR}/scripts/run_frontend.sh" \
         "${SCRIPT_DIR}/scripts/run_kiosk.sh" \
         "${SCRIPT_DIR}/start_sortyx.sh" 2>/dev/null || true

install -d -m 755 "${UNIT_DST_DIR}"

for svc in sortyx-backend.service sortyx-frontend.service sortyx-kiosk.service; do
  src="${UNIT_SRC_DIR}/${svc}"
  dst="${UNIT_DST_DIR}/${svc}"
  if [[ ! -f "${src}" ]]; then
    echo "Missing unit template: ${src}"
    exit 1
  fi
  sed -e "s|__PROJECT_DIR__|${SCRIPT_DIR}|g" \
      -e "s|__USER__|${RUN_USER}|g" \
      "${src}" > "${dst}"
  echo "✓ Installed ${dst}"
done

systemctl daemon-reload
systemctl enable sortyx-backend.service sortyx-frontend.service sortyx-kiosk.service

# Start services now (kiosk needs graphical session; on headless boot it will retry)
systemctl restart sortyx-backend.service || true
systemctl restart sortyx-frontend.service || true
systemctl restart sortyx-kiosk.service || true

echo ""
echo "=========================================================="
echo " Sortyx 2.0 autostart installed."
echo " - Backend : systemctl status sortyx-backend"
echo " - Frontend: systemctl status sortyx-frontend"
echo " - Kiosk   : systemctl status sortyx-kiosk"
echo " On boot: backend/frontend run in background and Chromium opens"
echo "          fullscreen at http://localhost:5173 (idle video plays)."
echo "=========================================================="
