#!/usr/bin/env bash
# ==============================================================================
# Sortyx 2.0 — All-In-One Automated Setup & Run for Raspberry Pi OS
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "=========================================================="
echo " Setting up Sortyx 2.0 on Raspberry Pi OS..."
echo " Directory: ${SCRIPT_DIR}"
echo "=========================================================="

# 1. Install system prerequisites (Python, build headers for ARM64 GPIO wheels, audio, camera, browser)
echo "[1/5] Installing Raspberry Pi OS system packages..."
sudo apt update
sudo apt install -y \
  python3-venv python3-pip python3-dev build-essential swig liblgpio-dev \
  nodejs npm i2c-tools python3-smbus v4l-utils curl mpv ffmpeg

if ! command -v chromium >/dev/null 2>&1 && ! command -v chromium-browser >/dev/null 2>&1; then
  sudo apt install -y chromium || sudo apt install -y chromium-browser || true
fi

# 2. Enable I2C interface for PCA9685 servos
echo "[2/5] Enabling I2C bus..."
sudo raspi-config nonint do_i2c 0 2>/dev/null || true

# 3. Setup / validate Python Backend Virtual Environment with Raspberry Pi OS dependencies
echo "[3/5] Setting up Raspberry Pi OS Python backend venv..."
cd "${SCRIPT_DIR}"
chmod +x scripts/*.sh autostart/*.sh start_sortyx.sh 2>/dev/null || true

# shellcheck disable=SC1091
source "${SCRIPT_DIR}/scripts/ensure_rpi_venv.sh"
sortyx_prepare_venv "${SCRIPT_DIR}"
"${SORTYX_VENV_PYTHON}" -m pip install --upgrade pip
"${SORTYX_VENV_PYTHON}" -m pip install -r "${SCRIPT_DIR}/backend/requirements-rpi.txt"

# Configure backend/.env & frontend/.env for physical Raspberry Pi hardware
if [ ! -f "${SCRIPT_DIR}/backend/.env" ] && [ -f "${SCRIPT_DIR}/backend/.env.example" ]; then
  cp "${SCRIPT_DIR}/backend/.env.example" "${SCRIPT_DIR}/backend/.env"
fi
if [ -f "${SCRIPT_DIR}/backend/.env" ]; then
  sed -i 's/^SIMULATION_MODE=true$/SIMULATION_MODE=false/g' "${SCRIPT_DIR}/backend/.env"
  if ! grep -q '^CAMERA_BACKEND=' "${SCRIPT_DIR}/backend/.env"; then
    echo 'CAMERA_BACKEND=v4l2' >> "${SCRIPT_DIR}/backend/.env"
  fi
fi

if [ ! -f "${SCRIPT_DIR}/frontend/.env" ] && [ -f "${SCRIPT_DIR}/frontend/.env.example" ]; then
  cp "${SCRIPT_DIR}/frontend/.env.example" "${SCRIPT_DIR}/frontend/.env"
fi

# 4. Install Linux ARM64 Frontend Packages & Build Production Assets
echo "[4/5] Setting up Frontend for Raspberry Pi OS..."
cd "${SCRIPT_DIR}/frontend"
if [ -f "package-lock.json" ]; then
  npm ci --no-audit --no-fund || npm install --no-audit --no-fund
else
  npm install --no-audit --no-fund
fi
npm run build

# 5. Launch Application
echo "[5/5] Launching Sortyx 2.0 (Backend, Frontend Preview, and Kiosk)..."
cd "${SCRIPT_DIR}"
exec ./start_sortyx.sh
