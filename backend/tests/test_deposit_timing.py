"""
Sortyx 2.0 — Deposit wait window & physical confirmation timing tests.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import BinId, SortingStatus, SystemState, WasteCategory
from app.schemas.hardware import HardwareConfig
from app.services.classification_service import ClassificationService
from app.services.servo_service import ServoService
from app.services.sorting_service import SortingService
from app.services.supabase_service import SupabaseService
from app.services.ultrasonic_service import UltrasonicService
from app.state_machine.machine import SortingStateMachine


def _build_sorting(simulation_mode: bool = True, weight=None):
    hw = HardwareConfig()
    if not simulation_mode:
        # Configure physical ultrasonic pins for Bin 3 (non_recyclable)
        hw.bins["non_recyclable"].ultrasonic.trigger_pin = 23
        hw.bins["non_recyclable"].ultrasonic.echo_pin = 6
    sm = SortingStateMachine()
    supabase = SupabaseService(url="https://your-project.supabase.co", secret_key="dummy_secret")
    servos = ServoService(config=hw, simulation_mode=True)
    ultrasonic = UltrasonicService(config=hw, simulation_mode=simulation_mode)
    sorting = SortingService(
        camera=MagicMock(),
        hand_tracker=MagicMock(),
        ai_service=MagicMock(),
        classifier=ClassificationService(),
        servos=servos,
        ultrasonic=ultrasonic,
        supabase=supabase,
        state_machine=sm,
        weight=weight,
    )
    return sorting, sm, supabase, ultrasonic


@pytest.mark.asyncio
async def test_simulation_deposit_window_gives_user_time_for_voice_and_drop() -> None:
    """Simulation mode must hold lid open >= 4.0s by default so voice prompt & deposit are never rushed."""
    assert SortingService.SIM_DEPOSIT_WINDOW_S >= 4.0
    assert SortingService.DEPOSIT_POLL_ATTEMPTS * SortingService.DEPOSIT_POLL_INTERVAL_S >= 10.0
    assert SortingService.MIN_DEPOSIT_INSTRUCTION_WAIT_S >= 2.5


@pytest.mark.asyncio
async def test_physical_deposit_waits_for_instruction_before_closing_on_early_drop() -> None:
    """Even if ultrasonic detects a drop immediately, wait MIN_DEPOSIT_INSTRUCTION_WAIT_S so speech isn't cut off."""
    sorting, sm, supabase, ultrasonic = _build_sorting(simulation_mode=False)
    await sm.transition_to(SystemState.CAMERA_ACTIVE)
    await sm.transition_to(SystemState.IMAGE_CAPTURE)
    await sm.transition_to(SystemState.CLASSIFYING)
    await sm.transition_to(SystemState.CLASSIFICATION_RESULT)
    await sm.transition_to(SystemState.SERVO_OPENING, target_bin=BinId.NON_RECYCLABLE)
    await sm.transition_to(SystemState.AWAITING_DEPOSIT, target_bin=BinId.NON_RECYCLABLE, baseline_distance=60.0)

    ev_id = await supabase.create_sorting_event(
        waste_name="Greasy Napkin",
        category=WasteCategory.NON_RECYCLABLE,
        confidence=0.95,
    )
    sorting._current_event_id = ev_id

    sleep_durations: list[float] = []

    async def fake_sleep(dur: float) -> None:
        sleep_durations.append(dur)

    with patch.object(ultrasonic, "attempt_deposit_confirmation", return_value=(True, "Drop detected")), \
         patch.object(sorting, "_sleep", side_effect=fake_sleep):
        await sorting._step_awaiting_deposit()

    assert sm.current_state == SystemState.LID_CLOSING
    assert sm.context.get("deposit_confirmed") is True
    assert sum(sleep_durations) >= sorting.MIN_DEPOSIT_INSTRUCTION_WAIT_S


@pytest.mark.asyncio
async def test_physical_deposit_confirms_via_load_cell_when_ultrasonic_misses() -> None:
    """If calibrated weight rises >= 3g while lid is open, confirm deposit without waiting full timeout."""
    weight = MagicMock()
    weight.is_calibrated = MagicMock(return_value=True)
    weight.read_weight_async = AsyncMock(return_value=520.0)

    sorting, sm, supabase, ultrasonic = _build_sorting(simulation_mode=False, weight=weight)
    await sm.transition_to(SystemState.CAMERA_ACTIVE)
    await sm.transition_to(SystemState.IMAGE_CAPTURE)
    await sm.transition_to(SystemState.CLASSIFYING)
    await sm.transition_to(SystemState.CLASSIFICATION_RESULT)
    await sm.transition_to(SystemState.SERVO_OPENING, target_bin=BinId.NON_RECYCLABLE)
    await sm.transition_to(
        SystemState.AWAITING_DEPOSIT,
        target_bin=BinId.NON_RECYCLABLE,
        baseline_distance=60.0,
        weight_before_g=500.0,
    )

    ev_id = await supabase.create_sorting_event(
        waste_name="Greasy Napkin",
        category=WasteCategory.NON_RECYCLABLE,
        confidence=0.95,
    )
    sorting._current_event_id = ev_id

    with patch.object(ultrasonic, "attempt_deposit_confirmation", return_value=(False, "No drop")), \
         patch.object(sorting, "_sleep", new_callable=AsyncMock):
        await sorting._step_awaiting_deposit()

    assert sm.current_state == SystemState.LID_CLOSING
    assert sm.context.get("deposit_confirmed") is True


@pytest.mark.asyncio
async def test_physical_deposit_timeout_without_drop_marks_unconfirmed() -> None:
    """If physical sensor never detects a drop or weight gain, mark UNCONFIRMED instead of faking confirmed."""
    sorting, sm, supabase, ultrasonic = _build_sorting(simulation_mode=False)
    await sm.transition_to(SystemState.CAMERA_ACTIVE)
    await sm.transition_to(SystemState.IMAGE_CAPTURE)
    await sm.transition_to(SystemState.CLASSIFYING)
    await sm.transition_to(SystemState.CLASSIFICATION_RESULT)
    await sm.transition_to(SystemState.SERVO_OPENING, target_bin=BinId.NON_RECYCLABLE)
    await sm.transition_to(SystemState.AWAITING_DEPOSIT, target_bin=BinId.NON_RECYCLABLE, baseline_distance=60.0)

    ev_id = await supabase.create_sorting_event(
        waste_name="Greasy Napkin",
        category=WasteCategory.NON_RECYCLABLE,
        confidence=0.95,
    )
    sorting._current_event_id = ev_id

    with patch.object(ultrasonic, "attempt_deposit_confirmation", return_value=(False, "No drop")), \
         patch.object(sorting, "_sleep", new_callable=AsyncMock):
        await sorting._step_awaiting_deposit()

    assert sm.current_state == SystemState.LID_CLOSING
    assert sm.context.get("deposit_confirmed") is False
    assert sm.context.get("deposit_status") == "unconfirmed"
    assert supabase._offline_events_queue[ev_id]["sorting_status"] == SortingStatus.DEPOSIT_UNCONFIRMED.value
