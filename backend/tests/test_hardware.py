"""
Sortyx 2.0 — Hardware Abstraction Unit Tests.
"""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import BinId, SensorStatus
from app.schemas.hardware import HardwareConfig, BinHardwareConfig, ServoConfig, UltrasonicConfig
from app.services.servo_service import ServoService
from app.services.sorting_service import SortingService
from app.services.ultrasonic_service import UltrasonicService
from app.state_machine.machine import SortingStateMachine


@pytest.mark.asyncio
async def test_negative_channel_servo_fails_safely_in_hardware_mode() -> None:
    """Servo channels explicitly set to -1 must never actuate in hardware mode."""
    config = HardwareConfig()
    for key in ("glass_metal", "recyclable", "non_recyclable"):
        config.bins[key].servo.channel = -1
    servo_svc = ServoService(config=config, simulation_mode=False)

    assert not servo_svc.is_configured(BinId.GLASS_METAL)
    success = await servo_svc.open_bin(BinId.GLASS_METAL)
    assert success is False
    assert servo_svc.active_bin is None


@pytest.mark.asyncio
async def test_simulated_servo_open_and_close(servo_service: ServoService) -> None:
    # In simulation mode, operations succeed and maintain state
    opened = await servo_service.open_bin(BinId.GLASS_METAL)
    assert opened is True
    assert servo_service.active_bin == BinId.GLASS_METAL

    closed = await servo_service.close_bin(BinId.GLASS_METAL)
    assert closed is True
    assert servo_service.active_bin is None


@pytest.mark.asyncio
async def test_simulated_servo_never_opens_multiple(servo_service: ServoService) -> None:
    await servo_service.open_bin(BinId.GLASS_METAL)
    assert servo_service.active_bin == BinId.GLASS_METAL

    # Opening Metal should automatically close Organic
    await servo_service.open_bin(BinId.RECYCLABLE)
    assert servo_service.active_bin == BinId.RECYCLABLE


def test_fill_percentage_calculation(ultrasonic_service: UltrasonicService) -> None:
    # Default config: empty = 40cm, full = 20cm
    # At 40cm -> 0%
    assert ultrasonic_service.calculate_fill_percentage(BinId.GLASS_METAL, 40.0) == 0.0

    # At 20cm -> 100%
    assert ultrasonic_service.calculate_fill_percentage(BinId.GLASS_METAL, 20.0) == 100.0

    # At 30cm -> 50%
    assert ultrasonic_service.calculate_fill_percentage(BinId.GLASS_METAL, 30.0) == 50.0

    # Out of range clamped
    assert ultrasonic_service.calculate_fill_percentage(BinId.GLASS_METAL, 50.0) == 0.0
    assert ultrasonic_service.calculate_fill_percentage(BinId.GLASS_METAL, 10.0) == 100.0


def test_default_env_config_reports_online_or_simulation() -> None:
    """With .env-derived pins (GPIO 17/22/23) sensors are wired, not NOT_CONFIGURED."""
    config = HardwareConfig()
    svc = UltrasonicService(config=config, simulation_mode=False)
    statuses = svc.sensor_statuses
    # Real pins configured; without a Pi's GPIO stack they fall back to ERROR,
    # never to NOT_CONFIGURED (which is reserved for channels/pins set to -1).
    assert statuses["recyclable"] != SensorStatus.NOT_CONFIGURED
    assert statuses["glass_metal"] != SensorStatus.NOT_CONFIGURED
    assert statuses["non_recyclable"] != SensorStatus.NOT_CONFIGURED


def test_negative_pin_config_reports_not_configured() -> None:
    """Pins explicitly set to -1 must report NOT_CONFIGURED (never fake readings)."""
    config = HardwareConfig()
    for key in ("glass_metal", "recyclable", "non_recyclable"):
        config.bins[key].ultrasonic.trigger_pin = -1
        config.bins[key].ultrasonic.echo_pin = -1
    svc = UltrasonicService(config=config, simulation_mode=True)
    statuses = svc.sensor_statuses
    assert statuses["recyclable"] == SensorStatus.NOT_CONFIGURED
    assert statuses["glass_metal"] == SensorStatus.NOT_CONFIGURED
    assert statuses["non_recyclable"] == SensorStatus.NOT_CONFIGURED


def _configured_hardware_config() -> HardwareConfig:
    cfg = HardwareConfig()
    pins = {
        "glass_metal": (17, 24),
        "recyclable": (22, 27),
        "non_recyclable": (23, 6),
    }
    for key, (trig, echo) in pins.items():
        cfg.bins[key].ultrasonic.trigger_pin = trig
        cfg.bins[key].ultrasonic.echo_pin = echo
        cfg.bins[key].ultrasonic.empty_distance_cm = 64.0
        cfg.bins[key].ultrasonic.full_distance_cm = 29.5
    return cfg


def test_ultrasonic_gpio_lock_and_inter_ping_settle() -> None:
    """Concurrent callers must serialize ultrasonic GPIO pings with settle spacing."""
    mock_gpio = MagicMock()
    mock_gpio.setup_pins.return_value = True

    in_flight = 0
    max_in_flight = 0
    call_times: list[float] = []
    probe_guard = threading.Lock()

    def slow_ping(trig: int, echo: int, timeout_s: float = 0.1) -> float:
        nonlocal in_flight, max_in_flight
        with probe_guard:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            call_times.append(time.monotonic())
        time.sleep(0.01)
        with probe_guard:
            in_flight -= 1
        return 29.8

    mock_gpio.read_distance_cm.side_effect = slow_ping
    svc = UltrasonicService(
        config=_configured_hardware_config(),
        gpio_controller=mock_gpio,
        simulation_mode=False,
        min_ping_interval_s=0.03,
    )

    errors: list[Exception] = []

    def worker(bin_id: BinId) -> None:
        try:
            for _ in range(3):
                assert svc.read_distance(bin_id) == 29.8
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(BinId.GLASS_METAL,)),
        threading.Thread(target=worker, args=(BinId.RECYCLABLE,)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert max_in_flight == 1
    assert len(call_times) == 6
    gaps = [call_times[i] - call_times[i - 1] for i in range(1, len(call_times))]
    # Elapsed includes 0.01s simulated read + >=0.03s cooldown after completion
    assert all(g >= 0.035 for g in gaps)


def test_ultrasonic_offline_hysteresis_ignores_transient_timeouts() -> None:
    """Brief 1-2 ping timeouts must not mark an active sensor OFFLINE, while 3 do."""
    mock_gpio = MagicMock()
    mock_gpio.setup_pins.return_value = True
    mock_gpio.read_distance_cm.side_effect = [64.0, None, None, None, 29.5, 29.5]

    svc = UltrasonicService(
        config=_configured_hardware_config(),
        gpio_controller=mock_gpio,
        simulation_mode=False,
        min_ping_interval_s=0.0,
        offline_threshold=3,
    )

    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    assert svc.get_sensor_status(BinId.GLASS_METAL) == SensorStatus.ONLINE

    # Two transient misses retain ONLINE and cached distance
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    assert svc.get_sensor_status(BinId.GLASS_METAL) == SensorStatus.ONLINE
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    assert svc.get_sensor_status(BinId.GLASS_METAL) == SensorStatus.ONLINE

    # Third consecutive miss transitions cleanly to OFFLINE
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    assert svc.get_sensor_status(BinId.GLASS_METAL) == SensorStatus.OFFLINE

    # Next valid ping restores ONLINE (2-sample median of [64.0, 29.5] -> 46.75), then converges to 29.5
    assert svc.read_distance(BinId.GLASS_METAL) == 46.75
    assert svc.get_sensor_status(BinId.GLASS_METAL) == SensorStatus.ONLINE
    assert svc.read_distance(BinId.GLASS_METAL) == 29.5


def test_ultrasonic_default_median_rejects_spike_and_updates_fast() -> None:
    """Default 3-sample median ignores a single outlier and flips after 2 board readings."""
    mock_gpio = MagicMock()
    mock_gpio.setup_pins.return_value = True
    mock_gpio.read_distance_cm.side_effect = [64.0, 64.0, 85.0, 64.0, 29.5, 29.5]

    svc = UltrasonicService(
        config=_configured_hardware_config(),
        gpio_controller=mock_gpio,
        simulation_mode=False,
        min_ping_interval_s=0.0,
    )
    assert svc.filter_size == 3

    svc.read_distance(BinId.GLASS_METAL)
    svc.read_distance(BinId.GLASS_METAL)
    # Single spike (85.0) is rejected by [64.0, 64.0, 85.0]
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    # Bring back steady empty baseline before placing board
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    # Two board readings flip the 3-sample median from 64.0 -> 29.5 (100%)
    assert svc.read_distance(BinId.GLASS_METAL) == 64.0
    assert svc.read_distance(BinId.GLASS_METAL) == 29.5
    assert svc.calculate_fill_percentage(BinId.GLASS_METAL, 29.5) == 100.0


@pytest.mark.asyncio
async def test_sorting_service_live_bin_broadcast_pushes_changed_cached_readings() -> None:
    """Cached ultrasonic updates broadcast promptly over WebSocket and deduplicate repeats."""
    mock_gpio = MagicMock()
    mock_gpio.setup_pins.return_value = True
    mock_gpio.read_distance_cm.return_value = 29.5

    ultrasonic = UltrasonicService(
        config=_configured_hardware_config(),
        gpio_controller=mock_gpio,
        simulation_mode=False,
        min_ping_interval_s=0.0,
    )
    ultrasonic.read_distance(BinId.GLASS_METAL)

    mock_supabase = MagicMock()
    mock_supabase.flush_offline_queue = AsyncMock(return_value=0)
    mock_supabase.heartbeat = AsyncMock()
    mock_supabase.record_sensor_reading = AsyncMock()
    mock_supabase.get_today_stats = AsyncMock()

    svc = SortingService(
        camera=MagicMock(),
        hand_tracker=MagicMock(),
        supabase=mock_supabase,
        ultrasonic=ultrasonic,
        state_machine=SortingStateMachine(),
    )

    with patch("app.services.sorting_service.ws_manager.broadcast", new_callable=AsyncMock) as mock_bc:
        await svc._maybe_broadcast_bin_updates()
        assert mock_bc.call_count == 1
        msg = mock_bc.call_args.args[0]
        assert msg.bin_id == "glass_metal"
        assert msg.fill_percentage == 100.0
        assert msg.fill_available is True

        # Reset throttle timer; unchanged readings must not re-broadcast
        svc._last_live_bin_broadcast = 0.0
        await svc._maybe_broadcast_bin_updates()
        assert mock_bc.call_count == 1


