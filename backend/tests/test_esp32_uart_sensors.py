"""Tests for the unified ESP32 UART sensor bridge (load cells + ultrasonic)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import BinId, SensorStatus
from app.services.esp32_uart_weight_reader import (
    ESP32UartWeightReader,
    resolve_esp32_serial_port,
)
from app.services.ultrasonic_service import UltrasonicService
from app.services.weight_service import WeightService


def test_resolve_serial_port_explicit_passthrough() -> None:
    assert resolve_esp32_serial_port("COM5") == "COM5"
    assert resolve_esp32_serial_port("/dev/ttyUSB0") == "/dev/ttyUSB0"


def test_resolve_serial_port_auto_detects_esp32_bridge() -> None:
    fake_ports = [
        SimpleNamespace(device="COM1", vid=None, description="Communications Port (COM1)", manufacturer="", product="", hwid="ACPI"),
        SimpleNamespace(device="COM4", vid=None, description="Standard Serial over Bluetooth link", manufacturer="Microsoft", product="", hwid="BTHENUM"),
        SimpleNamespace(device="COM7", vid=0x10C4, description="Silicon Labs CP210x USB to UART Bridge (COM7)", manufacturer="Silicon Labs", product="", hwid="USB VID:PID=10C4:EA60"),
    ]
    with patch("serial.tools.list_ports.comports", return_value=fake_ports):
        assert resolve_esp32_serial_port("auto") == "COM7"
        assert resolve_esp32_serial_port("") == "COM7"


def test_resolve_serial_port_auto_returns_none_when_no_esp_port() -> None:
    fake_ports = [
        SimpleNamespace(device="COM1", vid=None, description="Communications Port", manufacturer="", product="", hwid="ACPI"),
    ]
    with patch("serial.tools.list_ports.comports", return_value=fake_ports):
        assert resolve_esp32_serial_port("auto") is None


@pytest.mark.asyncio
async def test_uart_reader_ingests_combined_json_and_ignores_monitor_text() -> None:
    reader = ESP32UartWeightReader(port="auto", baud=115200)
    weight_events: List[Tuple[int, float, Optional[float], bool]] = []
    dist_events: List[Tuple[int, Optional[float], bool]] = []

    async def on_weight(bin_num: int, raw: float, w: Optional[float], ok: bool) -> None:
        weight_events.append((bin_num, raw, w, ok))

    async def on_dist(bin_num: int, d: Optional[float], ok: bool) -> None:
        dist_events.append((bin_num, d, ok))

    reader.add_update_callback(on_weight)
    reader.add_ultrasonic_callback(on_dist)

    # Human-readable Serial Monitor lines should be ignored safely
    assert await reader.ingest("==========================================") is False
    assert await reader.ingest("LOAD CELL 1:  120.50 g") is False
    assert await reader.ingest("ULTRASONIC 2: OUT OF RANGE / TIMEOUT") is False

    # Combined JSON packet from the ESP32 sketch
    packet = (
        '{"weight1":120.50,"weight2":0.00,"weight3":45.25,"total_weight":165.75,'
        '"dist1":30.00,"dist2":-1.00,"dist3":20.00,"avg_dist":25.00,"counter":12}'
    )
    assert await reader.ingest(packet) is True

    assert [e[0] for e in weight_events] == [1, 2, 3]
    assert [e[2] for e in weight_events] == [120.5, 0.0, 45.25]

    assert dist_events == [
        (1, 30.0, True),
        (2, None, False),
        (3, 20.0, True),
    ]
    assert reader.get_distance_cm(1) == 30.0
    assert reader.get_distance_cm(2) is None
    assert reader.get_distance_cm(3) == 20.0


@pytest.mark.asyncio
async def test_ultrasonic_service_uart_ingestion_updates_fill_ws_and_supabase() -> None:
    svc = UltrasonicService(simulation_mode=True, filter_size=1)
    svc.set_uart_mode(True)

    mock_supabase = MagicMock()
    mock_supabase.record_sensor_reading = AsyncMock(return_value=True)
    svc.set_supabase_ref(mock_supabase)

    with patch("app.api.websocket.ws_manager.broadcast", new=AsyncMock()) as mock_ws:
        # 30.0 cm with default 40 cm empty / 20 cm full => 50.0%
        await svc.ingest_uart_distance(1, 30.0, True)
        fill, dist, status = svc.get_bin_fill_status(BinId.GLASS_METAL)
        assert dist == 30.0
        assert fill == 50.0
        assert status == SensorStatus.ONLINE
        assert mock_ws.await_count == 1
        mock_supabase.record_sensor_reading.assert_awaited_once()

        # Timeout (-1.0 -> None, False) must NOT report 100% full; goes OFFLINE
        await svc.ingest_uart_distance(2, None, False)
        fill2, dist2, status2 = svc.get_bin_fill_status(BinId.RECYCLABLE)
        assert dist2 is None
        assert fill2 == 0.0
        assert status2 == SensorStatus.OFFLINE


@pytest.mark.asyncio
async def test_weight_service_holds_last_uart_weight_across_stale_gaps() -> None:
    svc = WeightService(simulation_mode=True)
    reader = ESP32UartWeightReader(port="auto", baud=115200, stale_s=1.0)
    reader._running = True
    svc._uart_reader = reader

    with patch("app.api.websocket.ws_manager.broadcast_json", new=AsyncMock()):
        await svc._on_uart_update(1, 145.5, 145.5, True)

    # Simulate stale window elapsed without a new packet
    reader._last_update_ts[1] = 0.0
    summary = svc.get_bin_weight_summary(BinId.GLASS_METAL)
    assert summary["is_calibrated"] is True
    assert summary["load_cell_connected"] is True
    assert summary["weight_g"] == 145.5
    assert svc.is_calibrated(BinId.GLASS_METAL) is True

