# Sortyx 2.0 — Setup Guide

## Development Setup (Laptop/Desktop)

### Prerequisites

- Python 3.11+ (3.12 recommended)
- Node.js 18+ and npm
- Git
- A webcam for local camera testing (optional but recommended)
- Supabase project credentials (for persistence features)
- Access to the configured Cloud Run classification endpoint (for AI classification)

### 1. Clone the repository

```bash
git clone <repository-url>
cd smart_3_bin_pmn
```

### 2. Backend setup

```bash
cd backend
python -m venv venv

# Windows (PowerShell)
.\venv\Scripts\Activate.ps1

# Linux/macOS
# source venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env` and set the required values (at minimum for normal operation):

| Variable | Description |
|----------|-------------|
| `AI_PROVIDER` | `CLOUD_RUN` |
| `CLOUD_RUN_ENDPOINT` | Cloud Run classification endpoint URL |
| `CLOUD_RUN_TIMEOUT` | Request timeout in seconds (default `15`) |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SECRET_KEY` | Supabase service-role/secret key (backend only) |
| `DEVICE_API_SECRET` | Device authentication secret |
| `DEVICE_CODE` | Kiosk device code matching `kiosks.device_code` in Supabase |

Recommended local development settings:

```env
CAMERA_SOURCE=WEBCAM
CAMERA_INDEX=0
SIMULATION_MODE=true
LOG_LEVEL=DEBUG
```

Start the backend:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3. Frontend setup

```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

Open `http://localhost:5173`.

### 4. Dependency notes (keep the install light)

- Install only `backend/requirements.txt` for development, or `backend/requirements-rpi.txt` on the Pi — never both sets of OpenCV distributions.
- Do **not** install `opencv-python` or `opencv-contrib-python` alongside `opencv-python-headless`; duplicate OpenCV installs bloat the environment and slow startup.
- `numpy` is capped at `<2.0.0` because MediaPipe 0.10.x wheels require NumPy 1.x — do not force-upgrade NumPy.
- Use a fresh virtual environment (`python -m venv venv`) and verify with `pip check` after installing.

### 5. Tests and checks

Backend tests:

```bash
cd backend
pytest
```

Frontend production build:

```bash
cd frontend
npm run build
```

---

## Raspberry Pi OS Deployment

### Prerequisites

- Raspberry Pi 4/5 with **Raspberry Pi OS (Bookworm / Trixie, 64-bit ARM64 recommended)**
- Python 3.11+ and Node.js 18+ / 20+ / 22+ installed
- Camera (USB webcam via V4L2 or Pi camera, depending on configuration)
- I2C enabled for PCA9685 servo control
- Proper external power supply for servos (do not power servos from Pi 5V rail)
- Configured wiring for HC-SR04 ultrasonic sensors and HX711 load cells as applicable

### 1. Prepare the system

Enable I2C and install Raspberry Pi OS system packages (including audio playback and ARM64 build headers):

```bash
sudo apt update
sudo apt install -y \
  python3-venv python3-pip python3-dev build-essential swig liblgpio-dev \
  nodejs npm i2c-tools python3-smbus v4l-utils curl mpv ffmpeg chromium
sudo raspi-config nonint do_i2c 0 || true
```

### 2. Configure backend environment

```bash
cd /path/to/smart_3_bin_mgrn/backend
cp .env.example .env
chmod 600 .env
```

Set deployment-specific values in `backend/.env`, including:

- `AI_PROVIDER=CLOUD_RUN`
- `CLOUD_RUN_ENDPOINT=...`
- `SUPABASE_URL=...`
- `SUPABASE_SECRET_KEY=...`
- `DEVICE_API_SECRET=...`
- `DEVICE_CODE=...` (must match a row in Supabase `kiosks.device_code`)
- Camera (`CAMERA_BACKEND=v4l2`), GPIO, ultrasonic, HX711, `BIN_MAX_WEIGHT_G_1..3`, and PCA9685 settings for your hardware
- `SIMULATION_MODE=false` only after wiring/configuration is verified

### 3. Install dependencies

Backend (Raspberry Pi OS — repo-root `.venv` recommended, used automatically by scripts):

```bash
cd /path/to/smart_3_bin_mgrn
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements-rpi.txt
```

Frontend (Raspberry Pi OS ARM64):

```bash
cd /path/to/smart_3_bin_mgrn/frontend
cp -n .env.example .env
npm ci
npm run build
```

### 4. Run services

Common options in this repository:

- `scripts/ensure_rpi_venv.sh` — validates/repairs relocated `.venv` symlinks or rebuilds `.venv` against `backend/requirements-rpi.txt`
- `scripts/run_backend.sh` — prepares `.venv`, exports PulseAudio/PipeWire env, and runs FastAPI via uvicorn on port 8000
- `scripts/run_frontend.sh` — verifies native ARM64 frontend binaries (auto-running `npm ci` if imported from another OS), rebuilds `dist/` if stale, and serves Vite preview on port 5173
- `scripts/run_kiosk.sh` — launches Chromium fullscreen kiosk (Wayland/X11 auto-detected)
- `start_sortyx.sh` — starts backend and built frontend preview, then opens Chromium kiosk
- `setup_and_run.sh` — all-in-one Raspberry Pi OS bootstrap script (installs apt packages, prepares `.venv`, configures `.env`, builds frontend, runs launcher)
- `deploy/systemd/*.service` + `autostart/install_autostart.sh` — install/start backend, frontend preview, and kiosk services via systemd

Choose the mode that matches your deployment. For production-like kiosk operation, prefer the built frontend (`npm run build`) served via preview/systemd rather than a dev server.

### 5. Hardware verification and calibration

- Keep `SIMULATION_MODE=true` while wiring and validating connections
- Verify I2C/PCA9685, camera, GPIO permissions, and sensor readings before enabling actuation
- Calibrate servo angles/channels and ultrasonic/HX711 values for your physical bins
- Use available diagnostics/calibration utilities in `scripts/` and backend hardware tooling as appropriate

---

## Configuration Notes

- **Backend runtime settings:** `backend/.env` (loaded by `backend/app/core/config.py`)
- **Frontend runtime settings:** `frontend/.env` (`VITE_*` variables)
- **Hardware/application YAML files:** `config/hardware*.yaml`, `config/application*.yaml` provide reference/configuration templates; runtime behavior is primarily driven by backend environment settings and code paths currently in use

---

## Troubleshooting

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for common issues (Cloud Run connectivity, Supabase configuration, camera/device access, sensors/servos, and frontend/backend startup).
