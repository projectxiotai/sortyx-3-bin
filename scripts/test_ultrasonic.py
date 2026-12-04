#!/usr/bin/env python3
"""
Sortyx 2.0 — Direct HC-SR04 ultrasonic sensor live test.

Run from repo root:
    .venv/bin/python scripts/test_ultrasonic.py          # one snapshot of all bins
    .venv/bin/python scripts/test_ultrasonic.py live     # continuous live readings (Ctrl+C to stop)
    .venv/bin/python scripts/test_ultrasonic.py live 1   # live readings every 1s (default 2s)
"""
import sys
import time

REPO = "/home/lokesh/Downloads/three-bin-final-main"
sys.path.insert(0, f"{REPO}/backend")

import os
os.environ.setdefault("SIMULATION_MODE", "false")

BINS = [
    ("Bin 1 (Glass/Metal)", 17, 24),   # TRIG, ECHO
    ("Bin 2 (Recyclable)", 22, 27),
    ("Bin 3 (Non-Recyclable)", 23, 6),
]

# Calibration from backend/.env (empty 40cm = 0%, 20cm-or-closer = 100%)
EMPTY_CM = 40.0
FULL_CM = 20.0


def fill_pct(dist: float) -> float:
    d = max(FULL_CM, min(EMPTY_CM, dist))
    return round(max(0.0, min(100.0, (EMPTY_CM - d) / (EMPTY_CM - FULL_CM) * 100.0)), 1)


def ping(trig: int, echo: int, timeout_s: float = 0.1) -> "float | None":
    """HC-SR04 ping via gpiod (kernel GPIO character device, Pi 5 & Pi 4 compatible)."""
    import lgpio

    h = None
    try:
        h = lgpio.gpiochip_open(0)
        lgpio.gpio_claim_output(h, trig)
        lgpio.gpio_claim_input(h, echo)

        lgpio.gpio_write(h, trig, 0)
        time.sleep(0.02)
        # 10us trigger pulse
        lgpio.gpio_write(h, trig, 1)
        time.sleep(0.00001)
        lgpio.gpio_write(h, trig, 0)

        # wait for echo rising edge
        start = time.monotonic()
        while lgpio.gpio_read(h, echo) == 0:
            if time.monotonic() - start > timeout_s:
                return None
        t_rise = time.monotonic()
        # wait for echo falling edge
        while lgpio.gpio_read(h, echo) == 1:
            if time.monotonic() - t_rise > timeout_s:
                return None
        t_fall = time.monotonic()

        duration = t_fall - t_rise
        dist = duration * 34300.0 / 2.0  # cm
        return round(dist, 1) if 2.0 <= dist <= 400.0 else None
    except Exception:
        return None
    finally:
        if h is not None:
            try:
                lgpio.gpiochip_close(h)
            except Exception:
                pass


def snapshot() -> None:
    print(f"\n--- Ultrasonic snapshot @ {time.strftime('%H:%M:%S')} ---")
    any_ok = False
    for name, trig, echo in BINS:
        samples = [ping(trig, echo) for _ in range(3)]
        valid = [s for s in samples if s is not None]
        if valid:
            med = sorted(valid)[len(valid) // 2]
            print(f"  {name:26s} TRIG={trig:>2} ECHO={echo:>2}  -> {med:6.1f} cm  ({fill_pct(med):5.1f}% full)  ✅")
            any_ok = True
        else:
            print(f"  {name:26s} TRIG={trig:>2} ECHO={echo:>2}  -> NO READING ❌ (check wiring/power)")
    if not any_ok:
        print("  ⚠ No sensor responding. Checklist:")
        print("    1. HC-SR04 VCC -> Pi 5V (pin 2/4), GND -> Pi GND (pin 6)")
        print("    2. ECHO pin must go through a voltage divider (1kΩ/2kΩ) to protect the Pi!")
        print("    3. TRIG/ECHO wired to the GPIO numbers above (BCM numbering)")


def main() -> int:
    # Always runs continuously until Ctrl+C. Optional first arg = interval seconds.
    interval = float(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].replace('.', '', 1).isdigit() else 2.0
    print(f"Live monitoring every {interval}s — press Ctrl+C to stop.\n")
    try:
        while True:
            snapshot()
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped by user.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
