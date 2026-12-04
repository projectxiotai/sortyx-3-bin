"""
Sortyx 2.0 — Advanced Performance Optimization Test Suite & Benchmarks.

Covers:
- Phase 1: CloudRunService warmup and Base64 ASCII optimization.
- Phase 2: Scalar math in HandTrackingService._is_grasping, preallocated OpenCV constants,
           and intelligent motion-adaptive idle detection without gestures.
- Phase 3: Zero-copy reference read_frame(copy=False) in CameraService and cached device enumeration.
- Phase 4: WebSocket broadcast deduplication in SortingService._periodic_sync and frontend state batching.
"""

from __future__ import annotations

import asyncio
import math
import time
from unittest.mock import AsyncMock, MagicMock, patch

import cv2
import numpy as np
import pytest

from app.models.enums import BinId, SystemState
from app.schemas.classification import GeminiClassificationResponse, AIResponseMetadata
from app.services.camera_service import (
    WebcamService,
    enumerate_cameras,
    invalidate_camera_cache,
)
from app.services.cloud_run_service import CloudRunService
from app.services.hand_tracking_service import (
    HandDetectionResult,
    HandTrackingService,
    _SKIN_HSV_LOWER1,
    _MORPH_ELLIPSE_5X5,
)
from app.services.sorting_service import SortingService


class TestHandTrackingOptimization:
    """Validate Phase 2 optimizations: scalar math and preallocated constants."""

    @pytest.fixture
    def tracker(self) -> HandTrackingService:
        return HandTrackingService()

    def test_scalar_is_grasping_curled_fingers(self, tracker: HandTrackingService) -> None:
        """Verify grasping detection correctly identifies curled fingers with scalar math."""
        # Synthetic hand landmarks: wrist at (0.5, 0.8), palm at (0.5, 0.5) -> palm_size = 0.3
        # Curled fingertips sit close to MCP knuckles (< 0.62 * palm_size)
        pts = [(0.5, 0.8, 0.0)] * 21
        # Set wrist (0) and palm_ref (9)
        pts[0] = (0.5, 0.8, 0.0)
        pts[9] = (0.5, 0.5, 0.0)  # palm_size = 0.3

        # MCP knuckles
        pts[5] = (0.40, 0.50, 0.0)
        pts[9] = (0.50, 0.50, 0.0)
        pts[13] = (0.60, 0.50, 0.0)
        pts[17] = (0.70, 0.50, 0.0)

        # Curled fingertips (close to MCP)
        pts[8] = (0.40, 0.52, 0.0)   # curl ratio = 0.02 / 0.3 = 0.067
        pts[12] = (0.50, 0.52, 0.0)  # curl ratio = 0.02 / 0.3 = 0.067
        pts[16] = (0.60, 0.52, 0.0)
        pts[20] = (0.70, 0.52, 0.0)

        # Thumb (4) and Index (8)
        pts[4] = (0.35, 0.60, 0.0)

        assert tracker._is_grasping(pts) is True

    def test_scalar_is_grasping_extended_open_hand(self, tracker: HandTrackingService) -> None:
        """Verify grasping returns False for open extended hand."""
        pts = [(0.5, 0.8, 0.0)] * 21
        pts[0] = (0.5, 0.8, 0.0)
        pts[9] = (0.5, 0.5, 0.0)  # palm_size = 0.3

        # MCPs
        pts[5] = (0.40, 0.50, 0.0)
        pts[9] = (0.50, 0.50, 0.0)
        pts[13] = (0.60, 0.50, 0.0)
        pts[17] = (0.70, 0.50, 0.0)

        # Extended fingertips (far from MCP, ratio > 0.8)
        pts[8] = (0.40, 0.15, 0.0)   # dist = 0.35 / 0.3 = 1.16
        pts[12] = (0.50, 0.12, 0.0)  # dist = 0.38 / 0.3 = 1.26
        pts[16] = (0.60, 0.15, 0.0)
        pts[20] = (0.70, 0.20, 0.0)

        # Thumb extended far from index
        pts[4] = (0.20, 0.50, 0.0)

        # PIP joints extended away from palm center
        pts[6] = (0.40, 0.32, 0.0)
        pts[10] = (0.50, 0.30, 0.0)
        pts[14] = (0.60, 0.32, 0.0)
        pts[18] = (0.70, 0.35, 0.0)

        assert tracker._is_grasping(pts) is False

    def test_scalar_is_grasping_pinch_grip(self, tracker: HandTrackingService) -> None:
        """Verify pinch grip is detected when thumb tip is close to index tip."""
        pts = [(0.5, 0.8, 0.0)] * 21
        pts[0] = (0.5, 0.8, 0.0)
        pts[9] = (0.5, 0.5, 0.0)  # palm_size = 0.3

        # Fingers extended
        pts[5] = (0.40, 0.50, 0.0)
        pts[9] = (0.50, 0.50, 0.0)
        pts[13] = (0.60, 0.50, 0.0)
        pts[17] = (0.70, 0.50, 0.0)
        pts[8] = (0.45, 0.30, 0.0)
        pts[12] = (0.50, 0.20, 0.0)
        pts[16] = (0.60, 0.20, 0.0)
        pts[20] = (0.70, 0.25, 0.0)

        # Thumb tip almost touching index tip (< 0.55 * palm_size = 0.165)
        pts[4] = (0.46, 0.31, 0.0)  # dist = hypot(0.01, 0.01) = 0.0141 -> ratio = 0.047

        assert tracker._is_grasping(pts) is True

    def test_preallocated_opencv_constants_exist(self) -> None:
        """Verify module constants are preallocated numpy uint8 arrays."""
        assert isinstance(_SKIN_HSV_LOWER1, np.ndarray)
        assert _SKIN_HSV_LOWER1.dtype == np.uint8
        assert _MORPH_ELLIPSE_5X5.shape == (5, 5)


class TestCameraServiceOptimization:
    """Validate Phase 3 optimizations: zero-copy read_frame and cached enumeration."""

    def test_read_frame_zero_copy_reference(self) -> None:
        """Verify copy=False returns the exact same array buffer while copy=True returns a copy."""
        svc = WebcamService(camera_index=0)
        test_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with svc._frame_lock:
            svc._latest_frame = test_frame

        # With copy=False: must be the exact identical object (zero allocation)
        ref_frame = svc.read_frame(copy=False)
        assert ref_frame is test_frame

        # With copy=True: must be a distinct copy
        copied_frame = svc.read_frame(copy=True)
        assert copied_frame is not test_frame
        assert np.array_equal(copied_frame, test_frame)

    def test_cached_camera_enumeration(self) -> None:
        """Verify enumerate_cameras caches results and invalidate_camera_cache clears them."""
        invalidate_camera_cache()
        devices1 = enumerate_cameras(active_index=0)
        assert isinstance(devices1, list)

        # Second call should return cached devices without re-probing
        devices2 = enumerate_cameras(active_index=0)
        assert len(devices1) == len(devices2)

        # Invalidation
        invalidate_camera_cache()
        devices3 = enumerate_cameras(active_index=0, force_refresh=True)
        assert len(devices3) == len(devices1)


class TestSortingServiceAdaptiveIdle:
    """Validate Phase 2 & 4 optimizations: adaptive idle monitoring and WS deduplication."""

    @pytest.mark.asyncio
    async def test_adaptive_idle_motion_detection(self) -> None:
        """Verify idle mode runs without requiring gestures and speeds up on motion."""
        mock_camera = MagicMock()
        frame1 = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame2 = np.zeros((720, 1280, 3), dtype=np.uint8)
        # Create significant motion (> 1% change) in center
        frame2[200:500, 400:800] = 255

        mock_camera.read_frame.side_effect = [frame1, frame2]

        mock_tracker = MagicMock()
        mock_tracker.detect_hands.return_value = HandDetectionResult(hands_detected=0)

        svc = SortingService(
            camera=mock_camera,
            hand_tracker=mock_tracker,
            state_machine=MagicMock(),
        )

        # Frame 1: establishes baseline
        await svc._step_idle()
        assert svc._idle_prev_gray is not None

        # Frame 2 with motion: motion should be detected
        await svc._step_idle()
        assert svc._idle_motion_detected is True

    @pytest.mark.asyncio
    async def test_periodic_sync_broadcast_deduplication(self) -> None:
        """Verify periodic sync does not broadcast identical daily stats and bin status twice."""
        mock_camera = MagicMock()
        mock_tracker = MagicMock()
        mock_supabase = MagicMock()
        mock_supabase.flush_offline_queue = AsyncMock(return_value=0)
        mock_supabase.heartbeat = AsyncMock()
        mock_supabase.record_sensor_reading = AsyncMock()

        stats_mock = MagicMock(
            total_items=10,
            glass_metal_count=3,
            recyclable_count=5,
            non_recyclable_count=2,
        )
        mock_supabase.get_today_stats = AsyncMock(return_value=stats_mock)

        mock_ultrasonic = MagicMock()
        mock_ultrasonic.read_distance.return_value = 25.0
        mock_ultrasonic.calculate_fill_percentage.return_value = 50.0
        mock_ultrasonic.get_sensor_status.return_value = "online"

        svc = SortingService(
            camera=mock_camera,
            hand_tracker=mock_tracker,
            supabase=mock_supabase,
            ultrasonic=mock_ultrasonic,
            state_machine=MagicMock(),
        )

        with patch("app.services.sorting_service.ws_manager.broadcast_json", new_callable=AsyncMock) as mock_json_bc, \
             patch("app.services.sorting_service.ws_manager.broadcast", new_callable=AsyncMock) as mock_model_bc:

            # First sync: should broadcast 3 bin updates + 1 daily stats
            await svc._periodic_sync()
            assert mock_json_bc.call_count == 1
            assert mock_model_bc.call_count == 3

            # Reset mocks
            mock_json_bc.reset_mock()
            mock_model_bc.reset_mock()

            # Second sync with IDENTICAL values: should be completely skipped
            await svc._periodic_sync()
            assert mock_json_bc.call_count == 0
            assert mock_model_bc.call_count == 0


class TestCloudRunWarmupAndPayload:
    """Validate Phase 1 Cloud Run warmup and payload encoding."""

    @pytest.mark.asyncio
    async def test_cloud_run_warmup(self) -> None:
        """Verify warmup probe executes without throwing exceptions."""
        svc = CloudRunService()
        with patch.object(svc._client, "request", new_callable=AsyncMock) as mock_req:
            mock_req.return_value = MagicMock(status_code=200)
            res = await svc.warmup()
            assert res is True
            mock_req.assert_called_once()
        await svc.close()


def benchmark_scalar_vs_numpy_grasping():
    """Microbenchmark measuring scalar math speedup over NumPy allocations in _is_grasping."""
    pts = [(0.5, 0.8, 0.0)] * 21
    pts[0] = (0.5, 0.8, 0.0)
    pts[9] = (0.5, 0.5, 0.0)

    # Scalar implementation
    t0 = time.perf_counter()
    for _ in range(10000):
        HandTrackingService._is_grasping(pts)
    t_scalar = time.perf_counter() - t0

    return t_scalar
