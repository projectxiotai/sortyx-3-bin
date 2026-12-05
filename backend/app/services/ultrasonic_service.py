"""
Sortyx 2.0 — Ultrasonic Bin Fill & Deposit Monitoring Service.

Manages independent HC-SR04 ultrasonic distance sensors across all three bins:
  - Bin 1 (Plastic): TRIG=GPIO 17, ECHO=GPIO 24
  - Bin 2 (Metal):   TRIG=GPIO 22, ECHO=GPIO 27
  - Bin 3 (Non-Bio): TRIG=GPIO 23, ECHO=GPIO 6

Key architectural guarantees:
1. Independent per-bin reading and state tracking.
2. Async background polling (default every 10s via asyncio.to_thread) to never block camera or state machine.
3. Strict simulation / failure integrity: distances are real or None (NEVER fabricated).
4. Status reporting: ONLINE, OFFLINE, NOT_CONFIGURED, SIMULATION, ERROR.
5. Median filtering for noise rejection.
"""

from __future__ import annotations

import asyncio
import statistics
import threading
import time
from typing import Dict, List, Optional, Tuple

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.models.enums import BinId, SensorStatus
from app.schemas.hardware import HardwareConfig, UltrasonicConfig
from app.hardware.gpio_controller import GPIOController
from app.utils.time_utils import get_utc_now

logger = get_logger(__name__)


class UltrasonicService:
    """Monitors ultrasonic distance sensors and calculates fill levels."""

    DEFAULT_FILTER_SIZE: int = 3
    MIN_INTER_PING_INTERVAL_S: float = 0.06
    DEFAULT_OFFLINE_THRESHOLD: int = 3

    def __init__(
        self,
        config: Optional[HardwareConfig] = None,
        gpio_controller: Optional[GPIOController] = None,
        simulation_mode: bool = True,
        filter_size: int = DEFAULT_FILTER_SIZE,
        read_interval_s: Optional[float] = None,
        timeout_s: Optional[float] = None,
        min_ping_interval_s: float = MIN_INTER_PING_INTERVAL_S,
        offline_threshold: int = DEFAULT_OFFLINE_THRESHOLD,
    ) -> None:
        settings = get_settings()
        self.simulation_mode = simulation_mode
        self.filter_size = max(1, int(filter_size))
        self.gpio = gpio_controller or GPIOController(simulation_mode=simulation_mode)
        self.read_interval_s = read_interval_s or settings.hardware.sensor_read_interval_s
        self.timeout_s = timeout_s or settings.hardware.ultrasonic_timeout_s
        self.min_ping_interval_s = max(0.0, float(min_ping_interval_s))
        self.offline_threshold = max(1, int(offline_threshold))
        self._gpio_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._last_ping_monotonic: float = 0.0

        if config is None:
            self.config = HardwareConfig()
            self._sync_pins_from_settings(settings)
        else:
            self.config = config

        # Moving window of readings per bin
        self._history: Dict[BinId, List[float]] = {
            BinId.GLASS_METAL: [],
            BinId.RECYCLABLE: [],
            BinId.NON_RECYCLABLE: [],
        }

        # Latest validated distance per bin (kept until a newer valid reading arrives)
        self._latest_distances: Dict[BinId, Optional[float]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }

        # Last known-good distance per bin for UI/fill stability during transient read failures
        self._last_good_distances: Dict[BinId, Optional[float]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }

        # Timestamp (UTC ISO) of latest valid hardware distance reading per bin
        self._last_read_at: Dict[BinId, Optional[str]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }

        # Sensor status tracking & transient-failure hysteresis
        self._sensor_statuses: Dict[BinId, SensorStatus] = {}
        self._consecutive_failures: Dict[BinId, int] = {
            BinId.GLASS_METAL: 0,
            BinId.RECYCLABLE: 0,
            BinId.NON_RECYCLABLE: 0,
        }
        self._bg_task: Optional[asyncio.Task] = None
        self._running = False

        # ESP32 UART ingestion mode (explicitly enabled via set_uart_mode or main.py)
        self.uart_enabled: bool = False
        self._supabase_ref: Any = None
        self._last_synced_dist: Dict[BinId, Optional[float]] = {
            BinId.GLASS_METAL: None,
            BinId.RECYCLABLE: None,
            BinId.NON_RECYCLABLE: None,
        }
        self._uart_sync_skip_count: Dict[BinId, int] = {
            BinId.GLASS_METAL: 0,
            BinId.RECYCLABLE: 0,
            BinId.NON_RECYCLABLE: 0,
        }
        self._uart_dist_delta_cm: float = 0.5
        self._uart_db_sync_every: int = int(getattr(settings.hardware, "esp32_db_sync_every", 30))

        self._init_sensors()

    def _sync_pins_from_settings(self, settings) -> None:
        """Ensure pin assignments match confirmed HardwareSettings."""
        pin_mappings = {
            BinId.GLASS_METAL: (settings.hardware.ultrasonic_trig_1, settings.hardware.ultrasonic_echo_1),
            BinId.RECYCLABLE: (settings.hardware.ultrasonic_trig_2, settings.hardware.ultrasonic_echo_2),
            BinId.NON_RECYCLABLE: (settings.hardware.ultrasonic_trig_3, settings.hardware.ultrasonic_echo_3),
        }
        for b, (trig, echo) in pin_mappings.items():
            key = b.value
            if key not in self.config.bins:
                continue
            u_cfg = self.config.bins[key].ultrasonic
            if not u_cfg.is_configured:
                u_cfg.trigger_pin = trig
                u_cfg.echo_pin = echo
            empty_cm = settings.hardware.get_ultrasonic_empty_cm(b.bin_number)
            full_cm = settings.hardware.get_ultrasonic_full_cm(b.bin_number)
            if empty_cm > full_cm:
                u_cfg.empty_distance_cm = empty_cm
                u_cfg.full_distance_cm = full_cm

    def _get_bin_config(self, bin_id: BinId) -> UltrasonicConfig:
        key = bin_id.value
        if key in self.config.bins and self.config.bins[key].ultrasonic.is_configured:
            return self.config.bins[key].ultrasonic
        alias_map = {
            BinId.GLASS_METAL: "glass_metal",
            BinId.RECYCLABLE: "recyclable",
            BinId.NON_RECYCLABLE: "non_recyclable",
        }
        alias = alias_map.get(bin_id)
        if alias and alias in self.config.bins and self.config.bins[alias].ultrasonic.is_configured:
            return self.config.bins[alias].ultrasonic
        if key in self.config.bins:
            return self.config.bins[key].ultrasonic
        return UltrasonicConfig()

    def _init_sensors(self) -> None:
        """Initialize GPIO pin modes for configured sensors (skipped in UART mode)."""
        for b in BinId:
            cfg = self._get_bin_config(b)
            if self.uart_enabled:
                # In ESP32 UART mode, distances arrive over serial; start OFFLINE until first packet.
                self._sensor_statuses[b] = SensorStatus.OFFLINE
            elif not cfg.is_configured:
                self._sensor_statuses[b] = SensorStatus.NOT_CONFIGURED
                logger.info("Ultrasonic sensor for bin '%s' is NOT_CONFIGURED.", b.value)
            elif self.simulation_mode:
                self._sensor_statuses[b] = SensorStatus.SIMULATION
            else:
                success = self.gpio.setup_pins(cfg.trigger_pin, cfg.echo_pin)
                self._sensor_statuses[b] = SensorStatus.ONLINE if success else SensorStatus.ERROR

    def set_uart_mode(self, enabled: bool) -> None:
        """Enable or disable ESP32 UART ingestion mode."""
        self.uart_enabled = bool(enabled)
        if self.uart_enabled:
            with self._state_lock:
                for b in BinId:
                    if self._last_good_distances.get(b) is None:
                        self._sensor_statuses[b] = SensorStatus.OFFLINE
            logger.info("Ultrasonic service using ESP32 UART stream (GPIO polling disabled).")

    def set_supabase_ref(self, supabase_service: Any) -> None:
        """Inject the SupabaseService used for ultrasonic UART persistence."""
        self._supabase_ref = supabase_service

    @staticmethod
    def _bin_by_number(bin_number: int) -> Optional[BinId]:
        return {
            1: BinId.GLASS_METAL,
            2: BinId.RECYCLABLE,
            3: BinId.NON_RECYCLABLE,
        }.get(bin_number)

    async def ingest_uart_distance(
        self,
        bin_number: int,
        distance_cm: Optional[float],
        signal_ok: bool,
    ) -> None:
        """Apply one ESP32 UART ultrasonic reading: filter, cache, WS broadcast, and DB sync."""
        bin_id = self._bin_by_number(bin_number)
        if bin_id is None:
            return

        now_iso = get_utc_now().isoformat()
        with self._state_lock:
            if not signal_ok or distance_cm is None or distance_cm < 0.0:
                self._consecutive_failures[bin_id] = self._consecutive_failures.get(bin_id, 0) + 1
                last_good = self._last_good_distances.get(bin_id)
                if last_good is None or self._consecutive_failures[bin_id] >= self.offline_threshold:
                    self._sensor_statuses[bin_id] = SensorStatus.OFFLINE
                status = self._sensor_statuses[bin_id]
                dist_for_ui = last_good
            else:
                self._consecutive_failures[bin_id] = 0
                self._sensor_statuses[bin_id] = SensorStatus.ONLINE
                history = self._history[bin_id]
                history.append(float(distance_cm))
                if len(history) > self.filter_size:
                    history.pop(0)
                filtered = round(statistics.median(history), 2)
                self._latest_distances[bin_id] = filtered
                self._last_good_distances[bin_id] = filtered
                self._last_read_at[bin_id] = now_iso
                status = SensorStatus.ONLINE
                dist_for_ui = filtered

        fill_pct = self.calculate_fill_percentage(bin_id, dist_for_ui)
        fill_avail = dist_for_ui is not None and status == SensorStatus.ONLINE

        # Instant WebSocket broadcast so BinStatusCard updates immediately
        try:
            from app.api.websocket import ws_manager
            from app.schemas.websocket import BinStatusUpdate

            await ws_manager.broadcast(
                BinStatusUpdate(
                    bin_id=bin_id.value,
                    bin_number=bin_id.bin_number,
                    category=bin_id.value,
                    display_name=bin_id.display_name,
                    title=bin_id.full_title,
                    fill_percentage=fill_pct,
                    fill_available=fill_avail,
                    fill_updated_at=self.get_last_read_at(bin_id),
                    distance_cm=dist_for_ui,
                    sensor_status=status,
                )
            )
        except Exception as exc:
            logger.debug("UART ultrasonic WS broadcast failed for bin %d: %s", bin_number, exc)

        # Persist to Supabase on meaningful delta or heartbeat
        await self._maybe_persist_uart_reading(bin_id, dist_for_ui, fill_pct, status)

    async def _maybe_persist_uart_reading(
        self,
        bin_id: BinId,
        distance_cm: Optional[float],
        fill_percentage: float,
        status: SensorStatus,
    ) -> None:
        supabase = self._supabase_ref
        if supabase is None:
            return
        last_synced = self._last_synced_dist.get(bin_id)
        changed = (
            distance_cm is not None
            and (last_synced is None or abs(distance_cm - last_synced) >= self._uart_dist_delta_cm)
        )
        skipped = self._uart_sync_skip_count.get(bin_id, 0)
        heartbeat = skipped >= max(1, self._uart_db_sync_every)
        if not (changed or heartbeat):
            self._uart_sync_skip_count[bin_id] = skipped + 1
            return

        try:
            ok = await supabase.record_sensor_reading(
                category=bin_id.value,
                distance_cm=distance_cm,
                fill_percentage=fill_percentage,
                sensor_status=status,
            )
            if ok:
                self._last_synced_dist[bin_id] = distance_cm
                self._uart_sync_skip_count[bin_id] = 0
        except Exception as exc:
            logger.debug("UART ultrasonic DB sync failed for %s: %s", bin_id.value, exc)

    def _ping_sensor_locked(self, cfg: UltrasonicConfig) -> Optional[float]:
        """Serialize GPIO trigger/echo pulses with a minimum inter-ping settle delay."""
        with self._gpio_lock:
            if self.min_ping_interval_s > 0.0 and self._last_ping_monotonic > 0.0:
                elapsed = time.monotonic() - self._last_ping_monotonic
                if elapsed < self.min_ping_interval_s:
                    time.sleep(self.min_ping_interval_s - elapsed)
            try:
                return self.gpio.read_distance_cm(
                    cfg.trigger_pin,
                    cfg.echo_pin,
                    timeout_s=self.timeout_s,
                )
            finally:
                self._last_ping_monotonic = time.monotonic()

    def read_distance(self, bin_id: BinId) -> Optional[float]:
        """Synchronously take or retrieve filtered reading.

        Returns the latest valid distance. On transient single-ping failures,
        retains the previous known-good value and keeps ONLINE status until
        ``offline_threshold`` consecutive timeouts occur. Never fabricates distances.
        """
        if self.uart_enabled:
            with self._state_lock:
                return self._last_good_distances.get(bin_id)

        cfg = self._get_bin_config(bin_id)

        if not cfg.is_configured:
            with self._state_lock:
                self._sensor_statuses[bin_id] = SensorStatus.NOT_CONFIGURED
                return self._last_good_distances.get(bin_id)

        if self.simulation_mode:
            with self._state_lock:
                self._sensor_statuses[bin_id] = SensorStatus.SIMULATION
                return self._last_good_distances.get(bin_id)

        raw = self._ping_sensor_locked(cfg)
        with self._state_lock:
            if raw is None:
                self._consecutive_failures[bin_id] = self._consecutive_failures.get(bin_id, 0) + 1
                last_good = self._last_good_distances.get(bin_id)
                # Keep ONLINE through brief single-ping glitches once calibrated/online;
                # transition to OFFLINE if never seen or offline_threshold consecutive misses occur.
                if last_good is None or self._consecutive_failures[bin_id] >= self.offline_threshold:
                    self._sensor_statuses[bin_id] = SensorStatus.OFFLINE
                return last_good

            # Valid reading acquired
            self._consecutive_failures[bin_id] = 0
            self._sensor_statuses[bin_id] = SensorStatus.ONLINE
            history = self._history[bin_id]
            history.append(raw)
            if len(history) > self.filter_size:
                history.pop(0)

            filtered = round(statistics.median(history), 2)
            self._latest_distances[bin_id] = filtered
            self._last_good_distances[bin_id] = filtered
            self._last_read_at[bin_id] = get_utc_now().isoformat()
            return filtered

    async def read_distance_async(self, bin_id: BinId) -> Optional[float]:
        """Perform distance measurement off-thread to avoid event loop blocking."""
        return await asyncio.to_thread(self.read_distance, bin_id)

    def calculate_fill_percentage(self, bin_id: BinId, distance_cm: Optional[float]) -> float:
        """Calculate bin fill level (0.0 to 100.0%) from ultrasonic distance.

        empty_distance_cm: distance from sensor to empty bottom
        full_distance_cm: distance from sensor to full level near the top
        """
        if distance_cm is None:
            return 0.0

        cfg = self._get_bin_config(bin_id)
        empty = cfg.empty_distance_cm
        full = cfg.full_distance_cm

        if empty <= full:
            return 0.0

        dist = max(full, min(empty, distance_cm))
        percentage = ((empty - dist) / (empty - full)) * 100.0
        return round(max(0.0, min(100.0, percentage)), 1)

    def get_bin_fill_status(self, bin_id: BinId) -> Tuple[float, Optional[float], SensorStatus]:
        """Return (fill_percentage, distance_cm, sensor_status) for given bin.

        Uses last known-good distance so UI/API values do not go blank during
        transient sensor read gaps.
        """
        with self._state_lock:
            status = self._sensor_statuses.get(bin_id, SensorStatus.NOT_CONFIGURED)
            dist = self._last_good_distances.get(bin_id)
            if dist is None:
                dist = self._latest_distances.get(bin_id)
        fill_pct = self.calculate_fill_percentage(bin_id, dist)
        return fill_pct, dist, status

    def get_sensor_status(self, bin_id: BinId) -> SensorStatus:
        """Return SensorStatus for given bin."""
        with self._state_lock:
            return self._sensor_statuses.get(bin_id, SensorStatus.NOT_CONFIGURED)

    def get_last_read_at(self, bin_id: BinId) -> Optional[str]:
        """Return UTC ISO timestamp of the latest valid ultrasonic reading."""
        with self._state_lock:
            return self._last_read_at.get(bin_id)

    def attempt_deposit_confirmation(
        self,
        bin_id: BinId,
        baseline_distance: Optional[float],
        min_change_cm: float = 2.0,
    ) -> Tuple[bool, str]:
        """Evaluate if an item drop was detected based on fill level change."""
        cfg = self._get_bin_config(bin_id)
        if not cfg.is_configured:
            return False, "Sensors not configured for drop confirmation."

        current = self.read_distance(bin_id)
        if baseline_distance is None or current is None:
            return False, "Insufficient sensor readings to confirm deposit."

        threshold = cfg.min_change_threshold_cm or min_change_cm
        if (baseline_distance - current) >= threshold:
            return True, f"Distance decreased by {baseline_distance - current:.1f}cm (deposit confirmed)."

        return False, "No measurable level change detected."

    def _collect_calibration_readings(
        self, cfg: UltrasonicConfig, samples: int
    ) -> List[float]:
        """Gather `samples` in-range sensor readings for a calibration routine."""
        readings: List[float] = []
        for _ in range(samples):
            dist = self._ping_sensor_locked(cfg)
            if dist is not None and cfg.min_valid_distance_cm <= dist <= cfg.max_valid_distance_cm:
                readings.append(dist)
        return readings

    def _calibrate_reference_distance(
        self,
        bin_id: BinId,
        target: str,
        apply_to_config,
        samples: int,
    ) -> Optional[float]:
        """Shared implementation for empty/full reference-distance calibration.

        `apply_to_config` receives the config and the measured median distance
        and stores it on the appropriate field (empty_distance_cm or
        full_distance_cm). Returns the calibrated distance or None on failure.
        """
        cfg = self._get_bin_config(bin_id)
        if not cfg.is_configured or self.simulation_mode:
            logger.warning(
                "Cannot calibrate %s distance for '%s': sensor unconfigured or in simulation.",
                target,
                bin_id.value,
            )
            return None

        readings = self._collect_calibration_readings(cfg, samples)
        if not readings:
            logger.error(
                "Calibration failed for '%s' (%s): zero valid distance readings.",
                bin_id.value,
                target,
            )
            return None

        median_dist = round(statistics.median(readings), 2)
        apply_to_config(cfg, median_dist)
        logger.info(
            "Calibrated '%s' %s distance to %.2f cm (from %d samples).",
            bin_id.value,
            target,
            median_dist,
            len(readings),
        )
        return median_dist

    def calibrate_empty(self, bin_id: BinId, samples: int = 10) -> Optional[float]:
        """Collect multiple sensor readings of an empty bin and calculate median empty distance."""
        return self._calibrate_reference_distance(
            bin_id, "empty",
            lambda cfg, dist: setattr(cfg, "empty_distance_cm", dist),
            samples,
        )

    def calibrate_full(self, bin_id: BinId, samples: int = 10) -> Optional[float]:
        """Collect multiple sensor readings of a full bin and calculate median full distance."""
        return self._calibrate_reference_distance(
            bin_id, "full",
            lambda cfg, dist: setattr(cfg, "full_distance_cm", dist),
            samples,
        )

    async def _poll_loop(self) -> None:
        """Background asynchronous polling worker reading each bin without blocking."""
        logger.info("Ultrasonic background polling worker started (interval=%.1fs).", self.read_interval_s)
        while self._running:
            try:
                for b in BinId:
                    if not self._running:
                        break
                    await self.read_distance_async(b)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Error in ultrasonic background polling loop: %s", exc)

            try:
                await asyncio.sleep(self.read_interval_s)
            except asyncio.CancelledError:
                break

    def start_background_polling(self) -> None:
        """Start non-blocking periodic background sensor polling (skipped in UART mode)."""
        if self.uart_enabled:
            logger.info("Ultrasonic GPIO background polling skipped (ESP32 UART mode active).")
            return
        if not self._running:
            self._running = True
            self._bg_task = asyncio.create_task(self._poll_loop())

    def stop_background_polling(self) -> None:
        """Stop background polling worker cleanly."""
        self._running = False
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            self._bg_task = None
        logger.info("Ultrasonic background polling stopped.")

    @property
    def sensor_statuses(self) -> Dict[str, SensorStatus]:
        """Current status dictionary for all bins, including backward-compatible aliases."""
        with self._state_lock:
            statuses = {b.value: self._sensor_statuses.get(b, SensorStatus.NOT_CONFIGURED) for b in BinId}
        statuses["glass_metal"] = statuses.get("glass_metal", SensorStatus.NOT_CONFIGURED)
        statuses["recyclable"] = statuses.get("recyclable", SensorStatus.NOT_CONFIGURED)
        statuses["non_recyclable"] = statuses.get("non_recyclable", SensorStatus.NOT_CONFIGURED)
        return statuses
