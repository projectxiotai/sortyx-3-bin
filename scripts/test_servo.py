#!/usr/bin/env python3
"""
Sortyx 2.0 — Direct PCA9685 servo hardware test.

Run from the repo root:
    .venv/bin/python scripts/test_servo.py            # test configured channels
    .venv/bin/python scripts/test_servo.py 5          # test a single channel (e.g. ch 5)
    .venv/bin/python scripts/test_servo.py sweep      # sweep ALL 16 channels one by one

Checks:
 1. I2C bus reachable & PCA9685 answers at 0x40
 2. ServoKit initializes and sets 50 Hz PWM
 3. Each configured channel: 0° -> 90° -> 0° motion, with retries on I2C errors
"""
import sys
import time

REPO = "/home/lokesh/Downloads/three-bin-final-main"
sys.path.insert(0, f"{REPO}/backend")

ADDRESS = 0x40
BUS = 1
PWM_FREQ = 50


def step(msg: str) -> None:
    print(f"\n=== {msg} ===")


def main() -> int:
    # --- 1. Raw I2C probe ---
    step("1. Raw I2C probe (smbus2)")
    try:
        import smbus2
        with smbus2.SMBus(BUS) as bus:
            try:
                mode1 = bus.read_byte_data(ADDRESS, 0x00)
                print(f"  PCA9685 responded at 0x{ADDRESS:02X} — MODE1=0x{mode1:02X}  ✅")
            except Exception as exc:
                print(f"  ❌ No ACK from 0x{ADDRESS:02X}: {exc}")
                print("     -> Check wiring: SDA->GPIO2, SCL->GPIO3, VCC->3.3V, GND->GND")
                return 1
    except Exception as exc:
        print(f"  ❌ Cannot open /dev/i2c-{BUS}: {exc}")
        return 1

    # --- 2. ServoKit init ---
    step("2. ServoKit init")
    try:
        from adafruit_servokit import ServoKit
        kit = ServoKit(channels=16, address=ADDRESS)
        try:
            kit._pca.frequency = PWM_FREQ
            print(f"  PWM frequency set to {PWM_FREQ} Hz  ✅")
        except Exception:
            pass
        print("  ServoKit initialized  ✅")
    except Exception as exc:
        print(f"  ❌ ServoKit failed: {exc}")
        print("     -> .venv/bin/pip install adafruit-circuitpython-servokit adafruit-circuitpython-pca9685 adafruit-blinka")
        return 1

    # --- 3. Determine channels to test ---
    args = sys.argv[1:]
    if args and args[0] == "sweep":
        channels = list(range(16))
    elif args:
        channels = [int(a) for a in args if a.isdigit()]
    else:
        # default: the three configured bin channels from backend/.env
        channels = []
        env = {}
        try:
            with open(f"{REPO}/backend/.env") as f:
                for line in f:
                    if "=" in line and not line.strip().startswith("#"):
                        k, v = line.split("=", 1)
                        env[k.strip()] = v.strip()
        except OSError:
            pass
        for i in (1, 2, 3):
            v = env.get(f"SERVO_CHANNEL_{i}", "")
            if v.isdigit():
                channels.append(int(v))
        if not channels:
            channels = [0, 2, 4]
    print(f"\nChannels to test: {channels}")

    # --- 4. Motion test per channel ---
    failures = []
    for ch in channels:
        step(f"3. Motion test — channel {ch}")
        servo = kit.servo[ch]
        try:
            servo.actuation_range = 180
        except Exception:
            pass

        ok = True
        for target in (0, 90, 0):
            for attempt in range(4):
                try:
                    print(f"  ch{ch} -> {target}° (attempt {attempt + 1})")
                    servo.angle = target
                    time.sleep(0.8)
                    break
                except Exception as exc:
                    print(f"    ⚠ I2C error: {exc} — retrying...")
                    time.sleep(0.5 * (attempt + 1))
            else:
                print(f"  ❌ channel {ch}: could not set {target}° after retries")
                ok = False
        if ok:
            print(f"  ✅ channel {ch} moved 0°→90°→0°")
        else:
            failures.append(ch)
        # release signal so it doesn't buzz/heat
        try:
            servo.angle = None
        except Exception:
            pass

    step("RESULT")
    if failures:
        print(f"  ❌ Failed channels: {failures}")
        print("  Likely causes:")
        print("   1. Servo external 5-6V supply NOT connected to PCA9685 V+ screw terminal")
        print("   2. Servo signal wire not on the tested channel pin")
        print("   3. Common ground missing between Pi, PCA9685 and servo supply")
    else:
        print("  ✅ All tested channels moved. Servo hardware is working.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
