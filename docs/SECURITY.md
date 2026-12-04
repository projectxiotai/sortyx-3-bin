# Sortyx 2.0 — Security Documentation

This document supplements the root [SECURITY.md](../SECURITY.md) with implementation-oriented guidance.

## Secrets and Configuration

### Sensitive values
| Secret / Sensitive Value | Location | Notes |
|--------------------------|----------|-------|
| `CLOUD_RUN_ENDPOINT` (if sensitive in deployment) / auth context | `backend/.env` | Endpoint configuration for classification service |
| `SUPABASE_URL` | `backend/.env` and/or frontend env (public URL) | Project URL; not a secret by itself |
| `SUPABASE_SECRET_KEY` | `backend/.env` | Backend-only service-role/secret key; never expose to frontend |
| `DEVICE_API_SECRET` | `backend/.env` | Device authentication secret |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | `frontend/.env` | Publishable/anon key intended for client use (if needed) |

### Rules
1. Do not commit `.env` files or credentials to version control.
2. Do not hardcode secrets in source, docs, scripts, or frontend bundles.
3. Do not log secret values, tokens, or raw credential-bearing headers.
4. Restrict file permissions for secret-bearing files on deployed devices (for example `chmod 600 backend/.env`).
5. Rotate credentials if exposure is suspected and restart affected services.

## Network and API Security

- Prefer binding the backend to localhost for kiosk deployments unless remote access is required.
- Use HTTPS for all external/cloud communications (Cloud Run, Supabase).
- Review and restrict CORS origins to trusted frontend origins.
- Apply rate limiting and input validation on exposed endpoints where applicable.
- If device-authenticated endpoints are used, ensure HMAC/timestamp/nonce validation logic and secrets are correctly configured and tested.

## Frontend/Backend Trust Boundaries

- Frontend runs in the browser/runtime environment and must never contain backend secret keys.
- Backend is the trusted integration point for Supabase secret-key operations and privileged hardware control.
- Hardware control endpoints and diagnostics should not be exposed beyond trusted local/network boundaries without authentication and authorization controls.

## Data and Privacy

- Waste images/frames are processed in memory for classification and should not be persisted to disk or stored in the database.
- Avoid logging image payloads, base64-encoded frame data, or sensitive request bodies.
- Supabase stores event metadata, classification outcomes, and sensor readings; design dashboards/exports accordingly.

## Hardware Safety and Abuse Resistance

- Keep `SIMULATION_MODE=true` during development and initial wiring.
- Require deliberate configuration/calibration before enabling real servo actuation.
- Use external power for servos (not Raspberry Pi 5V rail) and maintain common ground.
- Provide/verify emergency-stop behavior and safe failure handling for hardware faults.
- Treat hardware endpoints as sensitive operations; protect them appropriately in non-local deployments.

## Deployment Checklist

- [ ] `.env` files are present only where needed and excluded from Git
- [ ] Backend secret keys are not exposed to frontend/runtime bundles
- [ ] Backend bind address and exposed ports match deployment intent
- [ ] CORS and rate-limiting settings are reviewed
- [ ] HTTPS/TLS is used for cloud integrations
- [ ] Hardware wiring/calibration verified before disabling simulation mode
- [ ] Logs reviewed for accidental secret or payload leakage
- [ ] Supabase access model and credentials reviewed
