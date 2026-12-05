"""
Sortyx 2.0 — Sorting Orchestrator Service.

Coordinates camera capture, MediaPipe hand tracking, Gemini AI classification,
backend validation, PCA9685 servo actuation, and Supabase event synchronization.
Guarantees:
- Images are strictly temporary memory buffers, NEVER written to disk or logs.
- Servos never activate without backend validation and safety checks.
- Unsent events are queued in memory during network disconnections.
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from app.core.logging_config import get_logger
from app.core.exceptions import (
    AIProviderError,
    AIQuotaExceededError,
    CloudRunAPIError,
    CloudRunQuotaExceededError,
    CloudRunTimeoutError,
)
from app.models.enums import (
    BinId,
    ClassificationStatus,
    SortingStatus,
    SystemState,
)
from app.schemas.classification import ClassificationResult
from app.schemas.websocket import BinStatusUpdate, QuotaUpdate, ErrorMessage, StateUpdate
from app.api.websocket import ws_manager
from app.utils.time_utils import get_utc_now
from app.services.camera_service import CameraService
from app.services.classification_service import ClassificationService
from app.services.base_ai_service import BaseAIService
from app.services.hand_tracking_service import HandTrackingService, HandDetectionResult
from app.services.servo_service import ServoService
from app.services.supabase_service import SupabaseService
from app.services.ultrasonic_service import UltrasonicService
from app.services.weight_service import WeightService
from app.state_machine.machine import SortingStateMachine

logger = get_logger(__name__)


class SortingService:
    """Central coordinator for the Sortyx automated segregation cycle.

    Drives the full sorting pipeline as a state machine loop:

        IDLE ──(hand seen)──> CAMERA_ACTIVE ──(stable hand)──> IMAGE_CAPTURE
              ──> CLASSIFYING ──> CLASSIFICATION_RESULT ──> SERVO_OPENING
              ──> AWAITING_DEPOSIT ──> LID_CLOSING ──> IDLE

    Hazardous / manual-review items branch to MANUAL_REVIEW and return to IDLE
    without ever actuating a servo.

    Design notes:
    - State transitions are dispatched via a handler table (``_state_handlers``),
      so each state's behavior lives in one ``_step_*`` method (Open/Closed
      principle: adding a state means adding a method + one table entry).
    - Dependencies are injected through the constructor (dependency inversion),
      which keeps every collaborator mockable in tests.
    - Blocking work (MediaPipe inference, JPEG encoding, GPIO reads) is pushed
      to worker threads via ``asyncio.to_thread`` so the event loop and the
      WebSocket broadcast path stay responsive on the Pi.
    """

    # --- Hand interaction stabilization (~2s end-to-end target) -------------
    REQUIRED_CLEAR_FRAMES: int = 4                  # Consecutive no-hand frames to unlatch (~130ms)
    HAND_LOST_RETURN_IDLE_FRAMES: int = 75          # ~2.5s of no hands -> screensaver resumes
    CAPTURE_AFTER_SECONDS: float = 0.8              # Stable-hand duration before capture
    CAPTURE_AFTER_FRAMES: int = 12                  # ... or stable frames
    # NOTE: the old CAPTURE_MAX_WAIT_SECONDS hard cap ("take a picture after
    # 1.5s no matter what") was REMOVED — it was the main cause of random
    # captures. Capture now only happens when the hand is genuinely stable.

    # --- Spatial stability (anti-random-capture) -----------------------------
    STABLE_MAX_MOVEMENT_PX: float = 40.0            # Max centroid jump between frames to count as "stable"
    STABLE_MIN_HAND_WIDTH_PX: float = 30.0          # Ignore tiny/far-away detections (noise)
    MOTION_LOOKBACK_FRAMES: int = 3                 # Re-verify last N frames were stable before capture
    CLASSIFICATION_COOLDOWN_SECONDS: float = 3.0    # Min seconds between AI requests

    # --- Deposit weighing ---------------------------------------------------
    DEPOSIT_WEIGHT_SAMPLES: int = 10
    WEIGHT_SETTLE_SECONDS: float = 0.5

    # --- Performance (Raspberry Pi CPU savers) ------------------------------
    TRACKING_MAX_WIDTH: int = 480                   # MediaPipe runs on a downscaled frame
    IDLE_DETECT_INTERVAL_S: float = 0.15            # Base idle-mode throttle
    IDLE_QUIESCENT_INTERVAL_S: float = 0.35         # Relaxed idle polling when scene is still
    IDLE_ACTIVE_INTERVAL_S: float = 0.12            # Fast idle polling when motion is detected

    # --- AI Classification Image Settings (Phase 3 optimization) -----------
    AI_JPEG_QUALITY: int = 75                        # JPEG quality for AI classification payload
    AI_MAX_DIMENSION: int = 720                      # Max dimension for AI classification crop

    # --- Stale Detection Guard (Phase 1 optimization) ----------------------
    VERIFY_MAX_AGE_S: float = 0.20                   # Max age of tracking detection before re-verify
    VERIFY_CROP_SIZE: int = 320                      # Cropped sub-region for lightweight re-verify

    # --- Timings ------------------------------------------------------------
    LOOP_TICK_S: float = 0.05
    LIVE_BIN_BROADCAST_INTERVAL_S: float = 1.0
    PERIODIC_SYNC_INTERVAL: float = 15.0
    UI_PROPAGATION_PAUSE_S: float = 0.2
    RESULT_DISPLAY_S: float = 2.0
    MANUAL_REVIEW_DISPLAY_S: float = 4.0
    ERROR_BACKOFF_S: float = 2.0
    SIM_DEPOSIT_WINDOW_S: float = 5.0
    MIN_DEPOSIT_INSTRUCTION_WAIT_S: float = 2.8
    DEPOSIT_POLL_ATTEMPTS: int = 48
    DEPOSIT_POLL_INTERVAL_S: float = 0.25
    DEPOSIT_MIN_WEIGHT_DELTA_G: float = 3.0

    JPEG_QUALITY: int = 90

    def __init__(
        self,
        camera: CameraService,
        hand_tracker: HandTrackingService,
        gemini: Optional[BaseAIService] = None,
        classifier: Optional[ClassificationService] = None,
        servos: Optional[ServoService] = None,
        ultrasonic: Optional[UltrasonicService] = None,
        supabase: Optional[SupabaseService] = None,
        state_machine: Optional[SortingStateMachine] = None,
        ai_service: Optional[BaseAIService] = None,
        weight: Optional[WeightService] = None,
    ) -> None:
        self.camera = camera
        self.weight = weight
        self.hand_tracker = hand_tracker
        self.ai: BaseAIService = ai_service or gemini
        self.gemini = self.ai  # Backward-compatible alias for existing tests and methods
        self.classifier = classifier
        self.servos = servos
        self.ultrasonic = ultrasonic
        self.supabase = supabase
        self.sm = state_machine

        self._running = False
        self._loop_task: Optional[asyncio.Task] = None
        self._current_event_id: Optional[str] = None

        # Stability & Debounce Tracking
        self._stable_hand_frames_count: int = 0
        self._no_hand_frames_count: int = 0
        self._interaction_latched: bool = False
        self._last_idle_detect_time: float = 0.0
        self._idle_prev_gray: Optional[np.ndarray] = None
        self._idle_motion_detected: bool = False
        self._last_classification_time: float = 0.0

        # Spatial stability: recent centroid positions (pixel-space, normalized
        # against the tracking scale) and box sizes, used to reject moving or
        # flickering hands before capture.
        self._recent_centroids: List[Tuple[float, float]] = []
        self._recent_box_sizes: List[float] = []

        # WebSocket broadcast deduplication (Phase 4 optimization)
        self._last_broadcast_stats: Optional[Tuple[int, int, int, int]] = None
        self._last_broadcast_bins: Dict[str, Tuple[float, Optional[float], str, bool]] = {}

        # Hand stability timing
        self._hand_entered_timestamp: Optional[float] = None

        # End-to-end latency profiling
        self._cycle_start_time: float = 0.0
        self._stability_duration: float = 0.0
        self._ai_latency: float = 0.0

        # Frozen frame in-memory cache
        self._frozen_frame_bytes: Optional[bytes] = None
        self._frozen_frame_b64: Optional[str] = None
        self._reposition_message: Optional[str] = None

        # Periodic sensor & database sync tracking
        self._last_periodic_sync: float = 0.0
        self._last_live_bin_broadcast: float = 0.0

        # State -> handler dispatch table (replaces the long if/elif chain)
        self._state_handlers: Dict[SystemState, Callable[[], Any]] = {
            SystemState.IDLE: self._step_idle,
            SystemState.CAMERA_ACTIVE: self._step_camera_active,
            SystemState.IMAGE_CAPTURE: self._step_image_capture,
            SystemState.CLASSIFYING: self._step_classifying,
            SystemState.CLASSIFICATION_RESULT: self._step_classification_result,
            SystemState.SERVO_OPENING: self._step_servo_opening,
            SystemState.AWAITING_DEPOSIT: self._step_awaiting_deposit,
            SystemState.LID_CLOSING: self._step_lid_closing,
            SystemState.MANUAL_REVIEW: self._step_manual_review,
        }

    @property
    def frozen_frame_bytes(self) -> Optional[bytes]:
        """Current frozen in-memory JPEG frame."""
        return self._frozen_frame_bytes

    @property
    def frozen_frame_b64(self) -> Optional[str]:
        """Current frozen frame as base64 data URL."""
        return self._frozen_frame_b64

    @property
    def reposition_message(self) -> Optional[str]:
        """Advisory guidance when waste item is not positioned well."""
        return self._reposition_message

    # ------------------------------------------------------------------
    # Lifecycle: start/stop the orchestrator loop
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start camera, hand tracker, and background workflow monitoring loop."""
        if self._running:
            return
        self._running = True
        self.camera.start()
        try:
            self.hand_tracker.start()
        except Exception as exc:
            logger.warning("Hand tracker start deferred or unavailable: %s", exc)

        self._loop_task = asyncio.create_task(self._workflow_loop())
        logger.info("SortingService orchestration loop started.")

    async def stop(self) -> None:
        """Gracefully stop background loop, camera, hand tracker, and close all servos."""
        self._running = False
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
        if self.sm:
            self.sm.stop()
        if self.servos:
            await self.servos.close_all_bins()
        if self.camera:
            self.camera.stop()
        if self.hand_tracker:
            self.hand_tracker.stop()
        if self.ai and hasattr(self.ai, "close"):
            try:
                await self.ai.close()
            except Exception:
                pass
        logger.info("SortingService orchestration loop stopped.")

    async def _workflow_loop(self) -> None:
        """Continuous state machine execution loop."""
        while self._running:
            try:
                handler = self._state_handlers.get(self.sm.current_state)
                if handler:
                    await handler()
                elif self.sm.current_state == SystemState.ERROR:
                    await asyncio.sleep(1.0)

                await self._maybe_broadcast_bin_updates()
                await self._maybe_periodic_sync()
                await asyncio.sleep(self.LOOP_TICK_S)  # Yield CPU to event loop
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Exception in sorting workflow loop: %s", exc)
                await self.sm.transition_to(SystemState.ERROR, error_message=str(exc))
                await asyncio.sleep(self.ERROR_BACKOFF_S)

    async def _maybe_broadcast_bin_updates(self) -> None:
        """Push cached ultrasonic fill updates over WebSocket as soon as readings change."""
        if not isinstance(self.ultrasonic, UltrasonicService):
            return
        now = time.time()
        if now - self._last_live_bin_broadcast < self.LIVE_BIN_BROADCAST_INTERVAL_S:
            return
        self._last_live_bin_broadcast = now

        for bin_id in (BinId.GLASS_METAL, BinId.RECYCLABLE, BinId.NON_RECYCLABLE):
            fill, dist, status = self.ultrasonic.get_bin_fill_status(bin_id)
            if dist is None and bin_id.value not in self._last_broadcast_bins:
                continue
            await self._emit_bin_status_if_needed(
                bin_id=bin_id,
                dist=dist,
                fill=fill,
                status=status,
                deduplicate=True,
            )

    async def _maybe_periodic_sync(self) -> None:
        """Run background synchronization at fixed intervals."""
        now = time.time()
        if now - self._last_periodic_sync >= self.PERIODIC_SYNC_INTERVAL:
            self._last_periodic_sync = now
            await self._periodic_sync()

    # ------------------------------------------------------------------
    # Shared encoding / state-reset helpers
    # ------------------------------------------------------------------

    def _encode_jpeg(self, frame: np.ndarray, quality: Optional[int] = None) -> Optional[bytes]:
        """Encode a frame to JPEG in memory (never touches disk)."""
        q = self.JPEG_QUALITY if quality is None else int(quality)
        success, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, q])
        if not success:
            logger.error("Failed to encode JPEG in memory.")
            return None
        return buffer.tobytes()

    def _hand_region_in_full_frame(
        self,
        frame: np.ndarray,
        detection: Optional[HandDetectionResult],
        tracking_width: int = 0,
        tracking_height: int = 0,
    ) -> Optional[Tuple[int, int, int, int]]:
        """Map a tracking detection's bounding boxes onto full-resolution coords.

        Returns the union of all scaled boxes as ``(x1, y1, x2, y2)`` clamped to
        the full-res frame, or ``None`` when there are no boxes. Shared by
        _crop_for_classification and _begin_capture so the tracking-dimension
        scaling math lives in exactly one place.
        """
        if detection is None or not detection.bounding_boxes:
            return None

        h, w = frame.shape[:2]

        # Phase 2: Use pre-computed tracking dimensions when available,
        # fall back to computing them only if not provided.
        if tracking_width > 0 and tracking_height > 0:
            tw, th = tracking_width, tracking_height
        else:
            if w <= self.TRACKING_MAX_WIDTH:
                tw, th = w, h
            else:
                scale = self.TRACKING_MAX_WIDTH / w
                tw = self.TRACKING_MAX_WIDTH
                th = int(h * scale)

        sx = w / float(max(1, tw))
        sy = h / float(max(1, th))

        xs1: List[int] = []
        ys1: List[int] = []
        xs2: List[int] = []
        ys2: List[int] = []
        for (bx, by, bw, bh) in detection.bounding_boxes:
            x1 = int(max(0, bx) * sx)
            y1 = int(max(0, by) * sy)
            x2 = int(min(tw, bx + bw) * sx)
            y2 = int(min(th, by + bh) * sy)
            xs1.append(x1)
            ys1.append(y1)
            xs2.append(min(w, x2))
            ys2.append(min(h, y2))
        return min(xs1), min(ys1), max(xs2), max(ys2)

    def _crop_for_classification(
        self,
        frame: np.ndarray,
        detection: Optional[HandDetectionResult],
        tracking_width: int = 0,
        tracking_height: int = 0,
    ) -> np.ndarray:
        """Crop around the detected hand/object region to improve accuracy and reduce latency.

        Phase 2 optimization: accepts pre-computed tracking dimensions to avoid
        redundant _downscaled_for_tracking() resize.
        """
        if detection is None:
            return frame

        h, w = frame.shape[:2]

        region = self._hand_region_in_full_frame(frame, detection, tracking_width, tracking_height)
        if region is not None:
            x1, y1, x2, y2 = region
        elif detection.centroid is not None:
            cx = int(detection.centroid[0] * sx)
            cy = int(detection.centroid[1] * sy)
            box = max(220, int(min(w, h) * 0.45))
            x1, y1 = cx - box // 2, cy - box // 2
            x2, y2 = cx + box // 2, cy + box // 2
        else:
            return frame

        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)
        # Padding scaled to the hand box AND capped relative to the frame so a
        # modest hand box can never balloon into a near-full-frame crop that
        # shows mostly background (desk, keyboard) instead of the held item.
        pad_x = int(min(max(80, bw * 0.9), w * 0.30))
        pad_top = int(min(max(60, bh * 0.6), h * 0.25))
        pad_bottom = int(min(max(100, bh * 1.0), h * 0.35))  # include held object below the hand
        x1 = max(0, x1 - pad_x)
        y1 = max(0, y1 - pad_top)
        x2 = min(w, x2 + pad_x)
        y2 = min(h, y2 + pad_bottom)

        # Ensure crop is large enough to be useful
        if (x2 - x1) < 160 or (y2 - y1) < 160:
            return frame

        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return frame

        # Downscale oversized crops for faster upload/inference while preserving detail
        # Phase 3: Use configurable AI_MAX_DIMENSION instead of hardcoded 768
        ch, cw = crop.shape[:2]
        max_dim = self.AI_MAX_DIMENSION
        if max(ch, cw) > max_dim:
            scale = max_dim / float(max(ch, cw))
            new_w = max(1, int(cw * scale))
            new_h = max(1, int(ch * scale))
            crop = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        return crop

    def _store_frozen_frame(self, jpeg_bytes: bytes) -> str:
        """Cache frozen frame bytes and return its base64 data URL."""
        b64_str = "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode("utf-8")
        self._frozen_frame_bytes = jpeg_bytes
        self._frozen_frame_b64 = b64_str
        return b64_str

    def _reset_interaction_state(self) -> None:
        """Clear all per-cycle transient state before returning to IDLE."""
        self.sm.reset_context()
        self._current_event_id = None
        self._stable_hand_frames_count = 0
        self._interaction_latched = False
        self._frozen_frame_bytes = None
        self._frozen_frame_b64 = None
        self._hand_entered_timestamp = None
        self._reposition_message = None
        self._idle_prev_gray = None
        self._recent_centroids = []
        self._recent_box_sizes = []

    def _broadcast_daily_stats(self, stats) -> Dict[str, Any]:
        """Build the daily-stats WS payload (camelCase for the frontend + snake_case extras)."""
        return {
            "type": "daily_stats",
            "payload": {
                "totalItems": stats.total_items,
                "glassMetal": stats.glass_metal_count,
                "recyclable": stats.recyclable_count,
                "nonRecyclable": stats.non_recyclable_count,
                "total_items": stats.total_items,
                "glass_metal_count": stats.glass_metal_count,
                "recyclable_count": stats.recyclable_count,
                "non_recyclable_count": stats.non_recyclable_count,
            },
            "timestamp": get_utc_now().isoformat(),
        }

    def _downscaled_for_tracking(self, frame: np.ndarray) -> np.ndarray:
        """Downscale a frame for MediaPipe hand tracking (CPU saver on the Pi).

        Landmarks are returned normalized (0..1), so a smaller frame yields the
        same results with far less compute. The FULL-RESOLUTION frame is still
        captured for the AI classification snapshot.
        """
        if not isinstance(frame, np.ndarray) or frame.ndim < 2:
            return frame
        h, w = frame.shape[:2]
        if w <= self.TRACKING_MAX_WIDTH:
            return frame
        scale = self.TRACKING_MAX_WIDTH / w
        return cv2.resize(
            frame,
            (self.TRACKING_MAX_WIDTH, int(h * scale)),
            interpolation=cv2.INTER_LINEAR,
        )

    # Tracking runs on a 480-wide frame; MediaPipe's palm detector needs a
    # reasonably bright, contrast-normalized input to be reliable in indoor
    # lighting. CLAHE (local contrast boost) measurably raises the detection
    # rate on the Pi's C920 in dim rooms without measurable CPU cost.
    def _prepare_tracking_frame(self, frame: np.ndarray) -> np.ndarray:
        """Downscale + contrast-normalize a frame for MediaPipe hand tracking."""
        small = self._downscaled_for_tracking(frame)
        if not isinstance(small, np.ndarray) or small.ndim < 3:
            return small
        try:
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if float(gray.std()) < 45.0:  # flat / dim image: boost local contrast
                clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                enhanced = clahe.apply(gray)
                small = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)
        except Exception:
            pass
        return small

    # ------------------------------------------------------------------
    # State handlers (one per state; dispatched from _workflow_loop)
    # ------------------------------------------------------------------

    async def _step_idle(self) -> None:
        """IDLE: Check if a person or hand approaches camera view with motion-adaptive cadence.

        Adaptive Idle Strategy (Phase 2):
        - Quiescent scene (no movement): MediaPipe runs at a relaxed cadence (every ~0.35s),
          reducing idle CPU utilization on the Raspberry Pi 5 by >60%.
        - Motion detected (>1% pixel delta): Instantly accelerates to high cadence (every ~0.12s)
          for zero-latency responsiveness.
        - Zero-gesture requirement: Hands entering slowly or remaining stationary are ALWAYS
          detected naturally without any waving, gestures, or threshold gates.
        """
        frame = self.camera.read_frame(copy=False)
        if frame is None:
            return

        now = time.time()
        # Compute lightweight motion score via thumbnail difference (160x90 grayscale)
        motion_ratio = 1.0
        try:
            shape = getattr(frame, "shape", ())
            if len(shape) >= 2:
                h, w = int(shape[0]), int(shape[1])
                small_w = 160
                small_h = max(1, int(160 * h / max(1, w)))
                small_gray = cv2.cvtColor(
                    cv2.resize(frame, (small_w, small_h), interpolation=cv2.INTER_LINEAR),
                    cv2.COLOR_BGR2GRAY,
                )
                if self._idle_prev_gray is not None and self._idle_prev_gray.shape == small_gray.shape:
                    diff = cv2.absdiff(small_gray, self._idle_prev_gray)
                    motion_ratio = float(np.count_nonzero(diff > 20)) / float(diff.size)
                self._idle_prev_gray = small_gray
        except Exception:
            motion_ratio = 1.0

        is_motion = motion_ratio >= 0.01
        self._idle_motion_detected = is_motion
        interval = self.IDLE_ACTIVE_INTERVAL_S if is_motion else self.IDLE_QUIESCENT_INTERVAL_S

        if now - self._last_idle_detect_time < interval:
            return
        self._last_idle_detect_time = now

        # Run inference off the event loop: MediaPipe takes ~30-50ms per frame
        # on the Pi, and blocking the loop inline stalls WebSocket broadcasts,
        # the MJPEG stream, and every other coroutine (perceived app-wide lag).
        detection: HandDetectionResult = await asyncio.to_thread(
            self.hand_tracker.detect_hands,
            self._prepare_tracking_frame(frame),
        )
        if detection.hands_detected > 0:
            logger.info("Hand detected in idle mode (%d hands). Waking up to CAMERA_ACTIVE.", detection.hands_detected)
            self._idle_prev_gray = None
            self._set_camera_idle(False)
            await self.sm.transition_to(SystemState.PERSON_DETECTED)
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)

    def _set_camera_idle(self, idle: bool) -> None:
        """Ask the camera backend to throttle polling when idle (CPU saver)."""
        setter = getattr(self.camera, "set_idle_mode", None)
        if callable(setter):
            try:
                setter(idle)
            except Exception:
                pass

    def _record_hand_position(self, detection: HandDetectionResult, frame_width: int, frame_height: int = 0) -> None:
        """Record the hand centroid & box size of this frame for stability checks.

        Centroids are stored normalized to frame dimensions so the comparison is
        resolution-independent (MediaPipe runs on downscaled frames).
        """
        centroid = detection.centroid
        if centroid is None:
            # No centroid available (e.g. landmarks-only backend) — treat as
            # "unknown position": don't poison the history, just keep it.
            return
        if frame_height <= 0:
            # Legacy callers (tests) pass width only — keep old behavior.
            frame_height = int(frame_width * 9 / 16)
        norm_cx = centroid[0] / float(max(1, frame_width))
        norm_cy = centroid[1] / float(max(1, frame_height))
        self._recent_centroids.append((norm_cx, norm_cy))
        if len(self._recent_centroids) > self.MOTION_LOOKBACK_FRAMES:
            self._recent_centroids.pop(0)

        if detection.bounding_boxes:
            x, y, bw, bh = detection.bounding_boxes[0]
            self._recent_box_sizes.append(float(bw))
            if len(self._recent_box_sizes) > self.MOTION_LOOKBACK_FRAMES:
                self._recent_box_sizes.pop(0)

    def _hand_is_spatially_stable(self, frame_width: int, frame_height: int = 0) -> bool:
        """True when recent hand positions show minimal movement (a 'held pose').

        Requires MOTION_LOOKBACK_FRAMES consecutive centroid samples, each
        consecutive pair within STABLE_MAX_MOVEMENT_PX of each other.
        """
        if len(self._recent_centroids) < self.MOTION_LOOKBACK_FRAMES:
            return False
        if frame_height <= 0:
            frame_height = int(frame_width * 9 / 16)
        # Movement tolerance is normalized per-axis against the matching frame
        # dimension so horizontal and vertical jitter weigh the same.
        max_dx = self.STABLE_MAX_MOVEMENT_PX / float(max(1, frame_width))
        max_dy = self.STABLE_MAX_MOVEMENT_PX / float(max(1, frame_height))
        pts = self._recent_centroids[-self.MOTION_LOOKBACK_FRAMES:]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if abs(x2 - x1) > max_dx or abs(y2 - y1) > max_dy:
                return False
        return True

    def _hand_is_prominent(self, detection: HandDetectionResult, frame_width: int) -> bool:
        """Reject tiny/far detections that are usually sensor noise."""
        if not detection.bounding_boxes:
            return True  # no box info (landmark-only) — don't block
        bw = detection.bounding_boxes[0][2]
        return bw >= self.STABLE_MIN_HAND_WIDTH_PX

    def _is_likely_face_or_self_touch(
        self, detection: HandDetectionResult, track_width: int, track_height: int
    ) -> bool:
        """Heuristic: avoid capturing when a hand is interacting near the face/head region.

        Presenting waste to the kiosk should happen in front of the camera/body,
        not while touching hair/ear/nose/face. Hand tracking can detect hands in
        those cases; cropping around them can send face crops to the classifier.
        """
        if track_height <= 0:
            return False

        if detection.bounding_boxes:
            x, y, bw, bh = detection.bounding_boxes[0]
            cx = x + bw / 2.0
            cy = y + bh / 2.0
            top = float(y)
            box_h = float(bh)
        elif detection.centroid is not None:
            cx, cy = detection.centroid
            top = cy - (0.12 * track_height)
            box_h = 0.24 * track_height
        else:
            return False

        # A hand with a grasped object (fingers curled around the item) is
        # explicitly a presenting hand, not a face touch — always allowed.
        if detection.hand_holding_object:
            return False

        center_y_norm = cy / float(track_height)
        top_norm = max(0.0, top) / float(track_height)

        # Upper-zone self-touch (hair/ear/nose/face) is usually centered high in
        # frame. Presenting waste means the hand + item occupy the middle of the
        # view; only reject when the hand is pressed right against the very top
        # of the frame (where a face would be in a kiosk mounting).
        if center_y_norm < 0.20 and box_h < 0.35 * track_height:
            return True
        # Very high hand region is also likely face/head interaction.
        if top_norm < 0.08 and not detection.hand_holding_object:
            return True
        # Large high region without a held-object cue often indicates face/torso
        # contact.
        if center_y_norm < 0.35 and box_h > 0.55 * track_height:
            return True

        return False

    def _is_capture_ready(
        self,
        elapsed: float,
        now: float,
        detection: Optional[HandDetectionResult] = None,
        frame_width: int = 0,
        frame_height: int = 0,
    ) -> bool:
        """True when the hand has been stable long enough AND is spatially still.

        The previous 1.5s hard-cap was removed: capture no longer fires on a
        hand that is waving around just because time passed.
        """
        stable_enough = (
            elapsed >= self.CAPTURE_AFTER_SECONDS
            or self._stable_hand_frames_count >= self.CAPTURE_AFTER_FRAMES
        )
        cooldown_passed = now - self._last_classification_time >= self.CLASSIFICATION_COOLDOWN_SECONDS
        if not (stable_enough and not self._interaction_latched and cooldown_passed):
            return False

        # Secondary gates: position still + detection prominent enough.
        if detection is not None and frame_width > 0:
            if not self._hand_is_prominent(detection, frame_width):
                self._reposition_message = "Move the item closer to the camera."
                return False
            if not self._hand_is_spatially_stable(frame_width, frame_height):
                self._reposition_message = "Hold the item steady for capture."
                return False
            if frame_height > 0 and self._is_likely_face_or_self_touch(detection, frame_width, frame_height):
                self._reposition_message = "Present the waste item lower and away from your face."
                return False
            self._reposition_message = None
        return True

    async def _announce_quota_standby(self) -> None:
        """Notify clients that classification is paused due to API quota."""
        provider = getattr(self.ai, "provider_name", "AI")
        logger.warning("Classification suppressed: %s API quota is in standby cooldown.", provider)
        self._interaction_latched = True
        status = self.ai.quota_status
        await ws_manager.broadcast(
            QuotaUpdate(
                quota_exceeded=True,
                message=status.get("message", f"{provider} API quota standby"),
                retry_after_seconds=status.get("retry_after_seconds", 0),
            )
        )

    async def _begin_capture(
        self, frame: np.ndarray, elapsed: float,
        detection: Optional[HandDetectionResult] = None,
        tracking_width: int = 0, tracking_height: int = 0,
        detection_timestamp: float = 0.0,
    ) -> None:
        """Latch interaction, freeze a cropped frame in memory, and enter IMAGE_CAPTURE.

        Phase 1 optimization: Instead of running a full-resolution MediaPipe
        inference on the entire 1280×720 frame (60-100ms on Pi), we:
        1. Check if the tracking detection is still fresh (< VERIFY_MAX_AGE_S).
        2. If fresh, perform a lightweight cropped-region re-verify (320×320)
           which is ~4× faster than full-frame inference.
        3. If stale or cropped verify fails, fall back to full-frame verify.
        """
        now = time.time()
        detection_age = now - detection_timestamp if detection_timestamp > 0 else float('inf')

        # Phase 1: Lightweight stale-detection guard.
        # If the tracking detection is recent enough, verify on a small
        # cropped region around the last-known hand position instead of
        # re-running MediaPipe on the entire full-resolution frame.
        verified = False
        if detection is not None and detection_age < self.VERIFY_MAX_AGE_S and detection.bounding_boxes:
            # Extract hand region from full-res frame using scaled bounding box
            h, w = frame.shape[:2]
            bx, by, bw, bh = detection.bounding_boxes[0]
            pad = int(max(bw, bh) * 0.5)

            # Scale the padded tracking-space box through the shared helper by
            # expanding the tracking box in tracking coordinates, then mapping.
            tw = tracking_width if tracking_width > 0 else (self.TRACKING_MAX_WIDTH if w > self.TRACKING_MAX_WIDTH else w)
            th = tracking_height if tracking_height > 0 else int(h * tw / float(max(1, w)))
            sx = w / float(max(1, tw))
            sy = h / float(max(1, th))
            cx1 = max(0, int(max(0, bx - pad) * sx))
            cy1 = max(0, int(max(0, by - pad) * sy))
            cx2 = min(w, int(min(tw, bx + bw + pad) * sx))
            cy2 = min(h, int(min(th, by + bh + pad) * sy))

            if (cx2 - cx1) >= 100 and (cy2 - cy1) >= 100:
                crop_region = frame[cy1:cy2, cx1:cx2]
                # Resize crop to a small fixed size for fast MediaPipe inference
                verify_size = self.VERIFY_CROP_SIZE
                crop_resized = cv2.resize(crop_region, (verify_size, verify_size), interpolation=cv2.INTER_AREA)
                verify_result = await asyncio.to_thread(self.hand_tracker.detect_hands, crop_resized)
                if verify_result.hands_detected > 0:
                    verified = True
                    logger.debug(
                        "Capture verified via cropped-region re-detect (%dx%d crop, %.1fms age).",
                        verify_size, verify_size, detection_age * 1000,
                    )

        # Fallback: full-frame verification if cropped verify was skipped or failed
        if not verified:
            verify = await asyncio.to_thread(self.hand_tracker.detect_hands, frame)
            if verify.hands_detected == 0:
                logger.info(
                    "Capture aborted: no hand visible in the full-resolution frame "
                    "(stale tracking detection). Waiting for a live hand."
                )
                self._stable_hand_frames_count = 0
                self._hand_entered_timestamp = None
                self._recent_centroids.clear()
                self._recent_box_sizes.clear()
                return
            # Use the full-frame detection result if we had no prior detection
            if detection is None:
                detection = verify

        self._interaction_latched = True
        self._last_classification_time = time.time()
        self._cycle_start_time = time.perf_counter()
        self._stability_duration = elapsed

        logger.info(
            "Hand recognized (%.2fs, %d frames). Capturing hand/object region for classification.",
            elapsed,
            self._stable_hand_frames_count,
        )

        raw_frame = frame.copy()
        # Phase 2: Pass tracking dimensions to avoid redundant resize
        classification_frame = self._crop_for_classification(
            raw_frame, detection,
            tracking_width=tracking_width, tracking_height=tracking_height,
        )
        # Phase 3: Use separate AI JPEG quality (lower than preview)
        jpeg_bytes = self._encode_jpeg(classification_frame, quality=self.AI_JPEG_QUALITY)
        if jpeg_bytes is None:
            # Fallback to full frame if crop encoding fails
            jpeg_bytes = self._encode_jpeg(raw_frame, quality=self.AI_JPEG_QUALITY)
            classification_frame = raw_frame
        if jpeg_bytes is None:
            self._interaction_latched = False
            return
        b64_str = self._store_frozen_frame(jpeg_bytes)

        await self.sm.transition_to(
            SystemState.IMAGE_CAPTURE,
            raw_frame=raw_frame,
            jpeg_bytes=jpeg_bytes,
            frozen_image_url=b64_str,
        )

    async def _handle_no_hands(self) -> None:
        """Track consecutive no-hand frames: unlatch, then fall back to IDLE."""
        self._stable_hand_frames_count = 0
        self._hand_entered_timestamp = None
        self._recent_centroids.clear()
        self._recent_box_sizes.clear()
        self._no_hand_frames_count += 1

        if self._no_hand_frames_count >= self.REQUIRED_CLEAR_FRAMES and self._interaction_latched:
            logger.debug("Hand withdrawn from camera frame. Unlatching interaction.")
            self._interaction_latched = False

        # Coach the user while they are in CAMERA_ACTIVE with no visible hand:
        # a silent timeout looks like "the machine is broken". Typical cause is
        # the item being held BELOW the camera's field of view (face-only view).
        if self._no_hand_frames_count >= self.REQUIRED_CLEAR_FRAMES:
            guidance = (
                "Show the item to the camera — raise your hand with the waste "
                "into view of the lens."
            )
            if self._reposition_message != guidance:
                self._reposition_message = guidance
                await ws_manager.broadcast(
                    StateUpdate(
                        state=self.sm.current_state,
                        context={"reposition_message": guidance},
                    )
                )

        if self._no_hand_frames_count >= self.HAND_LOST_RETURN_IDLE_FRAMES:
            logger.info("No hands detected in CAMERA_ACTIVE for 2.5s. Returning to IDLE mode.")
            self._no_hand_frames_count = 0
            self._reposition_message = None
            self._set_camera_idle(True)
            await self.sm.transition_to(SystemState.IDLE)

    async def _step_camera_active(self) -> None:
        """CAMERA_ACTIVE: Track hand recognition and capture within 2 seconds."""
        # Phase 3: copy=False provides safe read-only reference for tracking
        frame = self.camera.read_frame(copy=False)
        if frame is None:
            await asyncio.sleep(self.LOOP_TICK_S)
            return

        # Off-load downscaling, CLAHE contrast boost, and MediaPipe inference to a
        # worker thread so the asyncio loop (WebSocket, MJPEG, UART) stays responsive.
        shape = getattr(frame, "shape", ())
        frame_h, frame_w = (int(shape[0]), int(shape[1])) if len(shape) >= 2 else (720, 1280)
        scale = min(1.0, self.TRACKING_MAX_WIDTH / max(1, frame_w))
        track_w = int(frame_w * scale) if frame_w > self.TRACKING_MAX_WIDTH else frame_w
        track_h = int(frame_h * scale) if frame_w > self.TRACKING_MAX_WIDTH else frame_h
        detection_ts = time.time()  # Phase 1: timestamp for stale-detection guard

        def _detect_off_thread() -> HandDetectionResult:
            return self.hand_tracker.detect_hands(self._prepare_tracking_frame(frame))

        detection: HandDetectionResult = await asyncio.to_thread(_detect_off_thread)

        if detection.hands_detected == 0:
            await self._handle_no_hands()
            return

        self._no_hand_frames_count = 0
        now = time.time()

        # Hand is back in view — clear any "show the item" coaching banner.
        if self._reposition_message:
            self._reposition_message = None
        # Spatial stability tracking: record where the hand is this frame.
        self._record_hand_position(detection, track_w, track_h)

        # Avoid capturing face/self-touch interactions (hair, ear, nose, etc.).
        if self._is_likely_face_or_self_touch(detection, track_w, track_h):
            self._stable_hand_frames_count = 0
            self._hand_entered_timestamp = None
            self._reposition_message = "Present the waste item lower and away from your face."
            return

        # A wildly-moving hand resets the "stable frames" counter: this is what
        # stops wave-by interactions from turning into captures.
        if not self._hand_is_spatially_stable(track_w, track_h):
            self._stable_hand_frames_count = 1
            self._hand_entered_timestamp = now
            return

        if not self._hand_is_prominent(detection, track_w):
            # Too small / far away to be a deliberate interaction.
            self._stable_hand_frames_count = 0
            return

        if self._hand_entered_timestamp is None:
            self._hand_entered_timestamp = now
            self._stable_hand_frames_count = 1
            return

        self._stable_hand_frames_count += 1
        elapsed = now - self._hand_entered_timestamp

        if not self._is_capture_ready(elapsed, now, detection, track_w, track_h):
            return

        if self.ai.is_quota_exceeded():
            await self._announce_quota_standby()
            return

        await self._begin_capture(
            frame, elapsed, detection,
            tracking_width=track_w, tracking_height=track_h,
            detection_timestamp=detection_ts,
        )

    async def _step_image_capture(self) -> None:
        """IMAGE_CAPTURE: Freeze frame buffer, then immediately proceed to CLASSIFYING."""
        raw_frame = self.sm.context.pop("raw_frame", None)
        jpeg_bytes = self.sm.context.get("jpeg_bytes") or self._frozen_frame_bytes

        if not jpeg_bytes and raw_frame is not None:
            jpeg_bytes = self._encode_jpeg(raw_frame)
            if jpeg_bytes:
                self._store_frozen_frame(jpeg_bytes)

        b64_str = self.sm.context.get("frozen_image_url") or self._frozen_frame_b64
        if not jpeg_bytes:
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return

        # Immediate transition for ~2s fast detection pipeline
        await asyncio.sleep(0.01)
        await self.sm.transition_to(
            SystemState.CLASSIFYING,
            jpeg_bytes=jpeg_bytes,
            frozen_image_url=b64_str,
        )

    async def _handle_quota_exceeded(self, q_err) -> None:
        """Record quota cooldown on the AI provider and notify clients."""
        provider = getattr(self.ai, "provider_name", "AI")
        logger.warning("%s Quota Exceeded during classification: %s", provider, q_err)
        self.ai.mark_quota_exceeded(
            retry_after_seconds=q_err.retry_delay_seconds,
            message=str(q_err),
        )
        await ws_manager.broadcast(
            QuotaUpdate(
                quota_exceeded=True,
                message=str(q_err),
                retry_after_seconds=int(q_err.retry_delay_seconds),
            )
        )
        await ws_manager.broadcast(
            ErrorMessage(
                error_code="AI_QUOTA_EXCEEDED",
                message=str(q_err),
                recoverable=True,
            )
        )

    def _clear_frozen_frame(self) -> None:
        """Clear buffered frozen preview bytes and URL from memory and state context."""
        self._frozen_frame_bytes = None
        self._frozen_frame_b64 = None
        self.sm.context.pop("frozen_image_url", None)

    @staticmethod
    def _is_classification_timeout(exc: BaseException) -> bool:
        """Return True when a classification exception represents a request/gateway timeout."""
        if isinstance(exc, (CloudRunTimeoutError, asyncio.TimeoutError, TimeoutError)):
            return True
        msg = str(exc).lower()
        return any(token in msg for token in ("timed out", "timeout", "http 504"))

    async def _handle_classification_error(
        self,
        exc: BaseException,
        error_code: str,
        suppress_on_timeout: bool = False,
    ) -> None:
        """Log, notify clients, and reset interaction state after a classification failure."""
        provider = getattr(self.ai, "provider_name", "AI")
        self._interaction_latched = False  # Allow retry after cooldown
        self._clear_frozen_frame()
        if suppress_on_timeout and self._is_classification_timeout(exc):
            logger.warning("%s classification timed out (suppressed from frontend): %s", provider, exc)
            return
        if suppress_on_timeout:
            logger.error("%s classification failed: %s", provider, exc)
            message = str(exc)
        else:
            logger.error("Unexpected error during classification: %s", exc)
            message = "Unexpected classification error. Please try again."
        await ws_manager.broadcast(
            ErrorMessage(error_code=error_code, message=message, recoverable=True)
        )

    async def _handle_rejected_result(self, result: ClassificationResult) -> None:
        """Audit-log a rejected classification (does NOT count towards completed stats)."""
        logger.info("Classification rejected (low confidence or unsupported).")
        await self.supabase.create_sorting_event(
            waste_name=result.waste_name,
            category=result.category,
            confidence=result.confidence,
            classification_status=ClassificationStatus.REJECTED,
            sorting_status=SortingStatus.FAILED,
            decision_reason=result.decision_reason or "Confidence below threshold",
            ai=result.ai,
        )
        self._frozen_frame_bytes = None
        self._frozen_frame_b64 = None
        self.sm.context.pop("frozen_image_url", None)

    async def _step_classifying(self) -> None:
        """CLASSIFYING: Send temporary bytes to the configured AI provider and validate."""
        jpeg_bytes = self.sm.context.get("jpeg_bytes")
        if not jpeg_bytes:
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return

        t_ai_start = time.perf_counter()
        try:
            ai_response = await self.ai.classify_waste(jpeg_bytes)
            self._ai_latency = time.perf_counter() - t_ai_start
            logger.info("AI classification response received in %.2fs", self._ai_latency)
        except (CloudRunQuotaExceededError, AIQuotaExceededError) as q_err:
            await self._handle_quota_exceeded(q_err)
            self._clear_frozen_frame()
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return
        except (CloudRunAPIError, AIProviderError, asyncio.TimeoutError, TimeoutError) as g_err:
            await self._handle_classification_error(
                g_err, error_code="AI_CLASSIFICATION_FAILED", suppress_on_timeout=True,
            )
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return
        except Exception as exc:
            await self._handle_classification_error(exc, error_code="AI_CLASSIFICATION_ERROR")
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return
        finally:
            # Discard temporary image bytes immediately (never persisted to disk or DB)
            self.sm.context.pop("jpeg_bytes", None)

        if not ai_response:
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return

        result: ClassificationResult = self.classifier.validate_classification(ai_response)

        # Humans are not waste - skip the cycle entirely instead of surfacing
        # a "Person detected" manual-review alert to the user.
        if result.decision_reason.startswith("Human detected"):
            logger.info("AI saw a human/body, not an item. Skipping cycle (no alert, no servo).")
            self._interaction_latched = False
            self._frozen_frame_bytes = None
            self._frozen_frame_b64 = None
            self.sm.context.pop("frozen_image_url", None)
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return

        if result.is_hazardous or result.requires_manual_review:
            logger.warning("Item flagged for manual review/hazardous: %s", result.waste_name)
            await self.sm.transition_to(
                SystemState.MANUAL_REVIEW,
                classification_result=result,
                frozen_image_url=self._frozen_frame_b64,
            )
            return

        if result.classification_status == ClassificationStatus.REJECTED or not result.bin_id:
            await self._handle_rejected_result(result)
            await self.sm.transition_to(SystemState.CAMERA_ACTIVE)
            return

        # Valid result -> Proceed to display result
        await self.sm.transition_to(
            SystemState.CLASSIFICATION_RESULT,
            classification_result=result,
            frozen_image_url=self._frozen_frame_b64,
        )

    async def _step_classification_result(self) -> None:
        """CLASSIFICATION_RESULT: Briefly show result on UI, then open servo."""
        result: Optional[ClassificationResult] = self.sm.context.get("classification_result")
        if not result or not result.bin_id:
            await self.sm.transition_to(SystemState.IDLE)
            return

        # Create record in Supabase
        event_id = await self.supabase.create_sorting_event(
            waste_name=result.waste_name,
            category=result.category,
            confidence=result.confidence,
            classification_status=ClassificationStatus.CLASSIFIED,
            sorting_status=SortingStatus.BIN_OPENING,
            decision_reason=result.decision_reason,
            ai=result.ai,
        )
        self._current_event_id = event_id

        # Profile end-to-end segregation pipeline latency (~2s target)
        total_pipeline_time = time.perf_counter() - self._cycle_start_time if self._cycle_start_time > 0 else 0.0
        logger.info(
            "⚡ Fast Detection Cycle Complete: %.2fs total (stability: %.2fs, AI response: %.2fs) -> opening bin '%s'",
            total_pipeline_time,
            self._stability_duration,
            self._ai_latency,
            result.bin_id.value,
        )

        # Brief pause to allow UI WebSocket state propagation before commanding servo
        await asyncio.sleep(self.UI_PROPAGATION_PAUSE_S)
        await self.sm.transition_to(
            SystemState.SERVO_OPENING,
            target_bin=result.bin_id,
            frozen_image_url=self._frozen_frame_b64,
        )

    async def _step_servo_opening(self) -> None:
        """SERVO_OPENING: Actuate servo for target bin."""
        target_bin: Optional[BinId] = self.sm.context.get("target_bin")
        if not target_bin:
            await self.sm.transition_to(SystemState.IDLE)
            return

        # Read baseline distance and load before drop
        if getattr(self.ultrasonic, "simulation_mode", True):
            baseline_dist = self.ultrasonic.read_distance(target_bin)
        else:
            baseline_dist = await asyncio.to_thread(self.ultrasonic.read_distance, target_bin)
        self.sm.context["baseline_distance"] = baseline_dist
        self.sm.context["weight_before_g"] = await self._read_bin_weight(target_bin)

        # Actuate servo
        opened = await self.servos.open_bin(target_bin)
        if opened:
            if self._current_event_id:
                await self.supabase.update_sorting_event_status(
                    self._current_event_id,
                    SortingStatus.AWAITING_DEPOSIT,
                )
            await self.sm.transition_to(
                SystemState.AWAITING_DEPOSIT,
                frozen_image_url=self._frozen_frame_b64,
            )
        else:
            logger.error("Failed to open servo for bin '%s'.", target_bin.value)
            if self._current_event_id:
                await self.supabase.update_sorting_event_status(
                    self._current_event_id,
                    SortingStatus.FAILED,
                )
            await self.sm.transition_to(
                SystemState.ERROR,
                error_message=f"Servo failed to open for {target_bin.value}",
                frozen_image_url=self._frozen_frame_b64,
            )

    async def _sleep(self, seconds: float) -> None:
        """Instance-level sleep helper (allows deterministic test patching without affecting state machine timers)."""
        await asyncio.sleep(seconds)

    async def _step_awaiting_deposit(self) -> None:
        """AWAITING_DEPOSIT: Wait for deposit confirmation or timeout."""
        target_bin: Optional[BinId] = self.sm.context.get("target_bin")
        baseline_dist: Optional[float] = self.sm.context.get("baseline_distance")

        if not target_bin:
            await self.sm.transition_to(SystemState.LID_CLOSING, frozen_image_url=self._frozen_frame_b64)
            return

        # Check if ultrasonic sensor is configured for this bin
        cfg = self.ultrasonic._get_bin_config(target_bin) if hasattr(self.ultrasonic, "_get_bin_config") else None
        sensor_active = cfg.is_configured if cfg else False

        confirmed = False
        if not sensor_active or getattr(self.ultrasonic, "simulation_mode", True):
            # Simulation or unconfigured hardware: hold lid open long enough for
            # the deposit voice instruction and a realistic user drop window.
            hold_s = float(self.SIM_DEPOSIT_WINDOW_S)
            if hold_s > 0 and self.servos and hasattr(self.servos, "_get_bin_config"):
                try:
                    cfg_hold = float(self.servos._get_bin_config(target_bin).max_open_duration or 0.0)
                    if cfg_hold > hold_s:
                        hold_s = min(cfg_hold, 15.0)
                except Exception:
                    pass
            await self._sleep(hold_s)
            confirmed = True
        else:
            # Physical hardware: poll ultrasonic + optional calibrated weight
            # across the full deposit window, while waiting at least
            # MIN_DEPOSIT_INSTRUCTION_WAIT_S so the voice prompt never clips.
            elapsed_wait = 0.0
            weight_before = self.sm.context.get("weight_before_g")
            weight_ready = bool(
                self.weight
                and weight_before is not None
                and hasattr(self.weight, "is_calibrated")
                and self.weight.is_calibrated(target_bin)
            )
            for _ in range(self.DEPOSIT_POLL_ATTEMPTS):
                await self._sleep(self.DEPOSIT_POLL_INTERVAL_S)
                elapsed_wait += self.DEPOSIT_POLL_INTERVAL_S

                is_confirmed, reason = await asyncio.to_thread(
                    self.ultrasonic.attempt_deposit_confirmation,
                    target_bin,
                    baseline_dist,
                )
                if is_confirmed:
                    confirmed = True
                    logger.info("Deposit confirmed for '%s': %s", target_bin.value, reason)
                    break

                if weight_ready:
                    current_weight = await self._read_bin_weight(target_bin)
                    if current_weight is not None and (current_weight - float(weight_before)) >= self.DEPOSIT_MIN_WEIGHT_DELTA_G:
                        confirmed = True
                        logger.info(
                            "Deposit confirmed for '%s' via weight delta (+%.1fg).",
                            target_bin.value,
                            current_weight - float(weight_before),
                        )
                        break

            if confirmed and elapsed_wait < self.MIN_DEPOSIT_INSTRUCTION_WAIT_S:
                await self._sleep(self.MIN_DEPOSIT_INSTRUCTION_WAIT_S - elapsed_wait)

            if not confirmed:
                logger.warning(
                    "No deposit detected for '%s' within %.1fs; closing lid as unconfirmed.",
                    target_bin.value,
                    elapsed_wait,
                )

        final_status = SortingStatus.DEPOSIT_CONFIRMED if confirmed else SortingStatus.DEPOSIT_UNCONFIRMED
        if self._current_event_id:
            await self.supabase.update_sorting_event_status(self._current_event_id, final_status)

        await self.sm.transition_to(
            SystemState.LID_CLOSING,
            deposit_confirmed=confirmed,
            deposit_status="confirmed" if confirmed else "unconfirmed",
            frozen_image_url=self._frozen_frame_b64,
        )

    async def _step_lid_closing(self) -> None:
        """LID_CLOSING: Close servo lid and mark event complete."""
        target_bin: Optional[BinId] = self.sm.context.get("target_bin")
        closed_success = False
        if target_bin:
            closed_success = await self.servos.close_bin(target_bin)
            if not closed_success:
                logger.error("Failed to close servo lid for bin '%s'.", target_bin.value)
                if self._current_event_id:
                    await self.supabase.update_sorting_event_status(
                        self._current_event_id,
                        SortingStatus.FAILED,
                    )
                await self.sm.transition_to(
                    SystemState.ERROR,
                    error_message=f"Servo failed to close for {target_bin.value}",
                    frozen_image_url=self._frozen_frame_b64,
                )
                return

        # Trigger full-screen success overlay as soon as the lid closes cleanly
        # so the Thank You message and voiceover appear without DB/sensor lag.
        deposit_confirmed = self.sm.context.get("deposit_confirmed")
        if target_bin and deposit_confirmed is True and closed_success:
            await ws_manager.broadcast_json({
                "type": "sorting_success",
                "payload": {
                    "status": "success",
                    "message": "Waste Sorted Successfully!",
                    "submessage": "Thank you for keeping the environment clean.",
                    "target_bin": target_bin.value,
                    "event_id": self._current_event_id,
                },
                "timestamp": get_utc_now().isoformat(),
            })
        elif target_bin and deposit_confirmed is False and closed_success:
            await ws_manager.broadcast_json({
                "type": "deposit_unconfirmed",
                "payload": {
                    "status": "unconfirmed",
                    "message": "Deposit could not be confirmed.",
                    "target_bin": target_bin.value,
                    "event_id": self._current_event_id,
                },
                "timestamp": get_utc_now().isoformat(),
            })

        weight_after_g: Optional[float] = None
        if target_bin:
            await asyncio.sleep(self.WEIGHT_SETTLE_SECONDS)
            weight_after_g = await self._read_bin_weight(target_bin)

        if self._current_event_id:
            weight_before_g = self.sm.context.get("weight_before_g")
            await self.supabase.record_deposit_weight(self._current_event_id, weight_before_g, weight_after_g)
            if weight_before_g is not None and weight_after_g is not None:
                logger.info(
                    "Deposited weight for '%s': %.1f g (before %.1f g, after %.1f g)",
                    target_bin.value if target_bin else "?",
                    weight_after_g - weight_before_g,
                    weight_before_g,
                    weight_after_g,
                )
            final_sorting_status = (
                SortingStatus.COMPLETED
                if deposit_confirmed is True
                else SortingStatus.DEPOSIT_UNCONFIRMED
            )
            await self.supabase.update_sorting_event_status(
                self._current_event_id,
                final_sorting_status,
            )

        # After closing, measure target bin ultrasonic fill level and sync
        if target_bin:
            await self._broadcast_bin_fill_update(target_bin, weight_after_g=weight_after_g)

        # Broadcast updated today's statistics
        stats = await self.supabase.get_today_stats()
        await ws_manager.broadcast_json(self._broadcast_daily_stats(stats))

        # Display for minimum latch duration while interaction cools down
        await asyncio.sleep(self.RESULT_DISPLAY_S)
        self._reset_interaction_state()
        await self.sm.transition_to(SystemState.IDLE)

    async def _step_manual_review(self) -> None:
        """MANUAL_REVIEW: Log audit event, display warning, and return safely to IDLE."""
        result: Optional[ClassificationResult] = self.sm.context.get("classification_result")
        if result:
            event_id = await self.supabase.create_sorting_event(
                waste_name=result.waste_name,
                category=result.category,
                confidence=result.confidence,
                classification_status=result.classification_status,
                sorting_status=SortingStatus.FAILED,
                decision_reason=result.decision_reason or result.reason,
                ai=result.ai,
                is_hazardous=result.is_hazardous,
            )
            logger.info("Recorded manual review / hazardous audit event: %s", event_id)

        # Show manual review warning on screen for 4 seconds
        await asyncio.sleep(self.MANUAL_REVIEW_DISPLAY_S)
        self._reset_interaction_state()
        await self.sm.transition_to(SystemState.IDLE)

    def _safe_ultrasonic_read_at(self, bin_id: BinId) -> Optional[str]:
        """Return ISO timestamp of latest valid ultrasonic read, guarding non-string mocks."""
        if not self.ultrasonic or not hasattr(self.ultrasonic, "get_last_read_at"):
            return None
        ts = self.ultrasonic.get_last_read_at(bin_id)
        return ts if isinstance(ts, str) else None

    async def _emit_bin_status_if_needed(
        self,
        bin_id: BinId,
        dist: Optional[float],
        fill: float,
        status: Any,
        deduplicate: bool = True,
    ) -> None:
        """Deduplicate and broadcast a BinStatusUpdate WebSocket message."""
        status_val = status.value if hasattr(status, "value") else str(status)
        fill_avail = dist is not None and status_val in ("online", "ok")
        bin_key = bin_id.value
        current_bin_sig = (float(fill), dist, str(status), fill_avail)
        if deduplicate and current_bin_sig == self._last_broadcast_bins.get(bin_key):
            return
        self._last_broadcast_bins[bin_key] = current_bin_sig

        await ws_manager.broadcast(
            BinStatusUpdate(
                bin_id=bin_key,
                bin_number=bin_id.bin_number,
                category=bin_key,
                display_name=bin_id.display_name,
                title=bin_id.full_title,
                fill_percentage=fill,
                fill_available=fill_avail,
                fill_updated_at=self._safe_ultrasonic_read_at(bin_id),
                distance_cm=dist,
                sensor_status=status,
            )
        )

    async def _broadcast_bin_fill_update(
        self,
        bin_id: BinId,
        weight_after_g: Optional[float] = None,
        deduplicate: bool = False,
    ) -> None:
        """Read ultrasonic fill status, sync DB, and broadcast BinStatusUpdate safely."""
        dist = await asyncio.to_thread(self.ultrasonic.read_distance, bin_id)
        fill = self.ultrasonic.calculate_fill_percentage(bin_id, dist)
        status = self.ultrasonic.get_sensor_status(bin_id)

        weight_g = weight_after_g
        if weight_g is None and self.weight and hasattr(self.weight, "get_bin_weight_summary"):
            summary = self.weight.get_bin_weight_summary(bin_id)
            if isinstance(summary, dict):
                weight_g = summary.get("weight_g")

        await self.supabase.record_sensor_reading(
            category=bin_id.value,
            distance_cm=dist,
            fill_percentage=fill,
            sensor_status=status,
            weight_g=weight_g,
        )

        await self._emit_bin_status_if_needed(
            bin_id=bin_id,
            dist=dist,
            fill=fill,
            status=status,
            deduplicate=deduplicate,
        )

    async def _read_bin_weight(self, bin_id: BinId) -> Optional[float]:
        """Averaged load-cell reading in grams, or None if unavailable or uncalibrated."""
        if not self.weight:
            return None
        try:
            return await self.weight.read_weight_async(bin_id, samples=self.DEPOSIT_WEIGHT_SAMPLES)
        except Exception as exc:
            logger.warning("Load cell read failed for '%s': %s", bin_id.value, exc)
            return None

    async def _periodic_sync(self) -> None:
        """Periodically sync offline database queue and sensor readings."""
        try:
            # 1. Flush offline queue if online
            flushed = await self.supabase.flush_offline_queue()
            if flushed > 0:
                logger.info("Periodic sync: Flushed %d offline database events.", flushed)

            # 2. Synchronize sensor readings for each bin
            await self.supabase.heartbeat()
            for bin_id in (BinId.GLASS_METAL, BinId.RECYCLABLE, BinId.NON_RECYCLABLE):
                await self._broadcast_bin_fill_update(bin_id, deduplicate=True)

            # 3. Synchronize daily stats (Phase 4 optimization: deduplicate if unchanged)
            stats = await self.supabase.get_today_stats()
            stats_sig = (
                int(stats.total_items),
                int(stats.glass_metal_count),
                int(stats.recyclable_count),
                int(stats.non_recyclable_count),
            )
            if stats_sig != self._last_broadcast_stats:
                self._last_broadcast_stats = stats_sig
                await ws_manager.broadcast_json(self._broadcast_daily_stats(stats))
        except Exception as exc:
            logger.debug("Periodic sync non-fatal error: %s", exc)
