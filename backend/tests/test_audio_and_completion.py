"""Tests for host female audio fallback service, REST endpoints, and prompt completion."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import router as api_router
from app.models.enums import BinId, SortingStatus, SystemState
from app.services import audio_service
from app.services.sorting_service import SortingService
from app.state_machine.states import LidClosingState


def test_find_static_clip_resolves_bundled_and_rejects_traversal() -> None:
    clip = audio_service._find_static_clip("completion_0")
    assert clip is not None
    assert clip.name == "completion_0.mp3"
    assert clip.stat().st_size > 1000

    with pytest.raises(ValueError):
        audio_service._find_static_clip("../etc/passwd")

    with pytest.raises(ValueError):
        audio_service._find_static_clip("bad-clip-name")


@pytest.mark.asyncio
async def test_play_audio_clip_sets_pipewire_env_and_preempts() -> None:
    started_cmds = []

    class FakeProc:
        def __init__(self, delay: float = 0.0) -> None:
            self.returncode = None
            self._delay = delay
            self._terminated = asyncio.Event()
            self.terminated_called = False

        def terminate(self) -> None:
            self.terminated_called = True
            self.returncode = -15
            self._terminated.set()

        def kill(self) -> None:
            self.terminated_called = True
            self.returncode = -9
            self._terminated.set()

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

        async def communicate(self):
            if self._delay > 0:
                try:
                    await asyncio.wait_for(self._terminated.wait(), timeout=self._delay)
                except asyncio.TimeoutError:
                    pass
            if self.returncode is None:
                self.returncode = 0
            return b"", b""

    procs: list[FakeProc] = []

    async def fake_exec(*cmd, **kwargs):
        started_cmds.append((cmd, kwargs.get("env", {})))
        proc = FakeProc(delay=2.0 if len(procs) == 0 else 0.0)
        procs.append(proc)
        return proc

    with patch("app.services.audio_service._find_player_cmd", side_effect=lambda p: ["/usr/bin/mpv", str(p)]), \
         patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
        first_task = asyncio.create_task(audio_service.play_audio_clip(clip="deposit_recyclable"))
        await asyncio.sleep(0.02)
        second_res = await audio_service.play_audio_clip(clip="completion_0")
        first_res = await first_task

    assert procs[0].terminated_called is True
    assert first_res["status"] == "canceled"
    assert first_res["completed"] is False
    assert second_res["status"] == "completed"
    assert second_res["completed"] is True
    assert "XDG_RUNTIME_DIR" in started_cmds[0][1]
    assert "PULSE_SERVER" in started_cmds[0][1]


@pytest.mark.asyncio
async def test_play_audio_clip_retries_with_fallback_player_on_sink_error() -> None:
    attempted_bins: list[str] = []

    class FakeFallbackProc:
        def __init__(self, rc: int) -> None:
            self.returncode = None
            self._rc = rc

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return self._rc

        async def communicate(self):
            self.returncode = self._rc
            stderr = b"Audio device error" if self._rc != 0 else b""
            return b"", stderr

    async def fake_exec(*cmd, **kwargs):
        attempted_bins.append(cmd[0])
        # First attempt (mpv) fails on sink; fallback (ffplay) succeeds
        return FakeFallbackProc(1 if len(attempted_bins) == 1 else 0)

    with patch("app.services.audio_service._find_player_cmd", side_effect=lambda p: ["/usr/bin/mpv", str(p)]), \
         patch("app.services.audio_service._find_fallback_cmds", side_effect=lambda p, failed: [["/usr/bin/ffplay", str(p)]]), \
         patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
        res = await audio_service.play_audio_clip(clip="completion_0")

    assert attempted_bins == ["/usr/bin/mpv", "/usr/bin/ffplay"]
    assert res["status"] == "completed"
    assert res["completed"] is True
    diagnostics = audio_service.get_audio_diagnostics()
    assert len(diagnostics) >= 2
    assert diagnostics[-1]["player"] == "ffplay"
    assert diagnostics[-1]["status"] == "completed"


@pytest.mark.asyncio
async def test_play_audio_clip_times_out_wedged_player(monkeypatch) -> None:
    monkeypatch.setattr(audio_service, "_PLAYBACK_TIMEOUT_SECONDS", 0.05)

    class StuckProc:
        def __init__(self) -> None:
            self.returncode = None
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return -15

        async def communicate(self):
            await asyncio.sleep(2.0)
            return b"", b""

    proc = StuckProc()

    async def fake_exec(*cmd, **kwargs):
        return proc

    with patch("app.services.audio_service._find_player_cmd", side_effect=lambda p: ["/usr/bin/mpv", str(p)]), \
         patch("app.services.audio_service._find_fallback_cmds", return_value=[]), \
         patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
        res = await audio_service.play_audio_clip(clip="completion_0")

    assert proc.terminated is True
    assert res["status"] == "timeout"
    assert res["completed"] is False


def test_audio_routes_validation_and_playback() -> None:
    app = FastAPI()
    app.include_router(api_router)
    client = TestClient(app)

    # Reject empty payload
    bad_empty = client.post("/api/audio/play", json={})
    assert bad_empty.status_code == 400

    # Reject invalid clip pattern
    bad_pattern = client.post("/api/audio/play", json={"clip": "../bad"})
    assert bad_pattern.status_code == 422

    with patch("app.api.routes.play_audio_clip", new=AsyncMock(return_value={"status": "completed", "completed": True, "clip": "completion_0"})), \
         patch("app.api.routes.stop_audio_playback", new=AsyncMock(return_value=True)):
        ok = client.post("/api/audio/play", json={"clip": "completion_0"})
        assert ok.status_code == 200
        assert ok.json()["completed"] is True

        stopped = client.post("/api/audio/stop")
        assert stopped.status_code == 200
        assert stopped.json() == {"status": "stopped", "had_active": True}


@pytest.mark.asyncio
async def test_lid_closing_broadcasts_sorting_success_before_db_sync() -> None:
    assert LidClosingState.timeout_seconds >= 20.0

    call_order: list[str] = []

    sm = MagicMock()
    sm.context = {
        "target_bin": BinId.RECYCLABLE,
        "deposit_confirmed": True,
        "weight_before_g": 100.0,
    }
    sm.transition_to = AsyncMock()

    servos = MagicMock()
    servos.close_bin = AsyncMock(return_value=True)

    ultrasonic = MagicMock()
    ultrasonic.read_distance.return_value = 30.0
    ultrasonic.calculate_fill_percentage.return_value = 25.0
    ultrasonic.get_sensor_status.return_value = "online"

    supabase = MagicMock()

    async def fake_record_weight(*args, **kwargs):
        call_order.append("record_deposit_weight")

    async def fake_update_status(*args, **kwargs):
        call_order.append("update_sorting_event_status")

    supabase.record_deposit_weight = AsyncMock(side_effect=fake_record_weight)
    supabase.update_sorting_event_status = AsyncMock(side_effect=fake_update_status)
    supabase.record_sensor_reading = AsyncMock()
    supabase.get_today_stats = AsyncMock(
        return_value=SimpleNamespace(
            total_items=1,
            glass_metal_count=0,
            recyclable_count=1,
            non_recyclable_count=0,
        )
    )

    svc = SortingService(
        camera=MagicMock(),
        hand_tracker=MagicMock(),
        ai_service=MagicMock(),
        classifier=MagicMock(),
        servos=servos,
        ultrasonic=ultrasonic,
        weight=MagicMock(),
        supabase=supabase,
        state_machine=sm,
    )
    svc._current_event_id = "evt-audio-order"
    svc.WEIGHT_SETTLE_SECONDS = 0.0
    svc.RESULT_DISPLAY_S = 0.0
    svc._read_bin_weight = AsyncMock(return_value=142.0)

    async def fake_broadcast_json(payload: dict) -> None:
        if payload.get("type") == "sorting_success":
            call_order.append("sorting_success")

    with patch("app.services.sorting_service.ws_manager.broadcast_json", side_effect=fake_broadcast_json), \
         patch("app.services.sorting_service.ws_manager.broadcast", new=AsyncMock()):
        await svc._step_lid_closing()

    assert "sorting_success" in call_order
    assert "record_deposit_weight" in call_order
    assert call_order.index("sorting_success") < call_order.index("record_deposit_weight")
    assert call_order.index("sorting_success") < call_order.index("update_sorting_event_status")


def test_bins_api_exposes_independent_fill_and_weight_percentage_fields(monkeypatch) -> None:
    """GET /api/bins exposes configured weightPercentage and fillAvailable without inventing data."""
    from app.core.config import get_settings
    from app.services.weight_service import WeightService
    from app.services.ultrasonic_service import UltrasonicService
    from app.schemas.hardware import HardwareConfig

    monkeypatch.setenv("BIN_MAX_WEIGHT_G_1", "5000")
    monkeypatch.delenv("BIN_MAX_WEIGHT_G_2", raising=False)
    monkeypatch.delenv("BIN_MAX_WEIGHT_G", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        weight_svc = WeightService(simulation_mode=False, weight_rule_enabled=False)
        ctrl = weight_svc.get_controller(BinId.GLASS_METAL)
        assert ctrl is not None
        ctrl.tare_offset = 100.0
        ctrl.scale_factor = 10.0
        weight_svc._latest_weights[BinId.GLASS_METAL] = 2000.0
        weight_svc._signal_ok[BinId.GLASS_METAL] = True

        ultrasonic_svc = UltrasonicService(config=HardwareConfig(), simulation_mode=True)

        app = FastAPI()
        app.include_router(api_router)
        app.state.settings = settings
        app.state.weight_service = weight_svc
        app.state.ultrasonic_service = ultrasonic_svc

        client = TestClient(app)
        resp = client.get("/api/bins")
        assert resp.status_code == 200
        bins = resp.json()
        assert len(bins) == 3

        gm = next(b for b in bins if b["id"] == "glass_metal")
        rec = next(b for b in bins if b["id"] == "recyclable")
        nr = next(b for b in bins if b["id"] == "non_recyclable")
        assert nr["binNumber"] == 3

        assert gm["weightCapacityConfigured"] is True
        assert gm["weightPercentage"] == 40.0
        assert gm["fillAvailable"] is False

        assert rec["weightCapacityConfigured"] is False
        assert rec["weightPercentage"] is None
        assert rec["fillAvailable"] is False
    finally:
        get_settings.cache_clear()
