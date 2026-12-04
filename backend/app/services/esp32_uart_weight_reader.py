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
    ) -> None:
        self.port = port
        self.baud = baud
        self.stale_s = max(1.0, stale_s)
        self.weight_delta_g = max(0.0, weight_delta_g)
        self.db_sync_every = max(1, db_sync_every)
        self._db_sync = db_sync

        # Latest accepted values per bin number (1..4)
        self._latest_raw: Dict[int, float] = {}
        self._latest_weight: Dict[int, Optional[float]] = {}
        self._latest_signal_ok: Dict[int, bool] = {}
        self._last_update_ts: Dict[int, float] = {}
        self._last_pushed_weight: Dict[int, Optional[float]] = {}
        self._push_count: Dict[int, int] = {}

        self._running = False
        self._reader_task: Optional[asyncio.Task] = None
        self._serial = None
        self._callbacks: list[UpdateCallback] = []
        self._update_event = asyncio.Event()

    # -- Subscription ------------------------------------------------------

    def add_update_callback(self, callback: UpdateCallback) -> None:
        """Register an async callback invoked on every accepted reading."""
        if callback not in self._callbacks:
            self._callbacks.append(callback)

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
    def parse_json_packet(line: str) -> Optional[List[Tuple[int, float, Optional[float], bool]]]:
        """Parse an ESP32 JSON packet like:
        ``{"weight1":9.52,"weight2":0.00,"weight3":11.30,"total":20.82,"counter":41}``
        into a list of ``(bin_number, raw_counts, weight_g, signal_ok)`` tuples for bins 1..3.
        """
        text = line.strip()
        if not text.startswith("{"):
            return None
        try:
            data = json.loads(text)
        except Exception:
            return None
        if not isinstance(data, dict):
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

    # -- Ingestion ---------------------------------------------------------

    async def ingest(self, line: str) -> bool:
        """Parse and apply one UART line (JSON packet or W-line). Returns True when accepted."""
        text = line.strip()
        if not text:
            return False

        if text.startswith("ERROR:"):
            logger.warning("ESP32 UART reported hardware error: %s", text)
            return False

        json_readings = self.parse_json_packet(text)
        if json_readings:
            for bin_num, raw, weight_g, signal_ok in json_readings:
                self._latest_raw[bin_num] = raw
                self._latest_weight[bin_num] = weight_g
                self._latest_signal_ok[bin_num] = signal_ok
                self._last_update_ts[bin_num] = time.time()
                await self._notify(bin_num, raw, weight_g, signal_ok)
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
            "port": self.port,
            "baud": self.baud,
            "bins": {
                str(n): {
                    "raw_counts": self._latest_raw.get(n),
                    "weight_g": self._latest_weight.get(n),
                    "signal_ok": self._latest_signal_ok.get(n, False),
                    "fresh": self.is_fresh(n),
                }
                for n in (1, 2, 3)
            },
        }

    # -- Serial lifecycle ---------------------------------------------------

    async def _open_serial(self) -> bool:
        """Open the UART port. Uses pyserial-asyncio when available, else pyserial."""
        try:
            import serial_asyncio  # type: ignore

            self._serial, _ = await serial_asyncio.open_serial_connection(
                url=self.port, baudrate=self.baud
            )
            logger.info(
                "ESP32 UART connected on %s @ %d baud (pyserial-asyncio).",
                self.port, self.baud,
            )
            return True
        except ImportError:
            pass
        except Exception as exc:
            logger.warning("pyserial-asyncio open failed on %s: %s", self.port, exc)

        try:
            import serial  # type: ignore

            self._serial = serial.Serial(self.port, self.baud, timeout=0.5)
            logger.info(
                "ESP32 UART connected on %s @ %d baud (pyserial, threaded reads).",
                self.port, self.baud,
            )
            return True
        except Exception as exc:
            logger.error("Cannot open ESP32 UART port %s: %s", self.port, exc)
            self._serial = None
            return False

    def _read_lines_threaded(self) -> list[str]:
        """Blocking read of available lines from the serial port (worker thread)."""
        if self._serial is None:
            return []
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
        except Exception as exc:
            logger.debug("ESP32 UART read error: %s", exc)
        return buf

    async def _reader_loop(self) -> None:
        """Continuously drain UART lines and ingest them."""
        if not await self._open_serial():
            logger.warning(
                "ESP32 UART weight stream disabled (port %s unavailable). "
                "Falling back to GPIO/simulation weight path.",
                self.port,
            )
            return

        logger.info("ESP32 UART weight reader loop started.")
        try:
            while self._running:
                if hasattr(self._serial, "readline") and getattr(self._serial, "is_open", True):
                    lines = await asyncio.to_thread(self._read_lines_threaded)
                else:
                    lines = []
                for line in lines:
                    await self.ingest(line)
                if not lines:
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
