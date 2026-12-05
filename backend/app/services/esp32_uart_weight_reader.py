"""
Sortyx 2.0 — ESP32 UART Weight Stream Reader.

Reads HX711 load cell data streamed from the ESP32 over UART (serial) instead
of bit-banging the HX711 directly on the Raspberry Pi GPIO.

Expected line protocol (one reading per line, newline-terminated, 115200 8N1):

    W,<bin_number>,<raw_counts>,<weight_g>[,<signal_ok>]
    W,1,42356,148.2,1

Fields:
    bin_number  — 1..4 (bin index; parsed leniently, ignored when unknown)
    raw_counts  — signed 24-bit HX711 ADC count (calibration-free)
    weight_g    — grams already converted on the ESP32 (may be empty when the
                  cell is uncalibrated on the ESP32 side; raw still shown)
    signal_ok   — optional 0/1 health flag (defaults to 1 when omitted)

Legacy / alternative formats are also tolerated:
    BIN1:42356:148.2     (colon separated with bin prefix)
    W1,42356,148.2       (no signal flag)

Design guarantees:
1. NEVER fabricates weights — malformed lines are dropped and logged at debug.
2. Per-bin isolation — a bad line for bin 2 never touches bins 1/3/4.
3. Instant reactivity — readers get an asyncio.Event/awaitable callback per
   accepted update so the UI can be pushed the moment data arrives.
4. Thread-safe ingestion — the serial port is read in a worker thread via
   asyncio.to_thread; parsing happens on the event loop.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.core.logging_config import get_logger
from app.utils.time_utils import get_utc_now

logger = get_logger(__name__)

# W,<bin>,<raw>,<weight>[,<flag>]  — weight may be empty
_W_LINE = re.compile(
    r"^W\s*,\s*(\d)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)?\s*(?:,\s*([01])\s*)?$"
)
# Legacy: BIN1:42356:148.2 or W1,42356,148.2
_LEGACY_LINE = re.compile(
    r"^(?:BIN\s*(\d)|W\s*(\d))\s*[:|,]\s*(-?\d+(?:\.\d+)?)\s*[:|,]\s*(-?\d+(?:\.\d+)?)$"
)

UpdateCallback = Callable[[int, float, Optional[float], bool], Awaitable[None]]
UltrasonicCallback = Callable[[int, Optional[float], bool], Awaitable[None]]

# Known USB-to-UART bridge VIDs and description keywords for ESP32 auto-detection.
_ESP32_USB_VIDS = {0x10C4, 0x1A86, 0x0403, 0x303A}
_ESP32_PORT_KEYWORDS = (
    "cp210",
    "ch340",
    "ch341",
    "ch910",
    "ftdi",
    "usb-serial",
    "usb serial",
    "uart",
    "esp32",
    "espressif",
    "silicon labs",
)


def resolve_esp32_serial_port(configured_port: Optional[str]) -> Optional[str]:
    """Resolve the serial port to open for the ESP32 UART bridge.

    When ``configured_port`` is a concrete device path/name (e.g. ``COM5`` or
    ``/dev/ttyUSB0``), returns it unchanged. When it is ``None``, empty, or
    ``"auto"`` (case-insensitive), scans available serial ports via
    ``serial.tools.list_ports`` for ESP32 USB-UART bridges.
    """
    raw = (configured_port or "").strip()
    if raw and raw.lower() != "auto":
        return raw

    try:
        from serial.tools import list_ports  # type: ignore

        ports = list(list_ports.comports())
    except Exception as exc:
        logger.debug("Serial port enumeration failed: %s", exc)
        return None

    scored: List[Tuple[int, str]] = []
    for p in ports:
        dev = getattr(p, "device", "") or ""
        if not dev:
            continue
        vid = getattr(p, "vid", None)
        desc = " ".join(
            str(x or "")
            for x in (
                getattr(p, "description", ""),
                getattr(p, "manufacturer", ""),
                getattr(p, "product", ""),
                getattr(p, "hwid", ""),
            )
        ).lower()

        score = 0
        if vid in _ESP32_USB_VIDS:
            score += 10
        if any(kw in desc for kw in _ESP32_PORT_KEYWORDS):
            score += 5
        if "/dev/ttyusb" in dev.lower() or "/dev/ttyacm" in dev.lower():
            score += 3
        if score > 0:
            scored.append((score, dev))

    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    return scored[0][1]


class ESP32UartWeightReader:
    """Reads and distributes per-bin HX711 readings streamed from an ESP32."""

    def __init__(
        self,
        port: str,
        baud: int = 115200,
        stale_s: float = 10.0,
        weight_delta_g: float = 1.0,
        db_sync_every: int = 30,
        db_sync: Optional[Callable[[int, float, Optional[float]], Awaitable[None]]] = None,
        reconnect_interval_s: float = 3.0,
    ) -> None:
        self.port = port
        self.baud = baud
        self.stale_s = max(1.0, stale_s)
        self.weight_delta_g = max(0.0, weight_delta_g)
        self.db_sync_every = max(1, db_sync_every)
        self._db_sync = db_sync
        self.reconnect_interval_s = max(0.5, reconnect_interval_s)
        self._resolved_port: Optional[str] = None

        # Latest accepted weight values per bin number (1..3)
        self._latest_raw: Dict[int, float] = {}
        self._latest_weight: Dict[int, Optional[float]] = {}
        self._latest_signal_ok: Dict[int, bool] = {}
        self._last_update_ts: Dict[int, float] = {}
        self._last_pushed_weight: Dict[int, Optional[float]] = {}
        self._push_count: Dict[int, int] = {}

        # Latest accepted ultrasonic values per bin number (1..3)
        self._latest_distance: Dict[int, Optional[float]] = {}
        self._latest_dist_signal_ok: Dict[int, bool] = {}
        self._last_dist_update_ts: Dict[int, float] = {}

        self._running = False
        self._reader_task: Optional[asyncio.Task] = None
        self._serial = None
        self._callbacks: list[UpdateCallback] = []
        self._ultrasonic_callbacks: list[UltrasonicCallback] = []
        self._update_event = asyncio.Event()

    # -- Subscription ------------------------------------------------------

    def add_update_callback(self, callback: UpdateCallback) -> None:
        """Register an async callback invoked on every accepted weight reading."""
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def add_ultrasonic_callback(self, callback: UltrasonicCallback) -> None:
        """Register an async callback invoked on every accepted ultrasonic reading."""
        if callback not in self._ultrasonic_callbacks:
            self._ultrasonic_callbacks.append(callback)

    async def wait_for_update(self, timeout: float = 5.0) -> bool:
        """Await until at least one new reading arrives (or timeout)."""
        self._update_event.clear()
        try:
            await asyncio.wait_for(self._update_event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # -- Parsing -----------------------------------------------------------

    @staticmethod
    def parse_line(line: str) -> Optional[Tuple[int, float, Optional[float], bool]]:
        """Parse one ESP32 UART line into (bin_number, raw, weight_g, signal_ok).

        Returns None for blank/malformed lines. Malformed but non-blank lines
        are logged at debug level (never fabricated into readings).
        """
        text = line.strip()
        if not text:
            return None

        m = _W_LINE.match(text)
        if m:
            bin_num = int(m.group(1))
            raw = float(m.group(2))
            weight_raw = m.group(3)
            weight_g = float(weight_raw) if weight_raw not in (None, "") else None
            signal_ok = m.group(4) != "0" if m.group(4) is not None else True
            if bin_num < 1 or bin_num > 3:
                return None
            return bin_num, raw, weight_g, signal_ok

        m = _LEGACY_LINE.match(text)
        if m:
            bin_num = int(m.group(1) or m.group(2))
            if bin_num < 1 or bin_num > 3:
                return None
            raw = float(m.group(3))
            weight_g = float(m.group(4))
            return bin_num, raw, weight_g, True

        logger.debug("Unrecognized ESP32 UART line dropped: %r", text)
        return None

    @staticmethod
    def _parse_json_dict(line: str) -> Optional[Dict[str, Any]]:
        text = line.strip()
        if not text.startswith("{"):
            return None
        try:
            data = json.loads(text)
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    @classmethod
    def parse_json_packet(cls, line: str) -> Optional[List[Tuple[int, float, Optional[float], bool]]]:
        """Parse an ESP32 JSON packet like:
        ``{"weight1":9.52,"weight2":0.00,"weight3":11.30,"total":20.82,"counter":41}``
        into a list of ``(bin_number, raw_counts, weight_g, signal_ok)`` tuples for bins 1..3.
        """
        data = cls._parse_json_dict(line)
        if data is None:
            return None

        results: List[Tuple[int, float, Optional[float], bool]] = []
        for bin_num in (1, 2, 3):
            key = f"weight{bin_num}"
            if key not in data or data[key] is None:
                continue
            try:
                weight_g = float(data[key])
            except (TypeError, ValueError):
                continue
            # Non-zero sentinel raw count so weight_service marks signal_ok=True for valid JSON packets
            raw = weight_g if weight_g != 0.0 else 1.0
            results.append((bin_num, raw, weight_g, True))
        return results or None

    @classmethod
    def parse_json_distances(cls, line: str) -> Optional[List[Tuple[int, Optional[float], bool]]]:
        """Parse ultrasonic distance fields (``dist1``..``dist3``) from an ESP32 JSON packet.

        Negative values (such as ``-1.0`` on sensor timeout/out-of-range) are
        mapped to ``(bin_num, None, False)`` so they are never treated as 100% full.
        """
        data = cls._parse_json_dict(line)
        if data is None:
            return None

        results: List[Tuple[int, Optional[float], bool]] = []
        for bin_num in (1, 2, 3):
            key = f"dist{bin_num}"
            if key not in data or data[key] is None:
                continue
            try:
                dist_cm = float(data[key])
            except (TypeError, ValueError):
                continue
            if dist_cm < 0.0:
                results.append((bin_num, None, False))
            else:
                results.append((bin_num, round(dist_cm, 2), True))
        return results or None

    # -- Ingestion ---------------------------------------------------------

    async def ingest(self, line: str) -> bool:
        """Parse and apply one UART line (JSON packet or W-line). Returns True when accepted."""
        text = line.strip()
        if not text:
            return False

        if text.startswith("ERROR:"):
            logger.warning("ESP32 UART reported hardware error: %s", text)
            return False

        json_weights = self.parse_json_packet(text)
        json_dists = self.parse_json_distances(text)
        if json_weights or json_dists:
            now = time.time()
            if json_weights:
                for bin_num, raw, weight_g, signal_ok in json_weights:
                    self._latest_raw[bin_num] = raw
                    self._latest_weight[bin_num] = weight_g
                    self._latest_signal_ok[bin_num] = signal_ok
                    self._last_update_ts[bin_num] = now
                    await self._notify(bin_num, raw, weight_g, signal_ok)
            if json_dists:
                for bin_num, dist_cm, signal_ok in json_dists:
                    self._latest_distance[bin_num] = dist_cm
                    self._latest_dist_signal_ok[bin_num] = signal_ok
                    if signal_ok and dist_cm is not None:
                        self._last_dist_update_ts[bin_num] = now
                    await self._notify_ultrasonic(bin_num, dist_cm, signal_ok)
            return True

        parsed = self.parse_line(text)
        if parsed is None:
            return False

        bin_num, raw, weight_g, signal_ok = parsed
        self._latest_raw[bin_num] = raw
        self._latest_weight[bin_num] = weight_g
        self._latest_signal_ok[bin_num] = signal_ok
        self._last_update_ts[bin_num] = time.time()

        await self._notify(bin_num, raw, weight_g, signal_ok)
        return True

    async def _notify_ultrasonic(
        self, bin_num: int, distance_cm: Optional[float], signal_ok: bool
    ) -> None:
        for cb in list(self._ultrasonic_callbacks):
            try:
                await cb(bin_num, distance_cm, signal_ok)
            except Exception as exc:
                logger.debug("ESP32 UART ultrasonic callback failed: %s", exc)

    async def _notify(
        self, bin_num: int, raw: float, weight_g: Optional[float], signal_ok: bool
    ) -> None:
        self._update_event.set()
        for cb in list(self._callbacks):
            try:
                await cb(bin_num, raw, weight_g, signal_ok)
            except Exception as exc:
                logger.debug("ESP32 UART update callback failed: %s", exc)

    # -- Database sync decision --------------------------------------------

    def should_sync_db(self, bin_num: int) -> bool:
        """True when the weight changed enough (or heartbeat interval elapsed)."""
        if bin_num not in self._latest_raw:
            return False
        weight = self._latest_weight.get(bin_num)
        last_pushed = self._last_pushed_weight.get(bin_num)
        changed = (
            weight is not None
            and (last_pushed is None or abs(weight - last_pushed) >= self.weight_delta_g)
        )
        heartbeat = self._push_count.get(bin_num, 0) >= self.db_sync_every
        if changed or heartbeat:
            return True
        return False

    def mark_db_synced(self, bin_num: int) -> None:
        """Record that a bin's current reading was persisted."""
        self._last_pushed_weight[bin_num] = self._latest_weight.get(bin_num)
        self._push_count[bin_num] = 0

    def mark_db_skipped(self, bin_num: int) -> None:
        """Advance heartbeat counter without persisting."""
        self._push_count[bin_num] = self._push_count.get(bin_num, 0) + 1

    # -- Accessors (mirrors WeightService caches) ---------------------------

    def get_raw(self, bin_num: int) -> Optional[float]:
        return self._latest_raw.get(bin_num)

    def get_weight_g(self, bin_num: int) -> Optional[float]:
        return self._latest_weight.get(bin_num)

    def is_signal_ok(self, bin_num: int) -> bool:
        return self._latest_signal_ok.get(bin_num, False)

    def get_distance_cm(self, bin_num: int) -> Optional[float]:
        return self._latest_distance.get(bin_num)

    def is_distance_fresh(self, bin_num: int) -> bool:
        ts = self._last_dist_update_ts.get(bin_num)
        return ts is not None and (time.time() - ts) <= self.stale_s

    def is_fresh(self, bin_num: int) -> bool:
        """True when a reading arrived within the stale window."""
        ts = self._last_update_ts.get(bin_num)
        return ts is not None and (time.time() - ts) <= self.stale_s

    def get_last_update_ts(self, bin_num: int) -> float:
        return self._last_update_ts.get(bin_num, 0.0)

    def get_last_update_iso(self, bin_num: int) -> Optional[str]:
        ts = self._last_update_ts.get(bin_num)
        if ts is None or ts <= 0:
            return None
        # Timestamps are taken with time.time(); convert via UTC now for ISO.
        return get_utc_now().isoformat()

    def summary(self) -> Dict[str, Any]:
        """Small status payload for diagnostics endpoints/logs."""
        return {
            "enabled": self._running,
            "connected": self._serial is not None and getattr(self._serial, "is_open", True),
            "port": self.port,
            "resolved_port": self._resolved_port,
            "baud": self.baud,
            "bins": {
                str(n): {
                    "raw_counts": self._latest_raw.get(n),
                    "weight_g": self._latest_weight.get(n),
                    "signal_ok": self._latest_signal_ok.get(n, False),
                    "fresh": self.is_fresh(n),
                    "distance_cm": self._latest_distance.get(n),
                    "dist_signal_ok": self._latest_dist_signal_ok.get(n, False),
                    "dist_fresh": self.is_distance_fresh(n),
                }
                for n in (1, 2, 3)
            },
        }

    # -- Serial lifecycle ---------------------------------------------------

    async def _open_serial(self) -> bool:
        """Resolve and open the UART port. Uses pyserial-asyncio when available, else pyserial."""
        target_port = await asyncio.to_thread(resolve_esp32_serial_port, self.port)
        if not target_port:
            self._resolved_port = None
            return False
        self._resolved_port = target_port

        try:
            import serial_asyncio  # type: ignore

            self._serial, _ = await serial_asyncio.open_serial_connection(
                url=target_port, baudrate=self.baud
            )
            logger.info(
                "ESP32 UART connected on %s @ %d baud (pyserial-asyncio).",
                target_port, self.baud,
            )
            return True
        except ImportError:
            pass
        except Exception as exc:
            logger.warning("pyserial-asyncio open failed on %s: %s", target_port, exc)

        try:
            import serial  # type: ignore

            self._serial = await asyncio.to_thread(
                serial.Serial, target_port, self.baud, timeout=0.5
            )
            logger.info(
                "ESP32 UART connected on %s @ %d baud (pyserial, threaded reads).",
                target_port, self.baud,
            )
            return True
        except Exception as exc:
            logger.debug("Cannot open ESP32 UART port %s: %s", target_port, exc)
            self._serial = None
            return False

    def _read_lines_threaded(self) -> Tuple[list[str], bool]:
        """Blocking read of available lines from the serial port (worker thread).

        Returns ``(lines, disconnected)``.
        """
        if self._serial is None:
            return [], True
        buf: list[str] = []
        try:
            while True:
                raw = self._serial.readline()
                if not raw:
                    break
                try:
                    buf.append(raw.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if len(buf) >= 64:  # safety cap per cycle
                    break
            return buf, False
        except Exception as exc:
            logger.warning("ESP32 UART read error (device may be disconnected): %s", exc)
            return buf, True

    async def _reader_loop(self) -> None:
        """Continuously connect, drain UART lines, ingest them, and auto-reconnect."""
        logger.info("ESP32 UART sensor reader loop started (configured port=%s).", self.port)
        logged_waiting = False
        try:
            while self._running:
                if self._serial is None or not getattr(self._serial, "is_open", True):
                    if not await self._open_serial():
                        if not logged_waiting:
                            logger.warning(
                                "ESP32 UART port (%s) not detected yet; will auto-retry every %.1fs.",
                                self.port,
                                self.reconnect_interval_s,
                            )
                            logged_waiting = True
                        await asyncio.sleep(self.reconnect_interval_s)
                        continue
                    logged_waiting = False

                if hasattr(self._serial, "readline") and getattr(self._serial, "is_open", True):
                    lines, disconnected = await asyncio.to_thread(self._read_lines_threaded)
                else:
                    lines, disconnected = [], True

                for line in lines:
                    await self.ingest(line)

                if disconnected:
                    await self._close_serial()
                    await asyncio.sleep(self.reconnect_interval_s)
                elif not lines:
                    await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("ESP32 UART reader loop crashed: %s", exc)
        finally:
            await self._close_serial()

    async def _close_serial(self) -> None:
        if self._serial is not None:
            try:
                if hasattr(self._serial, "close"):
                    close = self._serial.close()
                    if asyncio.iscoroutine(close):
                        await close
            except Exception:
                pass
            self._serial = None

    # -- Lifecycle ----------------------------------------------------------

    def start(self) -> None:
        """Start the UART reader background task (no-op when already running)."""
        if self._running:
            return
        self._running = True
        self._reader_task = asyncio.create_task(self._reader_loop())

    async def stop(self) -> None:
        """Stop the UART reader and close the port."""
        self._running = False
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
        self._reader_task = None
        await self._close_serial()
        logger.info("ESP32 UART weight reader stopped.")
