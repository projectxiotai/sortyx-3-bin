"""
Sortyx 2.0 — Deposit weight and Cloud Run metadata persistence tests.
"""

from __future__ import annotations

from datetime import timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import BinId, ClassificationStatus, SortingStatus, SystemState, WasteCategory
from app.schemas.classification import AIResponseMetadata
from app.schemas.hardware import HardwareConfig
from app.services.classification_service import ClassificationService
from app.services.cloud_run_service import CloudRunService
from app.services.servo_service import ServoService
from app.services.sorting_service import SortingService
from app.services.supabase_service import SupabaseService
from app.services.ultrasonic_service import UltrasonicService
from app.state_machine.machine import SortingStateMachine


def _sorting_with_weights(*weights):
    hw_config = HardwareConfig()
    weight = MagicMock()
    weight.read_weight_async = AsyncMock(side_effect=list(weights))
    supabase = SupabaseService(url="https://your-project.supabase.co", secret_key="dummy_secret")
    sm = SortingStateMachine()
    sorting = SortingService(
        camera=MagicMock(),
        hand_tracker=MagicMock(),
        ai_service=MagicMock(),
        classifier=ClassificationService(),
        servos=ServoService(config=hw_config, simulation_mode=True),
        ultrasonic=UltrasonicService(config=hw_config, simulation_mode=True),
        supabase=supabase,
        state_machine=sm,
        weight=weight,
    )
    return sorting, sm, supabase, weight


async def _run_deposit_cycle(sorting: SortingService, sm: SortingStateMachine, bin_id: BinId) -> None:
    await sm.transition_to(SystemState.CAMERA_ACTIVE)
    await sm.transition_to(SystemState.IMAGE_CAPTURE)
    await sm.transition_to(SystemState.CLASSIFYING)
    await sm.transition_to(SystemState.CLASSIFICATION_RESULT)
    await sm.transition_to(SystemState.SERVO_OPENING, target_bin=bin_id)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        await sorting._step_servo_opening()
        await sorting._step_awaiting_deposit()
        await sorting._step_lid_closing()


@pytest.mark.asyncio
async def test_deposit_weight_is_difference_of_before_and_after_readings() -> None:
    sorting, sm, supabase, weight = _sorting_with_weights(1200.0, 1385.5)
    event_id = await supabase.create_sorting_event(
        waste_name="Plastic Bottle",
        category=WasteCategory.RECYCLABLE,
        confidence=0.95,
        sorting_status=SortingStatus.BIN_OPENING,
    )
    sorting._current_event_id = event_id

    await _run_deposit_cycle(sorting, sm, BinId.GLASS_METAL)

    row = supabase._offline_events_queue[event_id]
    assert row["weight_before_g"] == 1200.0
    assert row["weight_after_g"] == 1385.5
    assert row["sorting_status"] == SortingStatus.COMPLETED.value
    assert row["completed_at"] is not None
    assert weight.read_weight_async.await_count == 2
    for call in weight.read_weight_async.await_args_list:
        assert call.args[0] == BinId.GLASS_METAL
        assert call.kwargs["samples"] == SortingService.DEPOSIT_WEIGHT_SAMPLES


@pytest.mark.asyncio
async def test_uncalibrated_load_cell_stores_no_weight() -> None:
    sorting, sm, supabase, _ = _sorting_with_weights(None, None)
    event_id = await supabase.create_sorting_event(
        waste_name="Cardboard",
        category=WasteCategory.RECYCLABLE,
        confidence=0.9,
        sorting_status=SortingStatus.BIN_OPENING,
    )
    sorting._current_event_id = event_id

    await _run_deposit_cycle(sorting, sm, BinId.RECYCLABLE)

    row = supabase._offline_events_queue[event_id]
    assert row["weight_before_g"] is None
    assert row["weight_after_g"] is None
    assert row["sorting_status"] == SortingStatus.COMPLETED.value


@pytest.mark.asyncio
async def test_cloud_run_fields_are_stored_on_waste_event() -> None:
    svc = CloudRunService(confidence_threshold=0.7)
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "classification": "metal",
        "confidence": 0.93,
        "item_name": "Plastic Bottle",
        "bin_color": "Blue",
        "explanation": "PET bottle",
        "timestamp": "2026-11-10T12:39:02.122501",
        "processing_time": 0.68,
        "ai_provider": "Vertex AI gemini-2.5-flash-lite",
    }
    with patch.object(svc._client, "post", new=AsyncMock(return_value=mock_resp)):
        ai_response = await svc.classify_waste(b"\xff\xd8fake")

    result = ClassificationService(confidence_threshold=0.75).validate_classification(ai_response)
    assert result.ai is not None
    assert result.ai.timestamp.tzinfo == timezone.utc

    supabase = SupabaseService(url="https://your-project.supabase.co", secret_key="dummy_secret")
    event_id = await supabase.create_sorting_event(
        waste_name=result.waste_name,
        category=result.category,
        confidence=result.confidence,
        classification_status=result.classification_status,
        ai=result.ai,
    )
    row = supabase._offline_events_queue[event_id]
    assert row["classification"] == "glass_metal"
    assert row["bin_color"] == "Blue"
    assert row["ai_provider"] == "Vertex AI gemini-2.5-flash-lite"
    assert row["processing_time_s"] == 0.68
    assert row["ai_timestamp"].startswith("2026-11-10T12:39:02")
    assert row["category"] == "glass_metal"
    assert row["material"] == "PET"


@pytest.mark.asyncio
async def test_manual_review_event_has_no_bin_and_keeps_hazard_flag() -> None:
    supabase = SupabaseService(url="https://your-project.supabase.co", secret_key="dummy_secret")
    supabase._bin_id_cache = {"recyclable": "bin-2"}
    event_id = await supabase.create_sorting_event(
        waste_name="Syringe",
        category=None,
        confidence=0.9,
        classification_status=ClassificationStatus.HAZARDOUS,
        sorting_status=SortingStatus.FAILED,
        ai=AIResponseMetadata(classification="Non-Recyclable"),
        is_hazardous=True,
    )
    row = supabase._offline_events_queue[event_id]
    assert row["bin_id"] is None
    assert row["is_hazardous"] is True
    assert row["material"] is None
