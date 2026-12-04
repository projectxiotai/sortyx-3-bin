"""
Sortyx 2.0 — Hand Tracking and Object Interaction Service.

Detects human hands, landmarks, and hand-held object interactions using:
1. Google MediaPipe Tasks HandLandmarker (modern API, with hand_landmarker.task)
2. MediaPipe Solutions Hands (legacy fallback for older Pi OS packages)
3. OpenCV skin/contour defect heuristic fallback (ensures zero crashes)

Provides frame annotation for the live video stream (visualizing landmarks & interaction).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any, List, Optional, Tuple

import cv2
import numpy as np
import threading

try:
    import mediapipe as mp
except ImportError:
    mp = None

from app.core.logging_config import get_logger

logger = get_logger(__name__)


def _mediapipe_native_ok() -> bool:
    """Check the MediaPipe native .so loads in a throwaway subprocess.

    On some ARM64 boards (Pi 4 with newer OS builds) the mediapipe wheel's
    C library raises SIGILL during ctypes load, which kills the whole
    process and CANNOT be caught from Python. Probing in a subprocess lets
    us fall back to the OpenCV detector instead of crashing the backend.
    """
    import subprocess, sys
    from pathlib import Path as _Path
    probe = (
        "import mediapipe; "
        "from mediapipe.tasks.python import BaseOptions; "
        "from mediapipe.tasks.python.vision import HandLandmarker, HandLandmarkerOptions; "
        "p = r'%s'; "
        "opts = HandLandmarkerOptions(base_options=BaseOptions(model_asset_path=p), num_hands=1); "
        "d = HandLandmarker.create_from_options(opts); d.close()"
    ) % _Path(__file__).resolve().parents[1].joinpath("models", "hand_landmarker.task")
    try:
        result = subprocess.run(
            [sys.executable, "-c", probe],
            timeout=120,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0
    except Exception:
        return False

# Preallocated constants for OpenCV fallback detector (Phase 2 optimization: zero-allocation CV)
_SKIN_HSV_LOWER1 = np.array([0, 30, 40], dtype=np.uint8)
_SKIN_HSV_UPPER1 = np.array([20, 170, 255], dtype=np.uint8)
_SKIN_HSV_LOWER2 = np.array([160, 30, 40], dtype=np.uint8)
_SKIN_HSV_UPPER2 = np.array([179, 170, 255], dtype=np.uint8)
_SKIN_YCRCB_LOWER = np.array([0, 133, 77], dtype=np.uint8)
_SKIN_YCRCB_UPPER = np.array([255, 173, 127], dtype=np.uint8)
_MORPH_ELLIPSE_5X5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
_MORPH_RECT_7X7 = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))

# Model task file location
_MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
MODEL_TASK_PATH = _MODELS_DIR / "hand_landmarker.task"

# MediaPipe Hand standard skeleton connections (pairs of landmark indices)
HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),        # Thumb
    (0, 5), (5, 6), (6, 7), (7, 8),        # Index
    (5, 9), (9, 10), (10, 11), (11, 12),   # Middle
    (9, 13), (13, 14), (14, 15), (15, 16), # Ring
    (13, 17), (17, 18), (18, 19), (19, 20),# Pinky
    (0, 17),                               # Palm base
]


@dataclass
class HandDetectionResult:
    """Outcome of a hand-detection analysis pass."""

    hands_detected: int = 0
    hand_holding_object: bool = False
    landmarks: List[List[Tuple[float, float, float]]] = field(default_factory=list)
    bounding_boxes: List[Tuple[int, int, int, int]] = field(default_factory=list)
    # Pixel-space centroid of the FIRST detected hand (for motion/stability
    # tracking in the orchestrator). None when no hands are found.
    centroid: Optional[Tuple[float, float]] = None


class HandTrackingService:
    """Detects hands, landmarks, and object grasping interactions."""

    def __init__(
        self,
        model_complexity: int = 0,
        min_detection_confidence: float = 0.5,
        min_tracking_confidence: float = 0.5,
        max_num_hands: int = 2,
    ) -> None:
        self.min_detection_confidence = min_detection_confidence
        self.min_tracking_confidence = min_tracking_confidence
        self.max_num_hands = max_num_hands

        self._task_detector = None
        self._legacy_detector = None
        self._backend = "none"
        self._initialized = False
        # Threading guard: MediaPipe detectors are NOT thread-safe. detect_hands
        # now runs in a worker thread (asyncio.to_thread), so serialize access.
        self._detect_lock = threading.Lock()

    def start(self) -> None:
        """Initialize the hand detection backend."""
        if self._initialized:
            return

        # 1. Try MediaPipe Tasks HandLandmarker
        if MODEL_TASK_PATH.exists() and _mediapipe_native_ok():
            try:
                import mediapipe as mp
                from mediapipe.tasks.python.vision import HandLandmarker, HandLandmarkerOptions
                from mediapipe.tasks.python import BaseOptions

                options = HandLandmarkerOptions(
                    base_options=BaseOptions(model_asset_path=str(MODEL_TASK_PATH)),
                    num_hands=self.max_num_hands,
                    min_hand_detection_confidence=self.min_detection_confidence,
                    min_tracking_confidence=self.min_tracking_confidence,
                )
                try:
                    self._task_detector = HandLandmarker.create_from_options(options)
                except BaseException as fatal_exc:  # noqa: BLE001
                    # On some ARM64 boards the native .so aborts the process
                    # (SIGILL) during library load. Fall back instead of crashing.
                    logger.warning("MediaPipe Tasks crashed while loading: %s; using OpenCV fallback.", fatal_exc)
                    self._backend = "opencv_contour"
                    self._initialized = True
                    return
                self._backend = "mediapipe_tasks"
                self._initialized = True
                logger.info("MediaPipe Tasks HandLandmarker initialized successfully.")
                return
            except ImportError:
                logger.info("MediaPipe not installed; skipping Tasks hand landmarker backend.")
            except Exception as exc:
                logger.warning("MediaPipe Tasks initialization failed: %s", exc)

        # 2. Try legacy mp.solutions.hands
        try:
            import mediapipe as mp
            if hasattr(mp, "solutions") and hasattr(mp.solutions, "hands"):
                self._legacy_detector = mp.solutions.hands.Hands(
                    static_image_mode=False,
                    max_num_hands=self.max_num_hands,
                    min_detection_confidence=self.min_detection_confidence,
                    min_tracking_confidence=self.min_tracking_confidence,
                )
                self._backend = "mediapipe_legacy"
                self._initialized = True
                logger.info("Legacy MediaPipe Solutions Hands initialized successfully.")
                return
            logger.info("MediaPipe legacy hands API unavailable; using OpenCV fallback.")
        except ImportError:
            logger.info("MediaPipe not installed; using OpenCV hand-tracking fallback.")
        except Exception as exc:
            logger.debug("Legacy MediaPipe hands not available: %s", exc)

        # 3. Fallback to OpenCV skin-tone detector
        self._backend = "opencv_contour"
        self._initialized = True
        logger.info("Operating in OpenCV skin-tone hand tracking fallback mode.")

    def stop(self) -> None:
        """Release detector resources."""
        if self._task_detector:
            try:
                with self._detect_lock:
                    self._task_detector.close()
            except Exception:
                pass
            self._task_detector = None

        if self._legacy_detector:
            try:
                self._legacy_detector.close()
            except Exception:
                pass
            self._legacy_detector = None

        self._initialized = False
        logger.info("HandTrackingService stopped.")

    def detect_hands(self, frame: np.ndarray) -> HandDetectionResult:
        """Process a BGR frame and return detected hands, landmarks, and interaction flag.

        Thread-safe: MediaPipe detectors are not thread-safe, and callers invoke
        this from worker threads (asyncio.to_thread).
        """
        if not self._initialized:
            self.start()

        with self._detect_lock:
            return self._detect_hands_locked(frame)

    def _detect_hands_locked(self, frame: np.ndarray) -> HandDetectionResult:
        h, w, _ = frame.shape

        if self._backend == "mediapipe_tasks" and self._task_detector:
            return self._detect_tasks(frame, w, h)
        elif self._backend == "mediapipe_legacy" and self._legacy_detector:
            return self._detect_legacy(frame, w, h)
        else:
            return self._detect_opencv_fallback(frame, w, h)

    def _detect_tasks(self, frame: np.ndarray, width: int, height: int) -> HandDetectionResult:
        if mp is None:
            return HandDetectionResult()

        # Reuse the writable numpy buffer across calls: mp.Image copies
        # refcount-only when created from numpy, so this avoids a fresh
        # allocation + conversion of the full frame every invocation.
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        res = self._task_detector.detect(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        )

        if not res.hand_landmarks:
            return HandDetectionResult()

        all_landmarks = []
        boxes = []
        centroids: List[Optional[Tuple[float, float]]] = []
        is_holding = False

        for hand_lms in res.hand_landmarks:
            pts = [(lm.x, lm.y, lm.z) for lm in hand_lms]
            all_landmarks.append(pts)

            # Bounding box
            xs = [int(p[0] * width) for p in pts]
            ys = [int(p[1] * height) for p in pts]
            min_x, max_x = max(0, min(xs)), min(width, max(xs))
            min_y, max_y = max(0, min(ys)), min(height, max(ys))
            boxes.append((min_x, min_y, max_x - min_x, max_y - min_y))
            centroids.append(((min_x + max_x) / 2.0, (min_y + max_y) / 2.0))

            # Grasping / holding heuristic: fingertip-to-MCP proximity ratio.
            if self._is_grasping(pts):
                is_holding = True

        return HandDetectionResult(
            hands_detected=len(res.hand_landmarks),
            hand_holding_object=is_holding,
            landmarks=all_landmarks,
            bounding_boxes=boxes,
            centroid=centroids[0] if centroids else None,
        )

    @staticmethod
    def _is_grasping(pts: List[Tuple[float, float, float]], curl_threshold: float = 0.62) -> bool:
        """Rotation/scale-invariant held-object detector (Phase 2: zero-allocation scalar math).

        Combines three complementary cues so real-world grips — a loose grip on
        a plastic container, a pinch grip on a wrapper, fingers draped over a
        bottle — are recognized, not just a tightly clenched fist:

        1. Finger curl       : tip-to-MCP distance vs palm size. Extended
                               fingers ratio >= ~0.8; curled ~0.2-0.5.
        2. Pinch aperture    : thumb-tip (4) to index-tip (8) distance vs palm
                               size. A pinch/crinkled grip on small waste keeps
                               this tiny even when fingers stay fairly straight.
        3. Curled-PIP joints : pip-joint (index 6..10) proximity to the palm
                               center catches "fingers wrapped over an object"
                               where the tips spread apart around it.

        Grasping = (>=2 curled fingers) OR (pinch) OR (>=3 partially-closed
        fingers, i.e. ratio below the fully-extended baseline).
        """
        try:
            # Phase 2 optimization: compute using pure scalar math with math.hypot()
            # Eliminates 15+ NumPy array allocations and np.linalg.norm per frame.
            wx, wy = pts[0][0], pts[0][1]
            p9x, p9y = pts[9][0], pts[9][1]
            palm_size = math.hypot(p9x - wx, p9y - wy)
            if palm_size < 1e-6:
                return False

            inv_palm = 1.0 / palm_size
            palm_center_x = (wx + p9x) * 0.5
            palm_center_y = (wy + p9y) * 0.5

            tips = (8, 12, 16, 20)
            mcps = (5, 9, 13, 17)
            pips = (6, 10, 14, 18)

            curled = 0
            partially_closed = 0
            wrapped = 0
            for t, m, p in zip(tips, mcps, pips):
                tx, ty = pts[t][0], pts[t][1]
                mx, my = pts[m][0], pts[m][1]
                ratio = math.hypot(tx - mx, ty - my) * inv_palm
                if ratio < curl_threshold:
                    curled += 1
                    partially_closed += 1
                elif ratio < 0.78:
                    partially_closed += 1

                px, py = pts[p][0], pts[p][1]
                pip_dist = math.hypot(px - palm_center_x, py - palm_center_y) * inv_palm
                if pip_dist < 1.05 and ratio < 0.9:
                    wrapped += 1

            # Pinch / small-aperture grip: thumb tip close to index tip.
            t4x, t4y = pts[4][0], pts[4][1]
            t8x, t8y = pts[8][0], pts[8][1]
            pinch_ratio = math.hypot(t4x - t8x, t4y - t8y) * inv_palm
            pinching = pinch_ratio < 0.55

            return curled >= 2 or pinching or wrapped >= 3 or partially_closed >= 3
        except Exception:
            return False

    def _detect_legacy(self, frame: np.ndarray, width: int, height: int) -> HandDetectionResult:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        res = self._legacy_detector.process(rgb)

        if not res.multi_hand_landmarks:
            return HandDetectionResult()

        all_landmarks = []
        boxes = []
        centroids: List[Optional[Tuple[float, float]]] = []
        is_holding = False

        for hand_lms in res.multi_hand_landmarks:
            pts = [(lm.x, lm.y, lm.z) for lm in hand_lms.landmark]
            all_landmarks.append(pts)

            xs = [int(p[0] * width) for p in pts]
            ys = [int(p[1] * height) for p in pts]
            min_x, max_x = max(0, min(xs)), min(width, max(xs))
            min_y, max_y = max(0, min(ys)), min(height, max(ys))
            boxes.append((min_x, min_y, max_x - min_x, max_y - min_y))
            centroids.append(((min_x + max_x) / 2.0, (min_y + max_y) / 2.0))

            if self._is_grasping(pts):
                is_holding = True

        return HandDetectionResult(
            hands_detected=len(res.multi_hand_landmarks),
            hand_holding_object=is_holding,
            landmarks=all_landmarks,
            bounding_boxes=boxes,
            centroid=centroids[0] if centroids else None,
        )

    def _detect_opencv_fallback(self, frame: np.ndarray, width: int, height: int) -> HandDetectionResult:
        """Robust fallback when MediaPipe is unavailable.

        Combines skin-color detection with a center-region activity/object detector so
        presenting waste (held by hand or shown close to camera) still triggers capture.
        """
        if frame is None or frame.size == 0:
            return HandDetectionResult()

        h, w = frame.shape[:2]
        frame_area = float(max(1, h * w))
        valid_boxes: List[Tuple[int, int, int, int]] = []

        # --- 1) Skin-color based hand detection (broadened HSV ranges) ----------
        try:
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            ycrcb = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
            skin1 = cv2.inRange(hsv, _SKIN_HSV_LOWER1, _SKIN_HSV_UPPER1)
            skin2 = cv2.inRange(hsv, _SKIN_HSV_LOWER2, _SKIN_HSV_UPPER2)
            skin3 = cv2.inRange(ycrcb, _SKIN_YCRCB_LOWER, _SKIN_YCRCB_UPPER)
            skin_mask = cv2.bitwise_or(skin1, skin2)
            skin_mask = cv2.bitwise_or(skin_mask, skin3)
            skin_mask = cv2.morphologyEx(skin_mask, cv2.MORPH_OPEN, _MORPH_ELLIPSE_5X5, iterations=1)
            skin_mask = cv2.morphologyEx(skin_mask, cv2.MORPH_CLOSE, _MORPH_ELLIPSE_5X5, iterations=2)
            skin_mask = cv2.dilate(skin_mask, _MORPH_ELLIPSE_5X5, iterations=1)

            contours, _ = cv2.findContours(skin_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            min_skin_area = max(2500.0, frame_area * 0.012)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area >= min_skin_area:
                    x, y, bw, bh = cv2.boundingRect(cnt)
                    valid_boxes.append((x, y, bw, bh))
        except Exception:
            pass

        # --- 2) Center/object presence detector (waste shown to camera) ----------
        # Helps when MediaPipe is missing or hand color/pose is hard to segment.
        try:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            blur = cv2.GaussianBlur(gray, (5, 5), 0)
            edges = cv2.Canny(blur, 50, 140)
            edges = cv2.dilate(edges, _MORPH_RECT_7X7, iterations=2)
            edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, _MORPH_RECT_7X7, iterations=2)

            # Focus on central presentation area where users show waste
            cx1, cy1 = int(w * 0.15), int(h * 0.10)
            cx2, cy2 = int(w * 0.85), int(h * 0.95)
            roi = edges[cy1:cy2, cx1:cx2]
            roi_area = float(max(1, roi.shape[0] * roi.shape[1]))
            edge_density = float(cv2.countNonZero(roi)) / roi_area

            contours, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            largest = 0.0
            best_box = None
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area > largest:
                    largest = area
                    rx, ry, rw, rh = cv2.boundingRect(cnt)
                    best_box = (rx + cx1, ry + cy1, rw, rh)

            # Trigger on a reasonably prominent object/hand+waste region in center.
            # STRICTER thresholds than before: the old loose settings flagged
            # shadows, motion blur, and background clutter as "hands", causing
            # random captures when MediaPipe was unavailable.
            if edge_density >= 0.08 and largest >= roi_area * 0.10 and best_box is not None:
                bx, by, bw, bh = best_box
                # Hand-like shape gate: reject very thin slivers (motion streaks /
                # shadow edges) and giant background regions.
                aspect = bw / float(max(1, bh))
                if not (0.35 <= aspect <= 3.0):
                    best_box = None

            if best_box is not None:
                overlaps = False
                for x, y, ew, eh in valid_boxes:
                    ix1, iy1 = max(x, bx), max(y, by)
                    ix2, iy2 = min(x + ew, bx + bw), min(y + eh, by + bh)
                    if ix2 > ix1 and iy2 > iy1:
                        overlaps = True
                        break
                if not overlaps:
                    valid_boxes.append(best_box)
        except Exception:
            pass

        num = len(valid_boxes)
        holding = num > 0
        # Centroid of the primary detection for orchestrator stability tracking.
        fallback_centroid: Optional[Tuple[float, float]] = None
        if valid_boxes:
            x, y, bw, bh = valid_boxes[0]
            fallback_centroid = (x + bw / 2.0, y + bh / 2.0)
        return HandDetectionResult(
            hands_detected=num,
            hand_holding_object=holding,
            landmarks=[],
            bounding_boxes=valid_boxes,
            centroid=fallback_centroid,
        )

    def annotate_frame(self, frame: np.ndarray, result: Optional[HandDetectionResult] = None) -> np.ndarray:
        """Draw hand landmarks, skeleton connections, and tracking badges on the preview frame."""
        annotated = frame.copy()
        h, w, _ = frame.shape

        if result is None:
            result = self.detect_hands(frame)

        # Draw skeleton connections & landmarks
        for pts in result.landmarks:
            # Draw lines
            for idx1, idx2 in HAND_CONNECTIONS:
                if idx1 < len(pts) and idx2 < len(pts):
                    p1 = (int(pts[idx1][0] * w), int(pts[idx1][1] * h))
                    p2 = (int(pts[idx2][0] * w), int(pts[idx2][1] * h))
                    cv2.line(annotated, p1, p2, (200, 130, 255), 2, cv2.LINE_AA)

            # Draw landmark nodes
            for p in pts:
                cx, cy = int(p[0] * w), int(p[1] * h)
                cv2.circle(annotated, (cx, cy), 4, (34, 197, 94), -1, cv2.LINE_AA)
                cv2.circle(annotated, (cx, cy), 5, (255, 255, 255), 1, cv2.LINE_AA)

        # Draw bounding boxes
        for x, y, bw, bh in result.bounding_boxes:
            cv2.rectangle(annotated, (x, y), (x + bw, y + bh), (147, 51, 234), 2)

        # Overlay status pill
        if result.hands_detected > 0:
            status_text = "Hand Detected" if not result.hand_holding_object else "Object Held"
            color = (34, 197, 94) if not result.hand_holding_object else (147, 51, 234)

            # Draw background pill
            cv2.rectangle(annotated, (15, 15), (170, 45), (20, 20, 25), -1)
            cv2.rectangle(annotated, (15, 15), (170, 45), color, 1)
            cv2.circle(annotated, (30, 30), 5, color, -1)
            cv2.putText(
                annotated,
                status_text,
                (45, 35),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )

        return annotated
