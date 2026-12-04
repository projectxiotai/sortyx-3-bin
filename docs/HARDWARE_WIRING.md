# Sortyx 2.0 — Hardware Wiring & Integration Guide

> **Safety first**
> 1. Keep `SIMULATION_MODE=true` in `backend/.env` during wiring, calibration, and initial bring-up.
> 2. **Never** power servo motors from the Raspberry Pi 5V/3.3V pins. Use a dedicated regulated 5V supply (sized for your servo load) connected to the PCA9685 servo power rail.
> 3. **Common ground is required:** connect Raspberry Pi GND, PCA9685 GND, external servo supply GND, and sensor grounds as appropriate.
> 4. **HC-SR04 ECHO outputs 5V.** Use a voltage divider (or level shifter) before connecting ECHO to Raspberry Pi GPIO inputs (3.3V logic).
> 5. Verify pin assignments, polarity, and calibration values before enabling real actuation (`SIMULATION_MODE=false`).

---

## 1. Components (Typical)

| Component | Qty | Purpose |
|-----------|-----|---------|
| Raspberry Pi 4/5 (or compatible controller host) | 1 | Runs backend/frontend and hardware interfaces |
| PCA9685 16-channel PWM driver | 1 | Servo control over I2C |
| Servo motors (model per mechanical design) | 3 | Bin lid actuation for Glass/Metal, Recyclable, Non-Recyclable |
| HC-SR04 ultrasonic sensors | 3 | Bin fill-level/distance sensing |
| HX711 + load cells | 3 | Weight measurement / deposit support (optional but supported) |
| External regulated 5V servo power supply | 1 | Servo power (separate from Pi) |
| Resistors / level shifting parts | As needed | Safe ECHO level conversion to 3.3V |
| Camera (USB webcam or Pi camera) | 1 | Waste capture / vision input |

---

## 2. Bin Mapping (Current Three-Bin Model)

| Bin | Category (`code`) | Typical label | Default env mapping (example) |
|-----|--------------------|---------------|-------------------------------|
| 1 | `glass_metal` | Glass/Metal | Servo channel `SERVO_CHANNEL_1`, ultrasonic `ULTRASONIC_TRIG_1/ECHO_1`, HX711 `HX711_DT_1/SCK_1` |
| 2 | `recyclable` | Recyclable | `SERVO_CHANNEL_2`, `ULTRASONIC_TRIG_2/ECHO_2`, `HX711_DT_2/SCK_2` |
| 3 | `non_recyclable` | Non-Recyclable | `SERVO_CHANNEL_3`, `ULTRASONIC_TRIG_3/ECHO_3`, `HX711_DT_3/SCK_3` |

Always verify the physical bin/category mapping matches your deployment, backend configuration, and Supabase bin records.

---

## 3. PCA9685 (I2C) Wiring

| PCA9685 Pin | Connect to | Notes |
|-------------|------------|-------|
| VCC | Raspberry Pi 3.3V (logic) | Powers controller logic |
| GND | Raspberry Pi GND | Logic ground |
| SDA | Raspberry Pi SDA (GPIO 2 on default Pi pinout) | I2C data |
| SCL | Raspberry Pi SCL (GPIO 3 on default Pi pinout) | I2C clock |
| V+ (servo power terminal) | External 5V servo supply (+) | **Do not use Pi 5V for servos** |
| GND (servo power terminal) | External supply GND and Pi GND | Common ground required |

Enable/check I2C on Raspberry Pi:

```bash
sudo raspi-config nonint do_i2c 0 || true
sudo apt install -y i2c-tools
sudo i2cdetect -y 1
```

You should typically see the PCA9685 at its configured address (default `0x40`).

---

## 4. Servo Wiring and Calibration

- Connect each servo signal wire to the configured PCA9685 channel for its bin.
- Connect servo power/ground to the PCA9685 servo rail powered by the external 5V supply (not the Pi).
- Configure channels and angles in `backend/.env`:
  - `PCA9685_I2C_BUS`, `PCA9685_ADDRESS`, `SERVO_PWM_HZ`
  - `SERVO_CHANNEL_1..3`
  - `SERVO_OPEN_DEG`, `SERVO_CLOSE_DEG`, `SERVO_RANGE_DEG`
  - `SERVO_HOLD_S`, `SERVO_SETTLE_S`
- Calibrate open/close angles per bin mechanically to avoid binding, over-travel, or incomplete closure.

`config/hardware*.yaml` files in this repository provide reference templates/examples; runtime backend hardware settings are primarily environment-driven (`backend/.env`).

---

## 5. HC-SR04 Ultrasonic Sensor Wiring

Each sensor uses TRIG (output from Pi GPIO) and ECHO (input to Pi GPIO through level conversion):

- VCC -> 5V (sensor supply)
- GND -> GND
- TRIG -> configured BCM GPIO pin
- ECHO -> **voltage divider / level shifter** -> configured BCM GPIO pin

Example divider: 1 kΩ (ECHO to divider node) + 2 kΩ (divider node to GND) gives ~3.3V at the node from a 5V ECHO pulse.

Configure per-bin pins and calibration in `backend/.env`:
- `ULTRASONIC_TRIG_1..3`, `ULTRASONIC_ECHO_1..3`
- `ULTRASONIC_SAMPLES`, `ULTRASONIC_TIMEOUT_S`, `SENSOR_READ_INTERVAL_S`
- Calibration values (if used by your deployment tooling/config): empty/full distances per bin

Mount sensors securely to reduce noisy readings and ensure consistent distance-to-fill mapping.

---

## 6. HX711 Load Cell Wiring (If Used)

- Connect each HX711 module to the Pi using the configured DT/SCK GPIO pins (BCM numbering)
- Provide appropriate power/ground per module specifications
- Configure pins and calibration values in `backend/.env`:
  - `HX711_DT_1..3`, `HX711_SCK_1..3`
  - `HX711_TARE_1..3`, `HX711_SCALE_1..3`
  - `BIN_MAX_WEIGHT_G_1..3` (or shared `BIN_MAX_WEIGHT_G`) — per-bin maximum weight capacity in grams used by the kiosk to calculate weight percentage. Leave empty if unknown (kiosk shows weight percentage as unavailable rather than guessing a capacity).
  - `WEIGHT_RULE` (feature behavior flag)

Leave tare/scale unset until calibrated; uncalibrated readings may be treated as unavailable.

---

## 7. Camera

- USB webcam: set `CAMERA_SOURCE=WEBCAM` and `CAMERA_INDEX` (and alternatives/backends as needed)
- Raspberry Pi camera setups: configure according to your OS/camera stack and backend camera settings
- Useful env settings include `CAMERA_TYPE`, `CAMERA_BACKEND`, `CAMERA_WIDTH`, `CAMERA_HEIGHT`, `CAMERA_FPS`, `CAMERA_AUTO_RECONNECT`

Validate camera access before enabling end-to-end sorting.

---

## 8. Bring-Up and Calibration Checklist

1. Wire power, grounds, I2C, servos, sensors, and camera with power disconnected where appropriate
2. Inspect connections (no shorts, correct polarity, ECHO level shifting in place)
3. Boot Raspberry Pi and confirm I2C/camera/device visibility
4. Configure `backend/.env` with correct pins/channels/endpoints/credentials
5. Start backend with `SIMULATION_MODE=true` and verify API/status/diagnostics
6. Calibrate sensors (ultrasonic distances, HX711 tare/scale) and servo angles
7. Perform controlled actuator tests (one bin at a time)
8. Set `SIMULATION_MODE=false` only after successful validation
9. Monitor logs and sensor/servo behavior during initial live runs

---

## 9. Troubleshooting References

- [SETUP.md](SETUP.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [SECURITY.md](SECURITY.md)
- Backend diagnostics endpoints/tools and service logs on the target device
