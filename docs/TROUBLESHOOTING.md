# Sortyx 2.0 — Troubleshooting

## Backend

### Cloud Run classification not working / `CLOUD_RUN_ENDPOINT` errors
- Verify `backend/.env` contains a valid `CLOUD_RUN_ENDPOINT` URL
- Confirm `AI_PROVIDER=CLOUD_RUN`
- Check network connectivity from the host running the backend
- Increase `CLOUD_RUN_TIMEOUT` if requests are timing out on slow networks
- Inspect backend logs for `CloudRunAPIError`, quota/rate-limit messages, or HTTP status details

### Supabase connection or persistence issues
- Verify `SUPABASE_URL` and `SUPABASE_SECRET_KEY` in `backend/.env`
- Confirm the Supabase project is reachable and active
- Ensure `DEVICE_CODE` matches an existing row in `kiosks.device_code`
- Check backend logs for Supabase client initialization or query errors
- If the network is unavailable, events may be queued in memory and flushed later (queue is not persisted across restarts)

### Camera not opening
- Check camera index: try `CAMERA_INDEX=1` (or other indices) if `0` does not work
- Set `CAMERA_SOURCE=WEBCAM` for USB webcams or `CAMERA_SOURCE=RASPBERRY_PI` where applicable
- On Linux, verify devices exist (for example `/dev/video*`) and permissions allow access
- On Raspberry Pi, ensure the camera interface/drivers are enabled and connected
- Quick OpenCV check:
  ```bash
  python -c "import cv2; cap=cv2.VideoCapture(0); print(cap.isOpened()); cap.release()"
  ```

### Dependency conflicts / heavy or broken installs
- Verify consistency with `pip check`
- `numpy` must stay on 1.x (`<2.0.0`) while MediaPipe 0.10.x is used; do not force-upgrade NumPy
- Only one OpenCV distribution should be installed (`opencv-python-headless`); remove `opencv-python` / `opencv-contrib-python` if present (`pip uninstall opencv-python opencv-contrib-python`)
- Re-create the virtual environment if conflicting leftovers remain: `python -m venv venv` then reinstall from `requirements.txt` or `requirements-rpi.txt`

### MediaPipe import/runtime issues on Raspberry Pi
- Use a supported Python version and architecture for the installed MediaPipe wheel
- Prefer installing Raspberry Pi dependencies from `backend/requirements-rpi.txt`
- Ensure system packages and drivers required by your camera/GPIO/I2C stack are installed
- If MediaPipe is unavailable, behavior may fall back depending on implementation; check logs for hand-tracking initialization warnings

### Port already in use
- Backend default: `8000` (`uvicorn app.main:app --port 8000`)
- Frontend dev/preview default: `5173`
- Find and stop the conflicting process or change the port in the run command/config

## Frontend

### Blank page or UI not loading
- Verify the backend is running and reachable at the configured API URL
- Check `frontend/.env` values for `VITE_API_URL` and `VITE_WS_URL`
- Check browser console and network tab for REST/WebSocket errors
- In development, confirm Vite proxy targets in `frontend/vite.config.ts` match the backend host/port

### WebSocket connection failed
- Ensure backend WebSocket endpoint is available (`/ws` by default)
- Verify `VITE_WS_URL` points to the correct backend (`ws://.../ws` or `wss://.../ws`)
- If running across hosts, confirm firewall/CORS/network settings and that the backend is bound appropriately
- Refresh after backend restart (stale browser sessions may need reconnect)

### Frontend build issues
- Reinstall dependencies if needed: `npm install`
- Run `npm run build` to validate TypeScript and Vite build output
- Ensure Node.js/npm versions are compatible with the project tooling

## Hardware (Raspberry Pi)

### I2C / PCA9685 not detected
```bash
sudo raspi-config nonint do_i2c 0 || true
sudo i2cdetect -y 1
# Look for the configured PCA9685 address (commonly 0x40)
```
- Verify wiring (SDA/SCL/3.3V/GND) and common ground with external servo power supply
- Confirm `PCA9685_*` and servo channel settings in `backend/.env` / hardware configuration

### Servo not moving
- Confirm external 5V servo power supply is connected and adequate
- Ensure PCA9685 V+ and grounds are wired correctly (common ground with Raspberry Pi)
- Verify servo channels and angle calibration values
- Test in `SIMULATION_MODE=true` first to validate software flow without actuation

### Ultrasonic sensor readings invalid (`-1`, timeouts, unstable values)
- Check TRIG/ECHO wiring and GPIO pin numbers (BCM numbering)
- Use a proper voltage divider on ECHO (5V sensor output to 3.3V GPIO input)
- Verify calibration distances (`empty_distance_cm`, `full_distance_cm`) and sensor mounting
- Inspect sensor status and diagnostics in the dashboard/API

### HX711 / weight readings unavailable
- Verify DT/SCK pin assignments and wiring
- Calibrate tare/scale values (`HX711_TARE_*`, `HX711_SCALE_*`)
- Uncalibrated sensors may report unavailable/null readings by design

## Data and Statistics

### Events not appearing in dashboard statistics
- Dashboard "completed" statistics depend on events reaching completed sorting status
- Check the `waste_events` table in Supabase for recorded rows/status values
- Confirm daily stats timezone expectations (backend computes daily stats using IST)
- Verify the kiosk/device mapping and bin records exist in Supabase

## Logs and Diagnostics

- Backend logs are emitted to stdout by default; increase verbosity with `LOG_LEVEL=DEBUG`
- Hardware diagnostics and status endpoints can help identify camera/sensor/actuator issues
- Avoid sharing logs or `.env` files that may contain secrets (API keys, Supabase keys, device secrets)

## Emergency Stop / Safety

If servos behave unexpectedly:
1. Use the backend emergency-stop endpoint/action if available in your deployment
2. Stop the backend process/service
3. Disconnect the external servo power supply
4. Recheck wiring, calibration, and simulation-mode behavior before re-enabling actuation
