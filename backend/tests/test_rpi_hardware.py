"""
Sortyx 2.0 — Raspberry Pi 4 Hardware Integration Tests.

Validates:
1. Pin map validation, BCM enforcement, reserved I2C pin protection, and duplicate collision checks.
2. HX711 24-bit ADC load cell bit-banging, two's complement conversion, and uncalibrated state safety.
3. Weight service managing all 3 bins, WEIGHT_RULE=false enforcement, and tare/calibration helpers.
4. PCA9685 servo controller: mutex serialization, actuation cycle, emergency stop, and simulation safety.
5. GPIO controller: simulation mode returning None (never fabricated 25.0 cm).
6. 10-step hardware startup validator refusing startup on pin conflict.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch
import pytest

from app.core.config import HardwareSettings, Settings
from app.core.exceptions import PinConflictError
from app.hardware.gpio_controller import GPIOController
from app.hardware.hx711 import HX711Controller
from app.hardware.pca9685 import PCA9685Controller
from app.hardware.pin_validator import PinValidator
from app.hardware.startup_validator import HardwareStartupValidator
from app.models.enums import BinId, SensorStatus
from app.services.weight_service import WeightService


# ---------------------------------------------------------------------------
# 1. Pin Validator Tests
# ---------------------------------------------------------------------------

def test_pin_validator_valid_map() -> None:
    """Confirmed hardware map must pass validation without errors."""
    hw = HardwareSettings()
    validator = PinValidator(hw)
    is_valid, errors, warnings = validator.validate_all()

    assert is_valid is True
    assert len(errors) == 0


def test_pin_validator_detects_duplicate_pins() -> None:
    """Duplicate pin assignment across components must fail validation."""
    hw = HardwareSettings(
        ultrasonic_trig_1=17,
        ultrasonic_echo_1=24,
        hx711_dt_1=24,  # Duplicate! Pin 24 already claimed by ultrasonic_echo_1
    )
    validator = PinValidator(hw)
    is_valid, errors, warnings = validator.validate_all()

    assert is_valid is False
    assert any("claimed multiple times" in e or "GPIO 24" in e for e in errors)


def test_pin_validator_detects_reserved_i2c_breach() -> None:
    """Assigning GPIO 2 or 3 (I2C) must fail validation."""
    hw = HardwareSettings(
        ultrasonic_trig_1=2,  # GPIO 2 is reserved for I2C SDA
    )
    validator = PinValidator(hw)
    is_valid, errors, warnings = validator.validate_all()

    assert is_valid is False
    assert any("reserved for PCA9685 I2C" in e for e in errors)


def test_pin_validator_detects_invalid_gpio_number() -> None:
    """GPIO pin numbers out of range (0-27) or non-BCM must fail."""
    hw = HardwareSettings(
        ultrasonic_trig_1=45,  # Out of range
    )
    validator = PinValidator(hw)
    is_valid, errors, warnings = validator.validate_all()

    assert is_valid is False
    assert any("out of valid range" in e for e in errors)


def test_pin_validator_enforces_bcm_numbering() -> None:
    """Non-BCM numbering mode must fail validation."""
    hw = HardwareSettings(
        gpio_numbering="BOARD",
    )
    validator = PinValidator(hw)
    is_valid, errors, warnings = validator.validate_all()

    assert is_valid is False
    assert any("Only BCM numbering is supported" in e for e in errors)


# ---------------------------------------------------------------------------
# 2. GPIO Controller & Distance Simulation Tests
# ---------------------------------------------------------------------------

def test_gpio_controller_never_fabricates_distance() -> None:
    """In simulation mode or on timeout, GPIOController must return None (never 25.0)."""
    controller = GPIOController(simulation_mode=True)
    dist = controller.read_distance_cm(trigger_pin=17, echo_pin=24)
    assert dist is None


# ---------------------------------------------------------------------------
# 3. HX711 Load Cell Driver Tests
# ---------------------------------------------------------------------------

def test_hx711_uncalibrated_returns_none() -> None:
    """When tare offset or scale factor is empty, weight is unavailable (None)."""
    driver = HX711Controller(
        dt_pin=5,
        sck_pin=11,
        tare_offset=None,
        scale_factor=None,
        simulation_mode=True,
        bin_name="glass_metal",
    )
    assert driver.is_calibrated is False
    assert driver.read_weight_g() is None


def test_hx711_simulation_safety() -> None:
    """In simulation mode, raw reads return None and do not touch hardware."""
    driver = HX711Controller(
        dt_pin=5,
        sck_pin=11,
        tare_offset=1000.0,
        scale_factor=20.0,
        simulation_mode=True,
        bin_name="glass_metal",
    )
    assert driver.is_calibrated is True
    # In simulation mode, read_weight_g() returns None (never fake numbers)
    assert driver.read_weight_g() is None
    assert driver.read_raw() is None


def test_hx711_bit_bang_twos_complement() -> None:
    """Verify 24-bit bit-banging and two's complement decoding logic."""
    driver = HX711Controller(
        dt_pin=5,
        sck_pin=11,
        tare_offset=100.0,
        scale_factor=10.0,
        simulation_mode=False,
        bin_name="test",
    )

    # Mock RPi.GPIO
    mock_gpio = MagicMock()
    # DT goes low (ready) immediately
    mock_gpio.input.return_value = 0
    driver._gpio = mock_gpio
    driver.simulation_mode = False

    # Provide 24 bits: let's test positive value 1000
    # Binary representation of 1000: 0b000000000000001111101000
    bits = [(1000 >> (23 - i)) & 1 for i in range(24)]
    mock_gpio.input.side_effect = [0] + bits  # First 0 for DT ready, then 24 bits

    raw = driver.read_raw(timeout_s=0.1)
    assert raw == 1000
    # Verify 25 pulses were generated (24 data + 1 gain 128)
    assert mock_gpio.output.call_count >= 50  # 25 high and 25 low transitions


def test_hx711_twos_complement_negative_value() -> None:
    """Verify negative two's complement conversion (sign bit = 1)."""
    driver = HX711Controller(
        dt_pin=5,
        sck_pin=11,
        simulation_mode=False,
        bin_name="test",
    )

    mock_gpio = MagicMock()
    # -50 in 24-bit two's complement is 0xFF_FFCE (16777166)
    val_neg_50 = 0xFFFFCE
    bits = [(val_neg_50 >> (23 - i)) & 1 for i in range(24)]
    mock_gpio.input.side_effect = [0] + bits

    driver._gpio = mock_gpio
    driver.simulation_mode = False
    raw = driver.read_raw(timeout_s=0.1)
    assert raw == -50


# ---------------------------------------------------------------------------
# 4. Weight Service & Safety Guardrails Tests
# ---------------------------------------------------------------------------

def test_weight_service_uncalibrated_by_default() -> None:
    """WeightService defaults to uncalibrated with all weights returning None."""
    svc = WeightService(simulation_mode=True, weight_rule_enabled=False)
    summary = svc.get_all_weights_summary()

    for bin_name in ("glass_metal", "recyclable", "non_recyclable"):
        assert bin_name in summary
        bin_data = summary[bin_name]
        assert bin_data["weight_g"] is None
        assert bin_data["is_calibrated"] is False
        assert bin_data["status"] == "simulation"


def test_weight_service_enforces_weight_rule_false() -> None:
    """Weight sensor must never override classification decisions."""
    svc = WeightService(simulation_mode=True, weight_rule_enabled=False)
    assert svc.weight_rule_enabled is False


@pytest.mark.asyncio
async def test_weight_service_tare_and_calibrate_isolated() -> None:
    """Calibration attempts in simulation mode handle safely without crashes."""
    svc = WeightService(simulation_mode=True, weight_rule_enabled=False)

    tare_res = await svc.tare_bin(BinId.GLASS_METAL)
    assert tare_res is None  # Simulation mode returns None

    cal_res = await svc.calibrate_bin(BinId.GLASS_METAL, known_weight_g=500.0)
    assert cal_res is None


# ---------------------------------------------------------------------------
# 5. PCA9685 Mutex Lock & Cycle Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_pca9685_actuate_cycle() -> None:
    """PCA9685 actuate_cycle runs Open -> Hold -> Close -> Settle with mutex."""
    ctrl = PCA9685Controller(simulation_mode=True)
    success = await ctrl.actuate_cycle(
        channel=0,
        open_deg=50,
        close_deg=0,
        hold_s=0.01,
        settle_s=0.01,
    )
    assert success is True
    assert ctrl._current_angles.get(0) == 0


def test_pca9685_emergency_stop() -> None:
    """Emergency stop commands all 16 channels to 0°."""
    ctrl = PCA9685Controller(simulation_mode=True)
    ctrl._current_angles[0] = 50
    ctrl._current_angles[1] = 50
    ctrl.emergency_stop()
    assert ctrl._current_angles.get(0) == 0
    assert ctrl._current_angles.get(1) == 0


# ---------------------------------------------------------------------------
# 6. Startup Validator (10-Step Pre-flight) Tests
# ---------------------------------------------------------------------------

def test_startup_validator_passes_on_confirmed_hardware() -> None:
    """Confirmed hardware configuration passes 10-step preflight checks."""
    settings = Settings()
    report = HardwareStartupValidator.run_preflight_checks(
        settings=settings,
        strict_refuse_on_conflict=True,
    )

    assert report.is_valid is True
    assert len(report.steps) == 10
    assert all(s.status in ("PASSED", "WARNING", "SIMULATION") for s in report.steps)


def test_startup_validator_refuses_startup_on_conflict() -> None:
    """PinConflictError is raised and startup refused when pin collision is present."""
    settings = Settings()
    # Inject deliberate pin collision: assign ultrasonic echo 1 (24) to trig 2
    settings.hardware.ultrasonic_trig_2 = 24

    with pytest.raises(PinConflictError) as exc_info:
        HardwareStartupValidator.run_preflight_checks(
            settings=settings,
            strict_refuse_on_conflict=True,
        )

    assert "GPIO pin conflicts" in str(exc_info.value) or "claimed multiple times" in str(exc_info.value)


def test_pca9685_disable_all_channels_preserves_angles() -> None:
    """disable_all_channels releases PWM without forcing closed servos back to 0°."""
    ctrl = PCA9685Controller(simulation_mode=True)
    ctrl._current_angles[0] = 110
    ctrl._current_angles[2] = 110
    ctrl.disable_all_channels()
    assert ctrl._current_angles.get(0) == 110
    assert ctrl._current_angles.get(2) == 110


def test_servo_pulse_env_alias_wiring(monkeypatch) -> None:
    """SERVO_MIN_PULSE and SERVO_MAX_PULSE populate HardwareConfig servo pulse bounds."""
    from app.core.config import Settings
    from app.schemas.hardware import HardwareConfig

    monkeypatch.setenv("SERVO_MIN_PULSE", "550")
    monkeypatch.setenv("SERVO_MAX_PULSE", "2450")
    settings = Settings()
    assert settings.hardware.servo_pulse_min_us == 550
    assert settings.hardware.servo_pulse_max_us == 2450

    hw_cfg = HardwareConfig.from_settings(settings)
    for key in ("glass_metal", "recyclable", "non_recyclable"):
        assert hw_cfg.bins[key].servo.pulse_width_min == 550
        assert hw_cfg.bins[key].servo.pulse_width_max == 2450


@pytest.mark.asyncio
async def test_servo_service_serializes_concurrent_open_bins() -> None:
    """Concurrent open_bin calls serialize safely and keep only the final bin active."""
    from app.schemas.hardware import HardwareConfig
    from app.services.servo_service import ServoService

    cfg = HardwareConfig()
    svc = ServoService(config=cfg, simulation_mode=True)

    res1, res2 = await asyncio.gather(
        svc.open_bin(BinId.GLASS_METAL),
        svc.open_bin(BinId.RECYCLABLE),
    )
    assert res1 is True and res2 is True
    assert svc.active_bin == BinId.RECYCLABLE

    await svc.close_all_bins()
    assert svc.active_bin is None
    close_deg = cfg.bins["recyclable"].servo.close_angle
    assert svc.controller._current_angles.get(cfg.bins["recyclable"].servo.channel) == close_deg


def test_weight_percentage_unknown_when_capacity_unconfigured(monkeypatch) -> None:
    """When max weight capacity is unset, weight_percentage remains None (never guessed)."""
    from app.core.config import get_settings

    monkeypatch.delenv("BIN_MAX_WEIGHT_G", raising=False)
    monkeypatch.delenv("BIN_MAX_WEIGHT_G_1", raising=False)
    get_settings.cache_clear()
    try:
        svc = WeightService(simulation_mode=False, weight_rule_enabled=False)
        ctrl = svc.get_controller(BinId.GLASS_METAL)
        assert ctrl is not None
        ctrl.tare_offset = 100.0
        ctrl.scale_factor = 10.0
        svc._latest_weights[BinId.GLASS_METAL] = 1500.0

        summary = svc.get_bin_weight_summary(BinId.GLASS_METAL)
        assert summary["weight_g"] == 1500.0
        assert summary["weight_capacity_configured"] is False
        assert summary["max_weight_g"] is None
        assert summary["weight_percentage"] is None
    finally:
        get_settings.cache_clear()


def test_weight_percentage_uses_per_bin_configured_capacity(monkeypatch) -> None:
    """When calibrated and capacity is configured per bin, weight_percentage is computed accurately."""
    from app.core.config import get_settings

    monkeypatch.setenv("BIN_MAX_WEIGHT_G_1", "5000")
    monkeypatch.setenv("BIN_MAX_WEIGHT_G_2", "10000")
    get_settings.cache_clear()
    try:
        svc = WeightService(simulation_mode=False, weight_rule_enabled=False)
        for b, val in ((BinId.GLASS_METAL, 2500.0), (BinId.RECYCLABLE, 2500.0)):
            ctrl = svc.get_controller(b)
            assert ctrl is not None
            ctrl.tare_offset = 100.0
            ctrl.scale_factor = 10.0
            svc._latest_weights[b] = val

        gm = svc.get_bin_weight_summary(BinId.GLASS_METAL)
        rec = svc.get_bin_weight_summary(BinId.RECYCLABLE)
        nr = svc.get_bin_weight_summary(BinId.NON_RECYCLABLE)

        assert gm["weight_capacity_configured"] is True
        assert gm["max_weight_g"] == 5000.0
        assert gm["weight_percentage"] == 50.0

        assert rec["weight_capacity_configured"] is True
        assert rec["max_weight_g"] == 10000.0
        assert rec["weight_percentage"] == 25.0

        # Bin 3 remains unavailable when unconfigured & uncalibrated
        assert nr["weight_capacity_configured"] is False
        assert nr["weight_percentage"] is None
    finally:
        get_settings.cache_clear()


def test_ultrasonic_fill_calibration_env_wiring(monkeypatch) -> None:
    """ULTRASONIC_EMPTY_CM* and ULTRASONIC_FULL_CM* populate HardwareConfig.from_settings()."""
    from app.core.config import Settings
    from app.schemas.hardware import HardwareConfig
    from app.services.ultrasonic_service import UltrasonicService

    monkeypatch.setenv("ULTRASONIC_EMPTY_CM", "64.0")
    monkeypatch.setenv("ULTRASONIC_FULL_CM", "29.5")
    monkeypatch.setenv("ULTRASONIC_EMPTY_CM_3", "65.0")
    monkeypatch.setenv("ULTRASONIC_FULL_CM_3", "30.0")
    settings = Settings()

    hw_cfg = HardwareConfig.from_settings(settings)
    assert hw_cfg.bins["glass_metal"].ultrasonic.empty_distance_cm == 64.0
    assert hw_cfg.bins["glass_metal"].ultrasonic.full_distance_cm == 29.5
    assert hw_cfg.bins["recyclable"].ultrasonic.empty_distance_cm == 64.0
    assert hw_cfg.bins["recyclable"].ultrasonic.full_distance_cm == 29.5
    assert hw_cfg.bins["non_recyclable"].ultrasonic.empty_distance_cm == 65.0
    assert hw_cfg.bins["non_recyclable"].ultrasonic.full_distance_cm == 30.0

    svc = UltrasonicService(config=hw_cfg, simulation_mode=True)
    assert svc.calculate_fill_percentage(BinId.GLASS_METAL, 64.15) == 0.0
    assert svc.calculate_fill_percentage(BinId.NON_RECYCLABLE, 29.18) == 100.0
    assert svc.calculate_fill_percentage(BinId.RECYCLABLE, 46.75) == 50.0



