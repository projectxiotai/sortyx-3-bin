"""
Sortyx 2.0 — Environment and Application Configuration.

Loads configuration from backend/.env using pydantic-settings.
Provides typed access to AI provider, Supabase, camera, device, and app settings.
Resolves backend/.env accurately regardless of current working directory.
"""

from __future__ import annotations

import os
from pathlib import Path
from enum import Enum
from functools import lru_cache
from typing import Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Locate backend/.env reliably relative to this file
_CORE_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _CORE_DIR.parent.parent
ENV_FILE = _BACKEND_DIR / ".env"


class CameraSource(str, Enum):
    WEBCAM = "WEBCAM"
    RASPBERRY_PI = "RASPBERRY_PI"


class AIProvider(str, Enum):
    CLOUD_RUN = "CLOUD_RUN"


class _SortyxBase(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


class CloudRunSettings(_SortyxBase):
    """Sortyx Cloud Run Classification API configuration.

    Connects to the existing Sortyx Cloud Run service:
    https://sortyx-classify-5bwsw4lr6q-el.a.run.app/api/three-mgrn-classify
    """

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_prefix="CLOUD_RUN_",
        extra="ignore",
    )

    endpoint: str = "https://sortyx-classify-5bwsw4lr6q-el.a.run.app/api/classify"
    timeout: float = 15.0


class SupabaseSettings(_SortyxBase):
    """Supabase project configuration."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_prefix="SUPABASE_",
        extra="ignore",
    )

    url: str = ""
    secret_key: str = ""


class DeviceSettings(_SortyxBase):
    """Device authentication configuration."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_prefix="DEVICE_",
        extra="ignore",
    )

    api_secret: str = ""
    code: str = "sortyx-bin-01"


class CameraSettings(_SortyxBase):
    """Camera hardware configuration."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_prefix="CAMERA_",
        extra="ignore",
    )

    type: str = "USB_WEBCAM"
    source: CameraSource = CameraSource.WEBCAM
    index: int = 0
    alt_indices: str = "1,2"
    backend: str = "v4l2"
    width: int = 1280
    height: int = 720
    fps: int = 30
    auto_reconnect: bool = True


class HardwareSettings(_SortyxBase):
    """Raspberry Pi hardware pins and driver configuration."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gpio_numbering: str = "BCM"

    # Ultrasonic Sensor Pins (BCM)
    ultrasonic_trig_1: int = 17
    ultrasonic_echo_1: int = 24

    ultrasonic_trig_2: int = 22
    ultrasonic_echo_2: int = 27

    ultrasonic_trig_3: int = 23
    ultrasonic_echo_3: int = 6

    ultrasonic_samples: int = 1
    ultrasonic_timeout_s: float = 0.1
    sensor_read_interval_s: float = 2.0

    # Ultrasonic Fill Calibration Distances (cm from sensor; optional overrides)
    ultrasonic_empty_cm: Optional[float] = None
    ultrasonic_empty_cm_1: Optional[float] = None
    ultrasonic_empty_cm_2: Optional[float] = None
    ultrasonic_empty_cm_3: Optional[float] = None

    ultrasonic_full_cm: Optional[float] = None
    ultrasonic_full_cm_1: Optional[float] = None
    ultrasonic_full_cm_2: Optional[float] = None
    ultrasonic_full_cm_3: Optional[float] = None

    # HX711 Load Cell Pins (BCM)
    hx711_dt_1: int = 5
    hx711_sck_1: int = 11

    hx711_dt_2: int = 13
    hx711_sck_2: int = 19

    hx711_dt_3: int = 26
    hx711_sck_3: int = 21

    # Calibration offsets (empty by default)
    hx711_tare_1: Optional[float] = None
    hx711_tare_2: Optional[float] = None
    hx711_tare_3: Optional[float] = None

    hx711_scale_1: Optional[float] = None
    hx711_scale_2: Optional[float] = None
    hx711_scale_3: Optional[float] = None

    # Per-bin maximum weight capacity in grams (optional — must be configured per physical bin)
    # Kept None until verified & configured so weight percentage is never fabricated.
    bin_max_weight_g: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("BIN_MAX_WEIGHT_G", "MAX_WEIGHT_CAPACITY_G", "bin_max_weight_g"),
    )
    bin_max_weight_g_1: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("BIN_MAX_WEIGHT_G_1", "MAX_WEIGHT_CAPACITY_G_1", "bin_max_weight_g_1"),
    )
    bin_max_weight_g_2: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("BIN_MAX_WEIGHT_G_2", "MAX_WEIGHT_CAPACITY_G_2", "bin_max_weight_g_2"),
    )
    bin_max_weight_g_3: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("BIN_MAX_WEIGHT_G_3", "MAX_WEIGHT_CAPACITY_G_3", "bin_max_weight_g_3"),
    )

    # Monitoring warning/critical thresholds (%)
    fill_warning_pct: float = 75.0
    fill_critical_pct: float = 90.0
    weight_warning_pct: float = 75.0
    weight_critical_pct: float = 90.0

    weight_rule: bool = False

    # ESP32 UART Load Cell Bridge
    # When enabled, HX711 load cells are read on the ESP32 and streamed over
    # UART serial to the Raspberry Pi, which parses the stream instead of
    # bit-banging the HX711 over GPIO. Line format (one reading per line):
    #   W,<bin_number>,<raw_counts>,<weight_g>[,<signal_ok>]
    # e.g. "W,1,42356,148.2,1" — raw ADC counts, grams, and signal health.
    esp32_uart_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ESP32_UART_ENABLED", "esp32_uart_enabled"),
    )
    esp32_uart_port: str = Field(
        default="/dev/ttyAMA0",
        validation_alias=AliasChoices("ESP32_UART_PORT", "esp32_uart_port"),
    )
    esp32_uart_baud: int = Field(
        default=115200,
        validation_alias=AliasChoices("ESP32_UART_BAUD", "esp32_uart_baud"),
    )
    esp32_uart_stale_s: float = Field(
        default=10.0,
        validation_alias=AliasChoices("ESP32_UART_STALE_S", "esp32_uart_stale_s"),
    )
    # Only push weight updates to Supabase / WS when the value changed by this
    # many grams (or every esp32_db_sync_every readings as a heartbeat).
    esp32_weight_delta_g: float = Field(
        default=1.0,
        validation_alias=AliasChoices("ESP32_WEIGHT_DELTA_G", "esp32_weight_delta_g"),
    )
    esp32_db_sync_every: int = Field(
        default=30,
        validation_alias=AliasChoices("ESP32_DB_SYNC_EVERY", "esp32_db_sync_every"),
    )

    # PCA9685 I2C Servo Controller
    pca9685_i2c_bus: int = 1
    pca9685_address: int = 0x40
    servo_pwm_hz: int = 50

    servo_open_deg: int = 50
    servo_close_deg: int = 0

    servo_hold_s: float = 3.0
    servo_settle_s: float = 0.5

    servo_range_deg: int = 180

    servo_channel_1: int = 0
    servo_channel_2: int = 2
    servo_channel_3: int = 4

    # Shared servo angles — ONE pair drives ALL three bins identically.
    # (Bins differ only by PCA9685 channel; the lid geometry is the same.)
    recycle_servo_open_angle: int = 100
    recycle_servo_close_angle: int = 20

    # Servo pulse width range (defaults to None to use driver defaults unless configured)
    servo_pulse_min_us: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices("SERVO_PULSE_MIN_US", "SERVO_MIN_PULSE", "servo_pulse_min_us"),
    )
    servo_pulse_max_us: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices("SERVO_PULSE_MAX_US", "SERVO_MAX_PULSE", "servo_pulse_max_us"),
    )

    @field_validator(
        "hx711_tare_1", "hx711_tare_2", "hx711_tare_3",
        "esp32_weight_delta_g",
        "hx711_scale_1", "hx711_scale_2", "hx711_scale_3",
        "bin_max_weight_g", "bin_max_weight_g_1", "bin_max_weight_g_2", "bin_max_weight_g_3",
        "ultrasonic_empty_cm", "ultrasonic_empty_cm_1", "ultrasonic_empty_cm_2", "ultrasonic_empty_cm_3",
        "ultrasonic_full_cm", "ultrasonic_full_cm_1", "ultrasonic_full_cm_2", "ultrasonic_full_cm_3",
        mode="before",
    )
    @classmethod
    def _parse_optional_float(cls, v: object) -> Optional[float]:
        if v is None or v == "" or (isinstance(v, str) and not v.strip()):
            return None
        return float(v)

    @staticmethod
    def _resolve_per_bin_positive(
        per_bin_map: dict[int, Optional[float]],
        fallback: Optional[float],
        bin_number: int,
        default: Optional[float] = None,
    ) -> Optional[float]:
        val = per_bin_map.get(bin_number)
        chosen = val if val is not None else fallback
        if chosen is None or chosen <= 0:
            return default
        return float(chosen)

    def get_bin_max_weight_g(self, bin_number: int) -> Optional[float]:
        """Return configured max weight capacity in grams for bin 1..3, or None if unknown."""
        return self._resolve_per_bin_positive(
            {1: self.bin_max_weight_g_1, 2: self.bin_max_weight_g_2, 3: self.bin_max_weight_g_3},
            self.bin_max_weight_g,
            bin_number,
        )

    def get_ultrasonic_empty_cm(self, bin_number: int, default: float = 40.0) -> float:
        """Return calibrated empty-bin distance in cm for bin 1..3."""
        resolved = self._resolve_per_bin_positive(
            {1: self.ultrasonic_empty_cm_1, 2: self.ultrasonic_empty_cm_2, 3: self.ultrasonic_empty_cm_3},
            self.ultrasonic_empty_cm,
            bin_number,
            default,
        )
        return default if resolved is None else resolved

    def get_ultrasonic_full_cm(self, bin_number: int, default: float = 20.0) -> float:
        """Return calibrated full-bin distance in cm for bin 1..3."""
        resolved = self._resolve_per_bin_positive(
            {1: self.ultrasonic_full_cm_1, 2: self.ultrasonic_full_cm_2, 3: self.ultrasonic_full_cm_3},
            self.ultrasonic_full_cm,
            bin_number,
            default,
        )
        return default if resolved is None else resolved

    @field_validator("pca9685_address", mode="before")
    @classmethod
    def _parse_address(cls, v: object) -> int:
        if isinstance(v, str):
            v_str = v.strip()
            if v_str.lower().startswith("0x"):
                return int(v_str, 16)
            return int(v_str)
        return int(v)


class MQTTSettings(_SortyxBase):
    """MQTT ingestion configuration.

    The device (Raspberry Pi / ESP32 gateway) publishes telemetry JSON to
    topics under ``mqtt_topic_prefix``; the backend subscribes, parses the
    payload and syncs it to Supabase + the live WebSocket dashboard.
    """

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_prefix="MQTT_",
        extra="ignore",
    )

    enabled: bool = False
    broker_host: str = "localhost"
    broker_port: int = 1883
    username: Optional[str] = None
    password: Optional[str] = None
    client_id: str = "sortyx-backend"
    topic_prefix: str = "sortyx"
    qos: int = 1
    keepalive_s: int = 60
    # Subscribe pattern is: {prefix}/+/data and {prefix}/+/status
    # where the middle wildcard is the device id.

    def get_device_topic(self, device_id: str) -> str:
        return f"{self.topic_prefix}/{device_id}/data"


class AppSettings(_SortyxBase):
    """Application behavior and safety parameters."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    log_level: str = "INFO"
    simulation_mode: bool = True
    confidence_threshold: float = 0.75
    ai_provider: AIProvider = AIProvider.CLOUD_RUN

    @field_validator("confidence_threshold", mode="after")
    @classmethod
    def _validate_threshold(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("confidence_threshold must be between 0.0 and 1.0")
        return v


class Settings(BaseSettings):
    """Root composed settings for Sortyx 2.0."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cloud_run: CloudRunSettings = Field(default_factory=CloudRunSettings)
    supabase: SupabaseSettings = Field(default_factory=SupabaseSettings)
    camera: CameraSettings = Field(default_factory=CameraSettings)
    hardware: HardwareSettings = Field(default_factory=HardwareSettings)
    device: DeviceSettings = Field(default_factory=DeviceSettings)
    mqtt: MQTTSettings = Field(default_factory=MQTTSettings)
    app: AppSettings = Field(default_factory=AppSettings)


@lru_cache()
def get_settings() -> Settings:
    """Return cached Settings singleton."""
    return Settings()
