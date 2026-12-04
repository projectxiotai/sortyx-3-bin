# Sortyx 2.0 — Security Policy

## Reporting Vulnerabilities

If you discover a security vulnerability, report it privately to the maintainers/operators of this project. Do not disclose exploitable details publicly before remediation.

---

## Secrets Management

### Sensitive values used by this project

| Secret / Value | Location | Exposure rules |
|----------------|----------|----------------|
| Supabase secret/service-role key (`SUPABASE_SECRET_KEY`) | `backend/.env` | Backend only. Never commit, never expose to frontend, never log |
| Device authentication secret (`DEVICE_API_SECRET`) | `backend/.env` | Backend/device configuration only. Never commit or log |
| Cloud Run classification endpoint/config (`CLOUD_RUN_ENDPOINT`, provider settings) | `backend/.env` / config | Treat as operational configuration; avoid leaking authenticated/internal endpoints in public artifacts |
| Frontend publishable Supabase key (`VITE_SUPABASE_PUBLISHABLE_KEY`, if used) | `frontend/.env` | Client-safe publishable key only; never substitute with secret/service-role keys |

### Rules

1. Never commit `.env` files to version control.
2. Never hardcode secrets in source files, scripts, or documentation examples.
3. Never log secrets or sensitive request payloads.
4. Never expose backend secret keys through API responses or frontend bundles.
5. Rotate credentials immediately if exposure is suspected.

### File permissions (recommended on Raspberry Pi/Linux)

```bash
chmod 600 backend/.env
chmod 600 frontend/.env 2>/dev/null || true
chmod 600 config/hardware.yaml 2>/dev/null || true
chmod 600 config/application.yaml 2>/dev/null || true
```

---

## Network Security

- Bind backend services to localhost for local kiosk deployments unless remote access is intentionally required.
- Restrict exposed ports with firewall rules on deployed devices.
- Use HTTPS for all cloud communication (Cloud Run, Supabase).
- Review CORS settings and trusted origins for frontend-backend communication.
- Protect hardware-control and diagnostics endpoints when services are reachable beyond trusted local contexts.

---

## Data and Image Privacy

Captured camera frames used for classification are processed in memory and should be discarded after classification/handling. The application database schema is designed for event and sensor metadata, not image storage.

Do not:
- Save classification frames to disk as part of normal operation
- Store images in Supabase tables/storage from this application flow
- Log raw image bytes or base64 frame payloads

---

## Hardware Safety

- Keep `SIMULATION_MODE=true` during setup and wiring validation.
- Use a dedicated external power supply for servos (never power servos from Raspberry Pi 5V pin).
- Ensure proper grounding and voltage-level protection for sensors (e.g. HC-SR04 echo level shifting).
- Calibrate servo limits and sensor thresholds before enabling unattended operation.
- Maintain an emergency-stop procedure (software stop, service stop, and physical power disconnect).

---

## Deployment Checklist

- [ ] `.env` files are excluded from Git and contain no placeholder production secrets in committed files
- [ ] Backend is bound to the intended interface/port only
- [ ] CORS/rate-limiting/security settings reviewed for deployment environment
- [ ] `SIMULATION_MODE` set appropriately for the target environment
- [ ] Hardware configuration and calibration validated on-device
- [ ] Logs do not contain secrets or raw image payloads
- [ ] Supabase secret key is used only by backend services
- [ ] Cloud Run and Supabase endpoints/credentials verified
