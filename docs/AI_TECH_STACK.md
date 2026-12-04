# Sortyx 2.0 — AI / ML Technology Stack

This document details every ML model, LLM/SLM component, and AI technology used in
Sortyx 2.0 (the AI-powered smart waste segregation system), including where each one
lives in the codebase and how it works end-to-end.

---

## 1. AI Stack at a Glance

| #   | Technology                                        | Type                                         | Role in Sortyx 2.0                                               | Where                                                                                      |
| --- | ------------------------------------------------- | -------------------------------------------- | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| 1   | Gemini 3 (Vertex AI) via Sortyx Cloud Run         | Multimodal LLM / VLM (vision-language model) | Waste item identification & classification                       | `backend/app/services/cloud_run_service.py`                                                |
| 2   | MediaPipe HandLandmarker (`hand_landmarker.task`) | On-device ML model (hand keypoint CNN)       | Detects hands & hand-held objects to trigger capture             | `backend/app/services/hand_tracking_service.py`, `backend/app/models/hand_landmarker.task` |
| 3   | MediaPipe Solutions Hands (legacy)                | On-device ML model (fallback backend)        | Same as above on older Pi OS packages                            | `backend/app/services/hand_tracking_service.py`                                            |
| 4   | OpenCV skin-tone/contour heuristic                | Classical CV fallback (non-learned)          | Last-resort hand detection if MediaPipe unavailable              | `backend/app/services/hand_tracking_service.py`                                            |
| 5   | Rule-based keyword / safety inference layer       | Deterministic NLP + safety rules             | Validates, overrides, and routes AI verdicts                     | `backend/app/services/cloud_run_service.py`, `classification_service.py`                   |
| 6   | Confidence-gated classification validation        | ML post-processing                           | Decides servo activation vs manual review                        | `backend/app/services/classification_service.py`                                           |
| 7   | OpenCV + NumPy image pipeline                     | CV infrastructure                            | Frame capture, JPEG encode, color conversion, stability analysis | `backend/app/services/camera_service.py`, `sorting_service.py`                             |

---

## 2. Gemini 3 on Vertex AI (via Cloud Run) — Primary Classification LLM

### What it is

The classification "brain" of Sortyx 2.0 is **not** a locally-hosted model. It is the
existing Sortyx Cloud Run microservice, which wraps a **Gemini multimodal LLM deployed on
Google Cloud Vertex AI**. The backend identifies the model in metadata as
`"Cloud Run Gemini 3 (Vertex AI)"`.

- **Default endpoint:** `https://sortyx-classify-5bwsw4lr6q-el.a.run.app/api/three-mgrn-classify`
  (configurable via `CLOUD_RUN_ENDPOINT`, see `backend/app/core/config.py`)
- **Provider:** only `CLOUD_RUN` is supported (`AIProvider.CLOUD_RUN`), selected by
  the factory in `backend/app/services/ai_factory.py`
- **Model class:** multimodal vision-language LLM — it receives a raw JPEG photo and
  returns _natural-language understanding output_: the item name, a category verdict,
  a confidence score, and an explanation.

### How it works (request path)

1. **Frame capture** — the camera service captures a JPEG frame in memory
   (frames are never written to disk).
2. **Base64 encoding** — `CloudRunService._sync_classify()` encodes the JPEG bytes into a
   `data:image/jpeg;base64,...` data URL.
3. **HTTP POST** — a keep-alive `requests.Session` posts the payload:
   ```json
   {
     "image_base64": "data:image/jpeg;base64,...",
     "location": "edge_device",
     "classification_method": "vertex_ai"
   }
   ```
   Timeouts are clamp-capped between 3s and 20s to keep kiosk interactions responsive.
4. **Cloud Run invokes Gemini (Vertex AI)** — the service sends the image to Gemini with an
   instruction to return structured JSON.
5. **Structured JSON response** — the backend parses:
   - `classification` — one of `GLASS-METAL`, `RECYCLABLE`, `NON-RECYCLABLE`
   - `confidence` — float 0.0–1.0
   - `item_name` — human-readable waste name
   - `explanation` — the LLM's reasoning text
   - `bin_color`, `ai_provider`, `timestamp`, `processing_time`

### Why an LLM (VLM) instead of a fixed classifier?

A prompt-driven multimodal LLM gives **zero-shot / open-vocabulary** recognition: it can
identify arbitrary waste items it was never explicitly trained to label (new packaging,
regional items, mixed materials) and explain _why_ it chose a category. That explanation
feeds the deterministic safety/keyword layer described in §5.

### Reliability & quota handling

- **Rate-limit lockout:** on HTTP `429`, the service enters a 60-second cooldown
  (`CloudRunQuotaExceededError`) and exposes a `quota_status` dict to the frontend.
- **Server errors:** HTTP 500/502/503/504 raise `CloudRunAPIError`.
- **Latency:** every call is logged with elapsed time; classification runs off the event
  loop via `asyncio.to_thread`.

---

## 3. MediaPipe Hand Landmarker — On-Device ML Model (SLM-class edge model)

### What it is

Google **MediaPipe Tasks HandLandmarker** running fully on-device (Raspberry Pi / laptop),
using the bundled model asset `backend/app/models/hand_landmarker.task`. This is a compact
single-purpose model — effectively an **SLM-equivalent edge ML model** (a small CNN that
regresses 21 3D hand keypoints per hand) — not a language model.

- Backend priority order (`HandTrackingService.start()`):
  1. `mediapipe.tasks.python.vision.HandLandmarker` with `hand_landmarker.task` (primary)
  2. Legacy `mp.solutions.hands.Hands` (older Pi OS MediaPipe builds)
  3. OpenCV skin-tone + contour-defect heuristic (guaranteed fallback, zero crashes)

### Configuration

| Parameter                  | Default | Meaning                                            |
| -------------------------- | ------- | -------------------------------------------------- |
| `max_num_hands`            | 2       | Hands tracked per frame                            |
| `min_detection_confidence` | 0.5     | Minimum score to accept a new detection            |
| `min_tracking_confidence`  | 0.5     | Minimum score to keep tracking across frames       |
| Tracking frame width       | 480 px  | MediaPipe runs on downscaled frames (Pi CPU saver) |

### How it works

1. Each BGR camera frame is converted to RGB and wrapped in a `mp.Image`.
2. The landmarker returns **21 normalized (x, y, z) landmarks per hand**.
3. The service derives:
   - **Bounding boxes** from landmark extremes (pixel space)
   - **Hand centroid** (used for motion/stability tracking)
   - **`hand_holding_object`** flag — a geometric grasp heuristic: object-like pixels/mass
     near the fingertip/palm region indicate the user is presenting an item.
4. Threading: MediaPipe detectors are **not thread-safe**, so all inference is serialized
   behind a `threading.Lock` and executed via `asyncio.to_thread`.

### Role in the sorting pipeline (stability gating)

`SortingService` uses hand tracking as the _trigger_ for the AI pipeline, with strict
anti-false-capture rules:

| Rule                                | Value             | Purpose                               |
| ----------------------------------- | ----------------- | ------------------------------------- |
| `REQUIRED_CLEAR_FRAMES`             | 4 (~130 ms)       | Consecutive no-hand frames to unlatch |
| `HAND_LOST_RETURN_IDLE_FRAMES`      | 75 (~2.5 s)       | No hands → screensaver/idle           |
| `CAPTURE_AFTER_SECONDS` / `_FRAMES` | 0.8 s / 12 frames | Stable hand required before capture   |
| `STABLE_MAX_MOVEMENT_PX`            | 40 px             | Max centroid jump counted as "stable" |
| `STABLE_MIN_HAND_WIDTH_PX`          | 30 px             | Reject tiny/far detections as noise   |
| `CLASSIFICATION_COOLDOWN_SECONDS`   | 3.0 s             | Minimum spacing between AI calls      |

Only when a hand is _genuinely stable and holding an object_ does the system capture the
frame and call Gemini — this is what prevents random captures of empty scenes or faces.

---

## 4. OpenCV — Classical CV Fallback & Image Infrastructure

- **Fallback hand detection** (`_detect_opencv_fallback`): skin-tone segmentation plus
  contour-defect analysis, used when MediaPipe cannot initialize. Lower accuracy, but
  guarantees the kiosk never crashes.
- **Frame pipeline:** `cv2.cvtColor` (BGR→RGB for MediaPipe), JPEG encoding for the AI
  payload, resize for tracking performance, plus NumPy buffer reuse to avoid per-frame
  allocations.
- **Version pinning:** `opencv-python-headless` only (4.10–6.0) — duplicate OpenCV
  distributions are explicitly avoided; `numpy` is capped to 1.x because MediaPipe 0.10.x
  wheels require it.

---

## 5. Deterministic AI Safety & Validation Layer (post-LLM)

The LLM's verdict is **never blindly trusted**. Two deterministic layers guard it.

### 5a. Response mapping & safety rules — `cloud_run_service.py:map_cloud_run_classification()`

Applied in strict priority order:

1. **Human exclusion (highest priority):** if the AI says the _item_ is a person or body
   part (`person`, `face`, `hand`, … — whole-word regex matching), the frame is ignored.
   Humans are never classified as waste. The `explanation` field is deliberately _not_
   filtered, because "a hand holding a snack wrapper" is a legitimate deposit.
2. **Hazardous detection:** keywords like `chemical`, `syringe`, `mercury`, `biohazard`,
   `pesticide` → `is_hazardous=True`, **no servo ever opens**, item routed to manual review.
3. **Confidence gate:** confidence below threshold (`0.70` mapping default; app-level
   `confidence_threshold = 0.75`) → manual review.
4. **Unknown/unidentified** verdicts → manual review.
5. **E-waste keywords** (`phone`, `battery`, `cable`, …) → manual review.
6. **Category trust:** `GLASS*`/`METAL*` → Bin 1; `NON-RECYCLABLE` → Bin 3; `RECYCLABLE` → Bin 2.
7. **Keyword inference fallback:** material keyword sets (`RECYCLABLE_KEYWORDS`,
   `NON_RECYCLABLE_KEYWORDS`) infer a bin when the verdict is generic.
8. **Final fallback:** indeterminate items → manual review with `category=null`.
   _The system never guesses._

### 5b. Classification validation authority — `classification_service.py`

The **single authority** deciding whether a result may trigger a servo. It adds:

- A **whitelist** for real waste items whose names contain body words
  ("Hand Sanitizer", "Earbuds", "Eyeglasses") so they aren't wrongly rejected as human.
- `AMBIGUOUS_ITEM_NAMES` / `AMBIGUOUS_CATEGORIES` sets ("unknown", "empty hand", …)
  that always force manual review.
- Final `ClassificationResult` with status (`ACCEPTED` / `MANUAL_REVIEW`) and bin mapping
  (`CATEGORY_TO_BIN` from `app/models/enums.py`).

---

## 6. The Full AI Pipeline — How It All Works Together

```text
        ┌────────────────────────────────────────────────────────────┐
        │  STATE MACHINE LOOP (sorting_service.py)                   │
        │  IDLE → CAMERA_ACTIVE → IMAGE_CAPTURE → CLASSIFYING →      │
        │  CLASSIFICATION_RESULT → SERVO_OPENING → AWAITING_DEPOSIT  │
        │  → LID_CLOSING → IDLE      (hazard/low-conf → MANUAL_REVIEW)│
        └────────────────────────────────────────────────────────────┘

 1. IDLE        MediaPipe HandLandmarker watches downscaled frames (480 px).
 2. TRIGGER     Hand + held object detected; centroid stable for 0.8 s / 12 frames.
 3. CAPTURE     Full-resolution JPEG frame grabbed in memory (never on disk).
 4. CLASSIFY    JPEG → Base64 data URL → HTTPS POST → Cloud Run → Gemini 3 (Vertex AI).
 5. VALIDATE    Map + safety layer (human filter, hazard keywords, confidence gate)
                then ClassificationService final verdict.
 6. ACT        Only ACCEPTED verdicts open the matching bin lid via PCA9685 servo:
                  glass_metal      → Bin 1 → Servo channel 0
                  recyclable       → Bin 2 → Servo channel 2
                  non_recyclable   → Bin 3 → Servo channel 4
 7. RECORD      Event persisted to Supabase (offline events queued in memory);
                status broadcast to the kiosk UI over WebSocket.
```

### Hardware sensing complementing the AI

- **HC-SR04 ultrasonic sensors (×3)** — bin fill level (GPIO timing, not ML).
- **HX711 load cells (×3)** — deposit weight confirmation (`DEPOSIT_WEIGHT_SAMPLES = 10`,
  settle 0.5 s), used when calibrated (`weight_rule`).

---

## 7. Privacy & Safety Properties of the AI Design

- **Images are transient:** frames exist only in memory; nothing is written to disk,
  logs, or the database schema.
- **Fail-safe defaults:** any uncertainty (hazard, low confidence, unknown, human,
  e-waste) results in _no actuation_ and manual review.
- **No blind servo activation:** hardware movement requires a validated classification
  result every single time.
- **Rate-limit resilience:** quota lockout with visible retry countdown keeps the kiosk
  usable during API throttling.

---

## 8. Dependency Summary

| Package                          | Version            | AI Role                                             |
| -------------------------------- | ------------------ | --------------------------------------------------- |
| `mediapipe`                      | ≥0.10.14, <0.11.0  | HandLandmarker edge model runtime                   |
| `opencv-python-headless`         | ≥4.10.0.84, <6.0.0 | Frame pipeline, fallback CV                         |
| `numpy`                          | ≥1.26.4, <2.0.0    | Tensor/array ops (1.x required by MediaPipe wheels) |
| `requests`                       | —                  | Cloud Run / Gemini API transport                    |
| `pydantic` / `pydantic-settings` | ≥2.x               | Typed AI request/response validation                |

_(No local LLM inference runtime — the Gemini LLM runs server-side on Vertex AI via the
Cloud Run endpoint; only the small MediaPipe hand model runs on the edge device.)_
