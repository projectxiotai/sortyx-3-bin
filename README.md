# Sortyx 2.0 — AI-Powered Smart Waste Segregation System

<div align="center">

**Automated waste classification and sorting using AI, computer vision, and servo-controlled bins.**

</div>

---

## Overview

Sortyx 2.0 is a hardware-integrated waste segregation system designed for Raspberry Pi deployment with laptop/simulation support for development. It uses a camera with optional MediaPipe hand tracking to detect when waste is presented, sends the captured image to the Sortyx Cloud Run classification service, and opens the correct bin lid using PCA9685-controlled servo motors. Sorting events and sensor readings are synchronized to Supabase, with offline queueing for network interruptions.

### Waste Categories

| Bin | Category | Examples | Notes |
|-----|----------|----------|-------|
| 1 | **Glass/Metal** | Glass bottles, aluminium and steel cans, foil | Recyclable glass and metal items |
| 2 | **Recyclable** | Plastic bottles, paper, cardboard, clean containers | Recyclable paper/plastic/mixed dry waste |
| 3 | **Non-Recyclable** | Contaminated, mixed, or non-recyclable waste | Items that cannot be recycled in this flow |

### Key Features

- Real-time camera capture with hand/object presentation flow
- AI-powered waste classification via the configured Cloud Run endpoint (`glass_metal`, `recyclable`, `non_recyclable`)
- Three independently controlled servo-driven bin lids (PCA9685 channels `0`, `2`, `4`)
- **24/7 Waterproof Ultrasonic Fill Monitoring (20–40 cm calibration):** `40 cm` = `0%` empty, `20 cm` or closer = `100%` full, polled every 2s and pushed live over WebSocket (`%` + live `cm` distance on each bin card)
- **ESP32 UART Load Cell Bridge (115200 8N1):** Parses ESP32 JSON packets (`{"weight1":...,"weight2":...,"weight3":...,"total":...,"counter":...}`) and `W,<bin>,<raw>,<weight>` streams, displaying live grams/kg (and `%` when `BIN_MAX_WEIGHT_G` is set)
- State-machine-driven sorting workflow with WebSocket status updates
- Kiosk dashboard UI (Vite + TypeScript) with 3-bin monitoring cards and daily statistics (Total, Glass/Metal, Recyclable, Non-Recyclable)
- Supabase cloud persistence for kiosks, bins, waste events, and sensor readings
- Offline event queue for network resilience (in-memory, flushed on reconnect)
- Hazardous-material handling and safety-oriented sorting decisions
- Configurable hardware and environment-driven deployment settings
- Privacy-conscious image handling (frames processed in memory for classification)

---

## Architecture

```text
┌─────────────────────────────────────────────────┐
│                Kiosk Frontend UI                 │
│            Vite + TypeScript dashboard           │
└──────────────────┬──────────────────────────────┘
                   │ WebSocket + REST
┌──────────────────▼──────────────────────────────┐
│              FastAPI Backend (Python)             │
│  Camera / Hand Tracking / Classification /        │
│  Sorting State Machine / Hardware Services /      │
│  Supabase Sync                                    │
└───────┬──────────────┬──────────────┬───────────┘
        │              │              │
   ┌────▼────┐    ┌────▼────┐   ┌─────▼─────┐
   │ PCA9685 │    │ Sensors │   │ Supabase  │
   │ + Servos│    │ HC-SR04 │   │  Cloud    │
   │         │    │  HX711  │   │           │
   └─────────┘    └─────────┘   └───────────┘
                        │
                   ┌────▼────┐
                   │ Cloud   │
                   │ Run AI  │
                   └─────────┘
```

---

## Quick Start

### Prerequisites

- Python 3.11+ (3.12 recommended for Raspberry Pi deployments)
- Node.js 18+ and npm
- Git
- Supabase project (for cloud persistence)
- Reachable Sortyx/Cloud Run classification endpoint (for AI classification)

### 1. Clone and configure

```bash
git clone https://github.com/lohithvy/three-bin-final.git
cd three-bin-final

# Backend
cp backend/.env.example backend/.env
# Edit backend/.env with actual values (set SIMULATION_MODE=false on Raspberry Pi)

# Frontend
cp frontend/.env.example frontend/.env

# Optional config references/examples
cp config/hardware.example.yaml config/hardware.yaml
cp config/application.example.yaml config/application.yaml
```

### 2. Backend setup (Windows / Raspberry Pi OS)

```bash
# Windows (PowerShell)
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# Raspberry Pi OS
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements-rpi.txt
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

For headless audio fallback (`POST /api/audio/play`) and Raspberry Pi hardware access, run `./setup_and_run.sh` once or install system packages (`mpv`, `ffmpeg`, `i2c-tools`, `python3-smbus`, `liblgpio-dev`, `v4l-utils`, `chromium`).

### 3. Frontend setup (Windows / Raspberry Pi OS)

```bash
cd frontend
npm install
# Development server (http://localhost:5173)
npm run dev

# Or production build & preview (Raspberry Pi)
npm run build
npm run preview:rpi
```

### 4. Open the dashboard

Navigate to `http://localhost:5173` in your browser.

---

## Environment Variables

### Backend (`backend/.env`)

| Variable | Required | Description |
|----------|----------|-------------|
| `AI_PROVIDER` | Yes | AI provider (`CLOUD_RUN`) |
| `CLOUD_RUN_ENDPOINT` | Yes | Cloud Run classification API URL |
| `CLOUD_RUN_TIMEOUT` | No | Classification request timeout in seconds (default: `15`) |
| `SUPABASE_URL` | Yes | Supabase project URL |
| `SUPABASE_SECRET_KEY` | Yes | Supabase service-role/secret key (backend only) |
| `DEVICE_API_SECRET` | Yes | Device authentication secret |
| `DEVICE_CODE` | No | Kiosk device code matching `kiosks.device_code` in Supabase (default: `sortyx-bin-01`) |
| `CAMERA_SOURCE` | No | `WEBCAM` or `RASPBERRY_PI` (default: `WEBCAM`) |
| `CAMERA_INDEX` | No | Camera device index (default: `0`) |
| `SIMULATION_MODE` | No | `true` for laptop/simulated hardware; `false` on Raspberry Pi with real sensors (default: `true`) |
| `ULTRASONIC_EMPTY_CM` | No | Distance in cm when bin is empty (`0%`, default: `40`) |
| `ULTRASONIC_FULL_CM` | No | Distance in cm when bin is full (`100%`, default: `20`; `<= 20 cm` clamped to `100%`) |
| `SENSOR_READ_INTERVAL_S` | No | Background ultrasonic polling interval in seconds (default: `2`) |
| `ESP32_UART_ENABLED` | No | Enable ESP32 UART load cell stream (`true` / `false`) |
| `ESP32_UART_PORT` | No | Serial port (`/dev/ttyAMA0` or `/dev/ttyUSB0` on Pi; `COMx` on Windows) |
| `ESP32_UART_BAUD` | No | UART baud rate (default: `115200`) |
| `BIN_MAX_WEIGHT_G` | No | Optional max bin capacity in grams to compute weight `%` |
| `LOG_LEVEL` | No | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

See [`backend/.env.example`](backend/.env.example) for the complete list, including GPIO, ultrasonic, HX711, and PCA9685 settings.

### Frontend (`frontend/.env`)

| Variable | Required | Description |
|----------|----------|-------------|
| `VITE_API_URL` | Usually | Backend REST base URL (e.g. `http://localhost:8000`) |
| `VITE_WS_URL` | Usually | Backend WebSocket URL (e.g. `ws://localhost:8000/ws`) |
| `VITE_SUPABASE_URL` | If used by frontend features | Supabase project URL |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | If used by frontend features | Supabase publishable/anon key |

> Never commit `.env` files or secrets to version control. See [SECURITY.md](SECURITY.md) for details.

---

## Project Structure

```text
smart_3_bin_pmn/
├── backend/            # Python FastAPI backend
│   ├── app/
│   │   ├── api/        # REST endpoints & WebSocket
│   │   ├── core/       # Config, logging, exceptions
│   │   ├── models/     # Enums and domain models
│   │   ├── schemas/    # Pydantic request/response schemas
│   │   ├── services/   # Classification, camera, hardware, Supabase, sorting
│   │   ├── hardware/   # Hardware abstraction and diagnostics
│   │   ├── state_machine/
│   │   └── utils/
│   └── tests/
├── frontend/           # Vite + TypeScript kiosk dashboard
│   └── src/
│       ├── components/
│       ├── screens/
│       ├── services/
│       ├── hooks/
│       ├── state/
│       └── styles/
├── config/             # Hardware/application configuration files and examples
├── docs/               # Project documentation
├── scripts/            # Operational and hardware helper scripts
├── autostart/          # Autostart helpers/installers
├── deploy/systemd/     # systemd service unit templates
└── supabase/           # Database migrations
```

---

## Hardware Components & Pin Map (BCM)

| Bin | Category | Ultrasonic (TRIG / ECHO) | Load Cell (Pi GPIO DT / SCK) | PCA9685 Servo Channel |
|-----|----------|--------------------------|------------------------------|-----------------------|
| 1 | `glass_metal` | `GPIO 17` / `GPIO 24` | `GPIO 5` / `GPIO 11` | Channel `0` |
| 2 | `recyclable` | `GPIO 22` / `GPIO 27` | `GPIO 13` / `GPIO 19` | Channel `2` |
| 3 | `non_recyclable` | `GPIO 23` / `GPIO 6` | `GPIO 26` / `GPIO 21` | Channel `4` |

- **Controller:** Raspberry Pi 4/5 (or Windows/Linux host in simulation mode)
- **Camera:** USB webcam / Pi camera
- **Servo Controller:** PCA9685 (`I2C Bus 1`, Address `0x40`, `50 Hz`) driving 3× servo motors
- **Fill Sensors:** 3× waterproof ultrasonic sensors (`20–40 cm` calibrated range; 5V→3.3V voltage dividers on ECHO lines)
- **Weight Sensors:** 3× HX711 + load cells via ESP32 UART bridge (`115200` baud JSON stream) or direct Pi GPIO

See [docs/HARDWARE_WIRING.md](docs/HARDWARE_WIRING.md) for wiring and calibration guidance.

---

## Testing

```bash
# Backend (189 tests)
cd backend
.\.venv\Scripts\python.exe -m pytest -q

# Frontend (TypeScript check + 67 tests)
cd frontend
npx tsc --noEmit
npm test
```

---

## Dependencies

### Backend (Python 3.11+)

Managed in [`backend/requirements.txt`](backend/requirements.txt) (core Raspberry Pi OS / Linux services) and [`backend/requirements-rpi.txt`](backend/requirements-rpi.txt) (full Raspberry Pi 5 hardware, vision, GPIO & I2C stack).

| Package | Version range | Notes |
|---------|---------------|-------|
| `fastapi` | `>=0.115.6,<1.0.0` | REST + WebSocket API |
| `uvicorn[standard]` | `>=0.34.0,<1.0.0` | ASGI server (`uvloop`, `httptools`) |
| `numpy` | `>=1.26.4,<2.0.0` | **Capped at 1.x** — MediaPipe 0.10.x wheels require NumPy 1.x |
| `opencv-python-headless` | `>=4.10.0.84,<6.0.0` | Headless camera capture & image preprocessing |
| `mediapipe` | `>=0.10.14,<0.11.0` | Hand-landmark tracking (`backend/requirements-rpi.txt`) |
| `rpi-lgpio` / `gpiod` | `>=0.6` / `>=2.2.2` | Raspberry Pi 5 RP1 ultrasonic & HX711 GPIO (`requirements-rpi.txt`) |
| `smbus2` / `adafruit-circuitpython-servokit` | `>=0.5.0` / `>=1.3.18` | PCA9685 I2C PWM servo actuation (`requirements-rpi.txt`) |
| `edge-tts` | `>=7.3.0,<8.0.0` | Host voice synthesis fallback (paired with `mpv`/`ffmpeg`) |
| `pydantic` / `pydantic-settings` | `>=2.x` | Config and schemas |
| `supabase` | `>=2.10.0,<3.0.0` | Cloud persistence |
| `websockets` | `>=14.1,<16.0.0` | Real-time updates (pinned `<16.0.0` for Supabase Realtime compatibility) |
| `pytest` / `pytest-asyncio` | `>=8.3.4` / `>=0.24.0` | Test tooling |

Keeping the install lean: install via `backend/requirements-rpi.txt` inside `.venv` on Raspberry Pi OS, and run `./setup_and_run.sh` to install required `apt` packages (`mpv`, `ffmpeg`, `i2c-tools`, `python3-smbus`, `liblgpio-dev`, `v4l-utils`, `chromium`).

### Frontend (Node.js 18+ / Raspberry Pi OS ARM64)

`typescript`, `vite`, and `esbuild` are declared in [`frontend/package.json`](frontend/package.json); ARM64 Linux and cross-platform resolutions are locked in [`frontend/package-lock.json`](frontend/package-lock.json).

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Hardware Wiring](docs/HARDWARE_WIRING.md)
- [Database Schema](docs/DATABASE.md)
- [Security](docs/SECURITY.md)
- [Setup Guide](docs/SETUP.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Raspberry Pi 5 Audit Notes](docs/RASPBERRY_PI_5_AUDIT.md)

---

## Security

- Secrets are stored only in environment files (for example `backend/.env`) and must never be committed
- Backend uses the Supabase secret/service-role key; frontend must not use secret keys
- Prefer binding backend services to localhost for kiosk deployments unless network exposure is intentionally configured
- All cloud communication should use HTTPS
- Waste images are processed in memory for classification and are not persisted by the application database schema

See [SECURITY.md](SECURITY.md) and [docs/SECURITY.md](docs/SECURITY.md) for details.

---

## License

Private project — Sortyx Waste Management.
