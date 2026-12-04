"""
Sortyx 2.0 — Pipeline Performance Optimization Unit Tests (Phases 1-4).

Covers:
Phase 1: Elimination of duplicate MediaPipe full-frame inference,
         timestamp/age validation, stale detection fallback, and cropped-region re-verify.
Phase 2: Elimination of redundant frame resizing, coordinate transformation accuracy,
         aspect ratio handling, and direct scaling factor calculation.
Phase 3: Image encoding optimization, separation of AI vs preview quality,
         and maximum dimension capping.
Phase 4: AI HTTP communication via persistent httpx.AsyncClient, connection pooling,
         timeout handling, and error resilience.
"""

from __future__ import annotations

import asyncio
import base64
import time
from unittest.mock import AsyncMock, MagicMock, patch

import cv2
import numpy as np
import pytest
import httpx

from app.hardware.camera import create_camera_service
from app.models.enums import BinId, SystemState, WasteCategory
from app.schemas.classification import GeminiClassificationResponse
from app.schemas.hardware import HardwareConfig
from app.services.classification_service import ClassificationService
from app.services.cloud_run_service import CloudRunService, DEFAULT_CLOUD_RUN_ENDPOINT
from app.services.hand_tracking_service import HandDetectionResult, HandTrackingService
from app.services.servo_service import ServoService
from app.services.sorting_service import SortingService
from app.services.supabase_service import SupabaseService
from app.services.ultrasonic_service import UltrasonicService
from app.state_machine.machine import SortingStateMachine


@pytest.fixture
def test_sorting_service():
    """Create a SortingService instance configured for unit testing."""
    hw_config = HardwareConfig()
    camera = create_camera_service(source="WEBCAM", device_index=0)
    hand_tracker = HandTrackingService(model_complexity=0)
    ai_service = CloudRunService(endpoint="https://sortyx-classify-5bwsw4lr6q-uc.a.run.app/api/classify")
    classifier = ClassificationService(confidence_threshold=0.75)
    servos = ServoService(config=hw_config, simulation_mode=True)
    ultrasonic = UltrasonicService(config=hw_config, simulation_mode=True)
    supabase = SupabaseService(url="https://dummy.supabase.co", secret_key="dummy_secret")
    sm = SortingStateMachine()

    return SortingService(
        camera=camera,
        hand_tracker=hand_tracker,
        ai_service=ai_service,
        classifier=classifier,
        servos=servos,
        ultrasonic=ultrasonic,
        supabase=supabase,
        state_machine=sm,
    )


# ===========================================================================
# PHASE 1: Eliminate Duplicate MediaPipe Inference Tests
# ===========================================================================

class TestPhase1MediaPipeOptimization:
    @pytest.mark.asyncio
    async def test_fresh_detection_uses_cropped_region_verify(self, test_sorting_service):
        """Fresh tracking detection (< VERIFY_MAX_AGE_S) must re-verify using a small crop."""
        svc = test_sorting_service
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)

        # Mock detection with bounding box at center of tracking frame (480x270)
        detection = HandDetectionResult(
            hands_detected=1,
            hand_holding_object=True,
            bounding_boxes=[(160, 90, 80, 80)],
            centroid=(200.0, 130.0),
        )

        detected_crops = []

        def mock_detect_hands(crop_frame):
            detected_crops.append(crop_frame.shape)
            return HandDetectionResult(hands_detected=1, bounding_boxes=[(10, 10, 50, 50)])

        with patch.object(svc.hand_tracker, "detect_hands", side_effect=mock_detect_hands), \
             patch.object(svc.sm, "transition_to", new=AsyncMock(return_value=True)):

            now = time.time()
            await svc._begin_capture(
                frame,
                elapsed=1.0,
                detection=detection,
                tracking_width=480,
                tracking_height=270,
                detection_timestamp=now - 0.05,  # 50ms age < 200ms threshold
            )

            # Should have called detect_hands on a small crop (VERIFY_CROP_SIZE x VERIFY_CROP_SIZE)
            assert len(detected_crops) == 1
            assert detected_crops[0] == (svc.VERIFY_CROP_SIZE, svc.VERIFY_CROP_SIZE, 3)
            # Full frame (720, 1280) should NOT have been passed to detect_hands
            assert (720, 1280, 3) not in detected_crops

    @pytest.mark.asyncio
    async def test_stale_detection_triggers_full_frame_fallback(self, test_sorting_service):
        """Detection older than VERIFY_MAX_AGE_S must fall back to full-frame re-verification."""
        svc = test_sorting_service
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)

        detection = HandDetectionResult(
            hands_detected=1,
            bounding_boxes=[(100, 100, 50, 50)],
        )

        detected_frames = []

        def mock_detect_hands(f):
            detected_frames.append(f.shape)
            return HandDetectionResult(hands_detected=1)

        with patch.object(svc.hand_tracker, "detect_hands", side_effect=mock_detect_hands), \
             patch.object(svc.sm, "transition_to", new=AsyncMock(return_value=True)):

            now = time.time()
            await svc._begin_capture(
                frame,
                elapsed=1.0,
                detection=detection,
                tracking_width=480,
                tracking_height=270,
                detection_timestamp=now - 0.50,  # 500ms age > 200ms threshold -> stale!
            )

            # Stale detection falls back to full-frame verify
            assert len(detected_frames) == 1
            assert detected_frames[0] == (720, 1280, 3)

    @pytest.mark.asyncio
    async def test_stale_verification_failure_aborts_capture(self, test_sorting_service):
        """If hand has departed (0 hands found during verification), capture is aborted."""
        svc = test_sorting_service
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)

        detection = HandDetectionResult(
            hands_detected=1,
            bounding_boxes=[(100, 100, 50, 50)],
        )

        # Verification finds 0 hands
        mock_detect = MagicMock(return_value=HandDetectionResult(hands_detected=0))

        with patch.object(svc.hand_tracker, "detect_hands", mock_detect), \
             patch.object(svc.sm, "transition_to", new=AsyncMock()) as mock_trans:

            await svc._begin_capture(
                frame,
                elapsed=1.0,
                detection=detection,
                tracking_width=480,
                tracking_height=270,
                detection_timestamp=0.0,  # No timestamp -> falls back to full frame
            )

            # Capture aborted, no transition to IMAGE_CAPTURE
            mock_trans.assert_not_called()
            assert svc._stable_hand_frames_count == 0


# ===========================================================================
# PHASE 2: Eliminate Redundant Frame Resizing Tests
# ===========================================================================

class TestPhase2ResizeOptimization:
    def test_crop_uses_passed_tracking_dimensions(self, test_sorting_service):
        """_crop_for_classification must NOT call _downscaled_for_tracking when dimensions are passed."""
        svc = test_sorting_service
        frame = np.full((720, 1280, 3), 100, dtype=np.uint8)

        detection = HandDetectionResult(
            hands_detected=1,
            bounding_boxes=[(100, 50, 80, 80)],
        )

        with patch.object(svc, "_downscaled_for_tracking") as mock_downscale:
            crop = svc._crop_for_classification(
                frame,
                detection,
                tracking_width=480,
                tracking_height=270,
            )

            # _downscaled_for_tracking should NEVER be called!
            mock_downscale.assert_not_called()
            assert crop is not None
            assert crop.ndim == 3
            assert crop.shape[0] > 0 and crop.shape[1] > 0

    def test_coordinate_transformation_multiple_aspect_ratios(self, test_sorting_service):
        """Verify coordinate scaling factors across 16:9, 4:3, 1:1, and 9:16 aspect ratios."""
        svc = test_sorting_service

        test_resolutions = [
            (1280, 720, 480, 270),    # 16:9 widescreen
            (640, 480, 480, 360),     # 4:3 standard
            (800, 800, 480, 480),     # 1:1 square
            (720, 1280, 480, 853),    # 9:16 portrait
        ]

        for orig_w, orig_h, track_w, track_h in test_resolutions:
            frame = np.full((orig_h, orig_w, 3), 100, dtype=np.uint8)
            # Box in center of tracking frame
            bx, by, bw, bh = track_w // 4, track_h // 4, track_w // 4, track_h // 4
            detection = HandDetectionResult(
                hands_detected=1,
                bounding_boxes=[(bx, by, bw, bh)],
            )

            crop = svc._crop_for_classification(
                frame,
                detection,
                tracking_width=track_w,
                tracking_height=track_h,
            )

            assert crop is not None
            assert crop.size > 0
            # Crop dimensions must be within frame bounds
            assert crop.shape[0] <= orig_h
            assert crop.shape[1] <= orig_w

    def test_crop_downscales_oversized_regions_to_ai_max_dimension(self, test_sorting_service):
        """Large crops exceeding AI_MAX_DIMENSION must be downscaled to exactly fit within it."""
        svc = test_sorting_service
        # 4K-ish frame
        frame = np.full((1440, 2560, 3), 100, dtype=np.uint8)
        # Large bounding box spanning most of frame
        detection = HandDetectionResult(
            hands_detected=1,
            bounding_boxes=[(50, 50, 400, 200)],
        )

        crop = svc._crop_for_classification(
            frame,
            detection,
            tracking_width=480,
            tracking_height=270,
        )

        max_dim = max(crop.shape[:2])
        assert max_dim <= svc.AI_MAX_DIMENSION


# ===========================================================================
# PHASE 3: Image Encoding Optimization Tests
# ===========================================================================

class TestPhase3ImageEncodingOptimization:
    def test_ai_quality_separated_from_preview_quality(self, test_sorting_service):
        """AI classification quality (75) must be separate from preview quality (90)."""
        svc = test_sorting_service
        assert svc.AI_JPEG_QUALITY == 75
        assert svc.JPEG_QUALITY == 90
        assert svc.AI_JPEG_QUALITY != svc.JPEG_QUALITY

    def test_encoding_quality_reduces_payload_size(self, test_sorting_service):
        """JPEG quality 75 must produce smaller payload than quality 90."""
        svc = test_sorting_service
        frame = np.random.randint(0, 255, (480, 640, 3), dtype=np.uint8)

        bytes_ai = svc._encode_jpeg(frame, quality=svc.AI_JPEG_QUALITY)
        bytes_preview = svc._encode_jpeg(frame, quality=svc.JPEG_QUALITY)

        assert bytes_ai is not None
        assert bytes_preview is not None
        assert len(bytes_ai) < len(bytes_preview)

    def test_encoded_jpeg_validity(self, test_sorting_service):
        """Encoded JPEG bytes must be decodable by OpenCV without distortion."""
        svc = test_sorting_service
        frame = np.full((360, 480, 3), (50, 100, 150), dtype=np.uint8)

        jpeg_bytes = svc._encode_jpeg(frame, quality=svc.AI_JPEG_QUALITY)
        assert jpeg_bytes is not None

        decoded = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        assert decoded is not None
        assert decoded.shape == frame.shape


# ===========================================================================
# PHASE 4: AI HTTP Communication Optimization Tests
# ===========================================================================

class TestPhase4HTTPCommunicationOptimization:
    @pytest.mark.asyncio
    async def test_httpx_client_persistent_and_pooled(self):
        """Client must be instantiated once with pooling limits and reused."""
        svc = CloudRunService(endpoint=DEFAULT_CLOUD_RUN_ENDPOINT)
        assert svc._client is not None
        assert isinstance(svc._client, httpx.AsyncClient)

        client_ref = svc._client

        # Mock post and verify same client is used across multiple classifications
        mock_resp = httpx.Response(
            status_code=200,
            json={"classification": "RECYCLABLE", "confidence": 0.95, "item_name": "Can"},
            request=httpx.Request("POST", DEFAULT_CLOUD_RUN_ENDPOINT),
        )

        with patch.object(svc._client, "post", new=AsyncMock(return_value=mock_resp)):
            res1 = await svc.classify_waste(b"fake_jpeg_1")
            res2 = await svc.classify_waste(b"fake_jpeg_2")

            assert svc._client is client_ref  # Same persistent client
            assert res1.category == "glass_metal"
            assert res2.category == "glass_metal"

        await svc.close()
        assert svc._client is None

    @pytest.mark.asyncio
    async def test_httpx_timeout_configuration(self):
        """Request timeout must respect configured timeout values."""
        svc = CloudRunService(timeout=8.0)
        assert svc._client.timeout.read == 8.0
        assert svc._client.timeout.connect == 5.0
        await svc.close()

    @pytest.mark.asyncio
    async def test_graceful_shutdown_via_sorting_service_stop(self, test_sorting_service):
        """Stopping SortingService must close the AI provider's HTTP client."""
        svc = test_sorting_service
        assert svc.ai._client is not None
        await svc.stop()
        assert svc.ai._client is None
