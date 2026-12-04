# Sortyx 2.0 — System Architecture

## Overview

Sortyx 2.0 is a layered system for AI-assisted waste sorting on a kiosk-style device (typically Raspberry Pi) with a local backend, local dashboard UI, hardware actuation/sensing, and cloud integrations.

```text
┌───────────────────────────────────────────────────────┐
│                  Presentation Layer                   │
│           Vite + TypeScript kiosk dashboard           │
│                (REST + WebSocket client)              │
└─────────────────────────┬─────────────────────────────┘
                          │ HTTP (REST) + WS (real-time)
┌─────────────────────────▼─────────────────────────────┐
│                  Application Layer                    │
│                 FastAPI backend (Python)              │
│                                                       │
│  Camera/vision  Classification  Sorting orchestration  │
│  Hand tracking  State machine   Supabase sync          │
│  Hardware svc   API/WebSocket   Diagnostics            │
└───────────────┬───────────────────────┬───────────────┘
                │                       │
        ┌───────▼────────┐      ┌───────▼────────┐
        │  Hardware Layer │      │   Cloud Layer   │
        │ Camera          │      │ Cloud Run AI    │
        │ PCA9685/Servos  │      │ Supabase        │
        │ HC-SR04 sensors │      │                 │
        │ HX711 load cells│      │                 │
        └────────────────┘      └────────────────┘
```

## Core Components

### Backend (`backend/app`)
- **`main.py`**: FastAPI app lifecycle, service initialization, background task startup/shutdown
- **`api/`**: REST routes and WebSocket connection management/broadcasting
- **`core/`**: environment-driven configuration, logging, exceptions
- **`services/`**:
  - Camera and frame capture
  - Hand tracking (MediaPipe when available; fallback behavior depends on implementation/runtime)
  - Cloud Run classification client and classification orchestration
  - Sorting workflow orchestration/state transitions
  - Servo, ultrasonic, and weight sensor services
  - Supabase persistence and offline event queue
- **`state_machine/`**: sorting workflow states and transitions
- **`hardware/`**: hardware abstractions, diagnostics, GPIO/I2C/camera helpers
- **`schemas/` and `models/`**: typed API/domain models and enums (including three-bin categories)

### Frontend (`frontend/src`)
- Vite + TypeScript single-page kiosk dashboard (no React runtime dependency declared in `package.json`)
- Screens/components for live status, camera feed display, bin state, and sorting feedback
- REST client and WebSocket client for backend communication
- State/store and UI logic for real-time updates

### Cloud Integrations
- **Cloud Run classification endpoint**: receives captured image payloads and returns classification results
- **Supabase**: stores kiosk/bin metadata, waste events, and sensor readings (backend-only access pattern)

## Waste Categories and Bin Model

Current canonical categories (three-bin model):
- `glass_metal` (Bin 1, Glass/Metal)
- `recyclable` (Bin 2, Recyclable)
- `non_recyclable` (Bin 3, Non-Recyclable)

Category/bin mappings are used consistently in backend enums, sorting logic, and database migrations.

## Communication Patterns

### Frontend ↔ Backend
| Channel | Protocol | Purpose |
|---------|----------|---------|
| REST API | HTTP | Status queries, actions, diagnostics/control endpoints |
| WebSocket | WS | Real-time state, classification, quota, sensor/bin updates |

### Backend ↔ Cloud
| Service | Protocol | Purpose |
|---------|----------|---------|
| Cloud Run classification API | HTTPS | Waste image classification |
| Supabase | HTTPS | Database reads/writes and event persistence |

### Backend ↔ Hardware
| Interface | Purpose |
|-----------|---------|
| Camera (USB/CSI via OpenCV/runtime stack) | Frame capture for preview/classification |
| I2C (PCA9685) | Servo/PWM control for bin lids |
| GPIO (HC-SR04) | Ultrasonic distance sensing |
| GPIO/HX711 interfaces | Load-cell/weight readings (when configured/calibrated) |

## Classification and Sorting Flow (High Level)

1. Camera service captures frames (in memory)
2. Hand/object presentation logic triggers classification workflow
3. Image/frame is encoded and sent to the Cloud Run classification endpoint
4. Backend validates/parses response and applies domain rules (confidence, hazards, category/bin mapping)
5. Sorting state machine coordinates servo actuation and deposit flow with safety checks
6. Event/status updates are broadcast over WebSocket and persisted to Supabase (or queued offline)
7. Temporary image data is discarded after processing; no image persistence in the database schema

## Configuration and Deployment Notes

- **Primary runtime configuration:** `backend/.env` (loaded by `backend/app/core/config.py`)
- **Frontend runtime configuration:** `frontend/.env` (`VITE_API_URL`, `VITE_WS_URL`, and Supabase publishable settings if used)
- **Hardware/application YAML files:** present under `config/` as templates/reference; runtime behavior is primarily environment-driven in the current backend implementation
- **Simulation mode:** supported for development/laptop environments (`SIMULATION_MODE=true`) to avoid requiring physical hardware

## Dependency and Runtime Notes

- Backend dependencies are managed in `backend/requirements.txt` and `backend/requirements-rpi.txt`
- Frontend tooling dependencies are managed in `frontend/package.json` and `frontend/package-lock.json`
- Hardware-related Python packages (GPIO/I2C/MediaPipe/Adafruit drivers) are platform-sensitive; Raspberry Pi deployments should use `requirements-rpi.txt` and validated hardware/runtime combinations
- Cloud Run and Supabase connectivity require valid network access and credentials; the backend includes resilience behaviors such as quota/error handling and offline event queueing

## Security and Privacy Considerations

- Keep secrets in environment files and never commit them
- Use backend-only Supabase secret/service-role credentials
- Prefer localhost binding for kiosk/local deployments unless remote access is intentionally configured and secured
- Treat captured frames as transient processing data; do not persist waste images in application storage/database
