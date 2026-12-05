"""
Sortyx 2.0 — Weight Monitoring & HX711 Load Cell Service.

Coordinates three independent HX711 24-bit load cell amplifiers:
  - Bin 1 (Plastic):        DT=GPIO 5,  SCK=GPIO 11
  - Bin 2 (Metal):          DT=GPIO 13, SCK=GPIO 19
  - Bin 3 (Non-Recyclable):DT=GPIO 26, SCK=GPIO 21

Key architectural requirements:
1. Handle uncalibrated offsets (Tare and Scale default to None/empty).
2. Report weight as unavailable (None) with display "Not Calibrated" until calibrated.
3. NEVER report fabricated weights.
4. Provide independent per-bin tare() and calibrate(known_weight_g) functions.
5. Strict isolation: failure or timeout on one bin's load cell never impacts the others.
6. Enforce WEIGHT_RULE=false: weight data is strictly for monitoring and analytics;
   it MUST NEVER alter classification decisions, safety overrides, or bin selection.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.hardware.hx711 import HX711Controller
from app.models.enums import BinId, SensorStatus
from app.services.esp32_uart_weight_reader import ESP32UartWeightReader
from app.utils.time_utils import get_utc_now

logger = get_logger(__name__)


class WeightService:
    """Manages HX711 load cell readings and calibration across all bins."""

    def __init__(
        self,
        simulation_mode: bool = True,
        weight_rule_enabled: bool = False,
    ) -> None:
        self.simulation_mode = simulation_mode
        self.weight_rule_enabled = weight_rule_enabled
        settings = get_settings()

        # Enforce WEIGHT_RULE=false constraint from settings
        if settings.hardware.weight_rule is not None:
            self.weight_rule_enabled = settings.hardware.weight_rule

        if self.weight_rule_enabled:
            logger.warning(
                "WEIGHT_RULE is enabled in configuration, but safety constraint dictates "
                "weight must NOT override AI classification."
            )

        # Initialize independent controllers for each bin
        self._controllers: Dict[BinId, HX711Controller] = {
            BinId.GLASS_METAL: HX711Controller(
                dt_pin=settings.hardware.hx711_dt_1,
                sck_pin=settings.hardware.hx711_sck_1,
                tare_offset=settings.hardware.hx711_tare_1,
                scale_factor=settings.hardware.hx711_scale_1,
                simulation_mode=simulation_mode,
                bin_name="glass_metal",
            ),
            BinId.RECYCLABLE: HX711Controller(
                dt_pin=settings.hardware.hx711_dt_2,
                sck_pin=settings.hardware.hx711_sck_2,
                tare_offset=settings.hardware.hx711_tare_2,
                scale_factor=settings.hardware.hx711_scale_2,
                simulation_mode=simulation_mode,
                bin_name="recyclable",
            ),
            BinId.NON_RECYCLABLE: HX711Controller(
                dt_pin=settings.hardware.hx711_dt_3,
                sck_pin=settings.hardware.hx711_sck_3,
                tare_offset=settings.hardware.hx711_tare_3,
                scale_factor=settings.hardware.hx711_scale_3,
                simulation_mode=simulation_mode,
                bin_name="non_recyclable",
            ),
        }

        # Cached weights per bin
        self._latest_weights: Dict[BinId, Optional[float]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }

        # Cached raw ADC counts per bin (works even when uncalibrated)
        self._latest_raw: Dict[BinId, Optional[float]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }
        # Signal health: True only when real ADC samples were received recently
        self._signal_ok: Dict[BinId, bool] = {
            BinId.GLASS_METAL: False,
            BinId.RECYCLABLE: False,
            BinId.NON_RECYCLABLE: False,
        }

        # Per-bin configured maximum weight capacity (grams), None if unconfigured
        self._max_weight_g: Dict[BinId, Optional[float]] = {
            b: settings.hardware.get_bin_max_weight_g(b.bin_number)
            for b in (BinId.GLASS_METAL, BinId.RECYCLABLE, BinId.NON_RECYCLABLE)
        }
        self._weight_warning_pct: float = float(settings.hardware.weight_warning_pct)
        self._weight_critical_pct: float = float(settings.hardware.weight_critical_pct)

        # Latest valid read timestamps (UTC ISO string) per bin
        self._last_read_at: Dict[BinId, Optional[str]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }

        # Supabase gateway injected after construction (see set_supabase_ref)
        self._supabase_ref: Any = None

        # Per-bin lock lazily initialized on active event loop
        self._locks: Dict[BinId, asyncio.Lock] = {}
        self._running: bool = False
        self._bg_task: Optional[asyncio.Task] = None
        self.read_interval_s: float = 2.0

        # ESP32 UART bridge (when enabled, load cell data arrives pre-converted
        # over serial instead of being bit-banged on Pi GPIO).
        self._uart_reader: Optional[ESP32UartWeightReader] = None
        if settings.hardware.esp32_uart_enabled:
            self._uart_reader = ESP32UartWeightReader(
                port=settings.hardware.esp32_uart_port,
                baud=settings.hardware.esp32_uart_baud,
                stale_s=settings.hardware.esp32_uart_stale_s,
                weight_delta_g=settings.hardware.esp32_weight_delta_g,
                db_sync_every=settings.hardware.esp32_db_sync_every,
                db_sync=self._persist_uart_reading,
            )
            self._uart_reader.add_update_callback(self._on_uart_update)
            logger.info(
                "Weight service using ESP32 UART stream (%s @ %d baud).",
                settings.hardware.esp32_uart_port,
                settings.hardware.esp32_uart_baud,
            )

    # ------------------------------------------------------------------
    # ESP32 UART ingestion
    # ------------------------------------------------------------------

    @staticmethod
    def _bin_by_number(bin_number: int) -> Optional[BinId]:
        return {
            1: BinId.GLASS_METAL,
            2: BinId.RECYCLABLE,
            3: BinId.NON_RECYCLABLE,
        }.get(bin_number)

    async def _on_uart_update(
        self,
        bin_number: int,
        raw_counts: float,
        weight_g: Optional[float],
        signal_ok: bool,
    ) -> None:
        """Apply one ESP32 UART reading instantly: cache update + WS broadcast."""
        from app.api.websocket import ws_manager

        bin_id = self._bin_by_number(bin_number)
        if bin_id is None:
            return

        self._latest_raw[bin_id] = raw_counts
        self._signal_ok[bin_id] = signal_ok and raw_counts != 0
        if weight_g is not None:
            self._latest_weights[bin_id] = max(0.0, weight_g)
        self._last_read_at[bin_id] = get_utc_now().isoformat()

        # Instant UI push — no polling wait, no dedup throttling here beyond the
        # cheap value comparison in the reader's broadcast helper.
        try:
            summary = self.get_bin_weight_summary(bin_id)
            await ws_manager.broadcast_json({
                "type": "weight_update",
                "payload": self._build_weight_update_payload(bin_id, summary),
            })
        except Exception as exc:
            logger.debug("UART weight WS broadcast failed for bin %d: %s", bin_number, exc)

    async def _persist_uart_reading(
        self, bin_number: int, raw_counts: float, weight_g: Optional[float]
    ) -> None:
        """Persist one UART reading to the Supabase load-cell columns."""
        try:
            from app.services.supabase_service import SupabaseService

            supabase = self._supabase_ref
            if supabase is None or not isinstance(supabase, SupabaseService):
                return
            bin_id = self._bin_by_number(bin_number)
            if bin_id is None:
                return
            await supabase.record_load_cell_reading(
                category=bin_id.value,
                weight_g=weight_g,
                raw_counts=raw_counts,
                load_cell_status=self.get_bin_weight_summary(bin_id)["load_cell_status"],
            )
        except Exception as exc:
            logger.debug("UART weight DB sync failed for bin %d: %s", bin_number, exc)

    def set_supabase_ref(self, supabase_service: Any) -> None:
        """Inject the SupabaseService used for load-cell persistence."""
        self._supabase_ref = supabase_service

    def register_ultrasonic_callback(self, callback: Any) -> None:
        """Forward ESP32 UART ultrasonic readings to UltrasonicService when UART is enabled."""
        if self._uart_reader is not None:
            self._uart_reader.add_ultrasonic_callback(callback)

    def start_uart_reader(self) -> None:
        """Start the ESP32 UART stream reader (no-op when disabled)."""
        if self._uart_reader:
            self._uart_reader.start()

    async def stop_uart_reader(self) -> None:
        """Stop the ESP32 UART stream reader."""
        if self._uart_reader:
            await self._uart_reader.stop()

    @property
    def uart_active(self) -> bool:
        """True when ESP32 UART bridge is enabled and its task is running."""
        r = self._uart_reader
        return bool(r and r._running)

    def get_uart_summary(self) -> Optional[Dict[str, Any]]:
        return self._uart_reader.summary() if self._uart_reader else None

    def _get_lock(self, bin_id: BinId) -> asyncio.Lock:
        """Lazily initialize asyncio.Lock on current event loop."""
        if bin_id not in self._locks:
            self._locks[bin_id] = asyncio.Lock()
        return self._locks[bin_id]

    def get_controller(self, bin_id: BinId) -> Optional[HX711Controller]:
        """Get the low-level HX711 controller for a bin."""
        return self._controllers.get(bin_id)

    def is_calibrated(self, bin_id: BinId) -> bool:
        """Check if load cell for a bin has valid calibration parameters (or held ESP32 UART grams)."""
        if (
            self.uart_active
            and self._uart_reader is not None
            and self._latest_weights.get(bin_id) is not None
        ):
            return True
        ctrl = self._controllers.get(bin_id)
        return ctrl.is_calibrated if ctrl else False

    def get_sensor_status(self, bin_id: BinId) -> SensorStatus:
        """Evaluate status of the HX711 sensor."""
        ctrl = self._controllers.get(bin_id)
        if self.uart_active:
            # ESP32 UART mode: status is driven by the serial stream freshness.
            bin_num = bin_id.bin_number
            if self._uart_reader and self._uart_reader.is_fresh(bin_num):
                return SensorStatus.ONLINE
            return SensorStatus.OFFLINE
        if not ctrl or ctrl.dt_pin < 0 or ctrl.sck_pin < 0:
            return SensorStatus.NOT_CONFIGURED

        if self.simulation_mode:
            return SensorStatus.SIMULATION

        if not ctrl.is_calibrated:
            return SensorStatus.UNCALIBRATED

        return SensorStatus.ONLINE

    def read_weight(self, bin_id: BinId) -> Optional[float]:
        """Synchronously read weight in grams.

        Returns None if in simulation, uncalibrated, or on timeout.
        Never fabricates weights. Also caches raw ADC counts so that
        uncalibrated but electrically-connected load cells remain visible.
        In ESP32 UART mode the caches are fed by the serial stream, so this
        simply returns the latest UART value without touching GPIO.
        """
        if self.uart_active and self._uart_reader:
            weight = self._uart_reader.get_weight_g(bin_id.bin_number)
            raw = self._uart_reader.get_raw(bin_id.bin_number)
            if raw is not None:
                self._latest_raw[bin_id] = raw
                self._signal_ok[bin_id] = self._uart_reader.is_signal_ok(bin_id.bin_number)
            if weight is not None:
                self._latest_weights[bin_id] = weight
                self._last_read_at[bin_id] = get_utc_now().isoformat()
            return weight

        ctrl = self._controllers.get(bin_id)
        if not ctrl:
            return None

        if self.simulation_mode:
            return None

        # Always try to grab a raw reading for connection/signal diagnostics,
        # regardless of calibration state.
        # A physically connected HX711 always shows ADC noise; three identical
        # all-zero conversions mean the cell is detached or unpowered.
        try:
            if ctrl._initialized and ctrl._gpio is not None:
                raw = ctrl.read_average_raw(samples=3, timeout_s=self.read_interval_s)
                self._latest_raw[bin_id] = raw
                # Reject rail/open-wire constants (0x000000 -> 0, 0xFFFFFF -> -1, 0x7FFFFF -> 8388607)
                self._signal_ok[bin_id] = (
                    raw is not None
                    and abs(raw) > 1.5
                    and abs(raw - 8388607.0) > 0.5
                )
        except Exception:
            self._signal_ok[bin_id] = False

        if not ctrl.is_calibrated:
            return None

        try:
            val = ctrl.read_weight_g()
            self._latest_weights[bin_id] = val
            if val is not None:
                self._last_read_at[bin_id] = get_utc_now().isoformat()
            return val
        except Exception as exc:
            logger.error("Error reading weight for bin '%s': %s", bin_id.value, exc)
            return None

    async def read_weight_async(self, bin_id: BinId, samples: int = 1) -> Optional[float]:
        """Asynchronously read weight in grams off-thread with per-bin locking."""
        ctrl = self._controllers.get(bin_id)
        if not ctrl or self.simulation_mode or not ctrl.is_calibrated:
            return None

        lock = self._get_lock(bin_id)
        async with lock:
            val = await asyncio.to_thread(ctrl.read_weight_g, samples)
            self._latest_weights[bin_id] = val
            if val is not None:
                self._last_read_at[bin_id] = get_utc_now().isoformat()
            return val

    async def tare_bin(self, bin_id: BinId, samples: int = 15) -> Optional[float]:
        """Perform tare zero-offset calibration for the specified bin."""
        ctrl = self._controllers.get(bin_id)
        if not ctrl or self.simulation_mode:
            return None

        lock = self._get_lock(bin_id)
        async with lock:
            return await asyncio.to_thread(ctrl.tare, samples)

    async def calibrate_bin(
        self,
        bin_id: BinId,
        known_weight_g: float,
        samples: int = 15,
    ) -> Optional[float]:
        """Calculate and store scale factor given a known reference mass."""
        ctrl = self._controllers.get(bin_id)
        if not ctrl or self.simulation_mode:
            return None

        lock = self._get_lock(bin_id)
        async with lock:
            return await asyncio.to_thread(ctrl.calibrate, known_weight_g, samples)

    def get_bin_weight_summary(self, bin_id: BinId) -> Dict[str, Any]:
        """Get structured status and weight report for a specific bin."""
        ctrl = self._controllers.get(bin_id)
        status = self.get_sensor_status(bin_id)
        val_g = self._latest_weights.get(bin_id)
        uart_calibrated = (
            self.uart_active
            and self._uart_reader is not None
            and val_g is not None
        )
        is_cal = (ctrl.is_calibrated if ctrl else False) or uart_calibrated
        weight_kg = round(val_g / 1000.0, 2) if (val_g is not None and is_cal) else None
        max_weight_g = self._max_weight_g.get(bin_id)
        capacity_configured = max_weight_g is not None and max_weight_g > 0
        weight_percentage: Optional[float] = (
            round(max(0.0, min(100.0, (val_g / max_weight_g) * 100.0)), 1)
            if (is_cal and val_g is not None and capacity_configured and max_weight_g is not None)
            else None
        )

        if not is_cal:
            weight_display = "Not Calibrated"
        elif weight_kg is not None:
            weight_display = f"{weight_kg:.2f} kg"
        else:
            weight_display = "Not Calibrated"

        # Physical wiring detection:
        # 1. Not in simulation, controller initialized, GPIO present.
        # 2. DT pin actually toggles / recent real ADC samples received.
        wired = False
        if self.uart_active and self._uart_reader:
            # ESP32 UART mode: wired once serial stream has delivered readings for this bin.
            wired = self._uart_reader.is_fresh(bin_id.bin_number) or (val_g is not None)
        elif not self.simulation_mode and ctrl and getattr(ctrl, "_initialized", False) and getattr(ctrl, "_gpio", None) is not None:
            try:
                if self._signal_ok.get(bin_id, False):
                    wired = True
                elif bool(ctrl.is_ready()):
                    raw_now = ctrl.read_average_raw(samples=3)
                    if (
                        raw_now is not None
                        and abs(raw_now) > 1.5
                        and abs(raw_now - 8388607.0) > 0.5
                    ):
                        self._latest_raw[bin_id] = raw_now
                        self._signal_ok[bin_id] = True
                        wired = True
            except Exception:
                wired = False

        if is_cal and weight_kg is not None:
            load_cell_status = "Load Cell Connected"
        elif wired:
            load_cell_status = "Load Cell Signal OK — Not Calibrated"
        elif self._latest_raw.get(bin_id) is not None:
            # Pins claimed and readable, but flatlined at zero → cell detached/unpowered
            load_cell_status = "Load Cell No Signal"
        elif not self.simulation_mode and ctrl and getattr(ctrl, "_initialized", False):
            load_cell_status = "Load Cell No Signal"
        else:
            load_cell_status = "Load Cell Disconnected"

        return {
            "bin": bin_id.value,
            "bin_number": bin_id.bin_number,
            "category": bin_id.value,
            "displayName": bin_id.display_name,
            "title": bin_id.full_title,
            "weight_g": val_g if is_cal else None,
            "weight_kg": weight_kg,
            "weight_percentage": weight_percentage,
            "max_weight_g": max_weight_g,
            "weight_capacity_configured": capacity_configured,
            "weight_warning_pct": self._weight_warning_pct,
            "weight_critical_pct": self._weight_critical_pct,
            "weight_updated_at": self._last_read_at.get(bin_id),
            "weight_display": weight_display,
            "is_calibrated": is_cal,
            "load_cell_connected": wired,
            "load_cell_status": load_cell_status,
            "raw_counts": self._latest_raw.get(bin_id),
            "signal_ok": self._signal_ok.get(bin_id, False),
            "status": status.value,
            "tare_offset": ctrl.tare_offset if ctrl else None,
            "scale_factor": ctrl.scale_factor if ctrl else None,
            "dt_pin": ctrl.dt_pin if ctrl else None,
            "sck_pin": ctrl.sck_pin if ctrl else None,
        }

    def get_all_weights_summary(self) -> Dict[str, Dict[str, Any]]:
        """Return comprehensive weight sensor status across all three bins, including backward-compatible aliases."""
        res = {
            b.value: self.get_bin_weight_summary(b)
            for b in [BinId.GLASS_METAL, BinId.RECYCLABLE, BinId.NON_RECYCLABLE]
        }
        return res

    async def _poll_loop(self) -> None:
        """Background asynchronous polling worker reading each load cell and syncing UI."""
        logger.info("HX711 load cell background polling worker started (interval=%.1fs).", self.read_interval_s)
        from app.api.websocket import ws_manager

        while self._running:
            try:
                for b in (BinId.GLASS_METAL, BinId.RECYCLABLE, BinId.NON_RECYCLABLE):
                    if not self._running:
                        break
                    async with self._get_lock(b):
                        await asyncio.to_thread(self.read_weight, b)
                    summary = self.get_bin_weight_summary(b)
                    try:
                        await ws_manager.broadcast_json({
                            "type": "weight_update",
                            "payload": self._build_weight_update_payload(b, summary),
                        })
                    except Exception:
                        pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("HX711 polling loop cycle: %s", exc)

            try:
                await asyncio.sleep(self.read_interval_s)
            except asyncio.CancelledError:
                break

    @staticmethod
    def _build_weight_update_payload(bin_id: BinId, summary: Dict[str, Any]) -> Dict[str, Any]:
        """Build the canonical 'weight_update' WebSocket payload for a bin."""
        return {
            "bin_id": bin_id.value,
            "bin_number": bin_id.bin_number,
            "category": bin_id.value,
            "display_name": bin_id.display_name,
            "title": bin_id.full_title,
            "weight_kg": summary["weight_kg"],
            "weight_g": summary["weight_g"],
            "weight_percentage": summary["weight_percentage"],
            "max_weight_g": summary["max_weight_g"],
            "weight_capacity_configured": summary["weight_capacity_configured"],
            "weight_warning_pct": summary["weight_warning_pct"],
            "weight_critical_pct": summary["weight_critical_pct"],
            "weight_updated_at": summary["weight_updated_at"],
            "weight_display": summary["weight_display"],
            "is_calibrated": summary["is_calibrated"],
            "load_cell_connected": summary["load_cell_connected"],
            "load_cell_status": summary["load_cell_status"],
            "raw_counts": summary["raw_counts"],
            "signal_ok": summary["signal_ok"],
            "status": summary["status"],
        }

    def start_background_polling(self) -> None:
        """Start non-blocking periodic background load cell polling (skipped in UART mode)."""
        if self.uart_active:
            logger.info("HX711 GPIO background polling skipped (ESP32 UART mode active).")
            return
        if not self._running:
            self._running = True
            self._bg_task = asyncio.create_task(self._poll_loop())

    def stop_background_polling(self) -> None:
        """Stop background load cell polling worker cleanly."""
        self._running = False
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            self._bg_task = None
        logger.info("HX711 load cell background polling stopped.")

