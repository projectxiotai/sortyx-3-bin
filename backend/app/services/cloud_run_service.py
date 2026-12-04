"""
Sortyx 2.0 — Cloud Run AI Classification Provider.

Connects Sortyx 2.0 to the existing Sortyx Cloud Run classification service:
https://sortyx-classify-993328112629.us-central1.run.app/api/classify

Features:
- Persistent httpx.AsyncClient with connection pooling (Phase 4 optimization).
- Converts captured in-memory JPEG frames to Base64 data URLs.
- Never saves images to disk.
- Safe mapping layer translating Cloud Run categories (GLASS-METAL,
  RECYCLABLE, NON-RECYCLABLE) into Sortyx 2.0 categories (glass_metal, recyclable, non_recyclable).
- Strict safety rules: hazardous, low-confidence, or ambiguous items route to
  manual review with null category. Never hardcodes confidence or forces guesses.
- Quota and rate-limit tracking with cooldown lockout on HTTP 429.
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import httpx

from app.core.logging_config import get_logger
from app.core.exceptions import (
    CloudRunAPIError,
    CloudRunQuotaExceededError,
    CloudRunTimeoutError,
    AIProviderError,
    AIQuotaExceededError,
)
from app.schemas.classification import AIResponseMetadata, GeminiClassificationResponse
from app.services.base_ai_service import BaseAIService

logger = get_logger(__name__)

DEFAULT_CLOUD_RUN_ENDPOINT = (
    "https://sortyx-classify-5bwsw4lr6q-el.a.run.app/api/classify"
)

# 0. Humans / body parts are NOT waste - never classify a person as an item.
# Whole-word matching (with optional plural suffix) so compounds such as
# "persons", "two men", "a woman", "human face", "boy" are all covered,
# while unrelated words ("romaine", "mandarin", "chili") are not.
HUMAN_EXCLUSION_PATTERNS = (
    "person", "people", "human", "man", "woman", "men", "women",
    "boy", "girl", "child", "kid", "adult", "face", "forehead", "eyebrow",
    "eye", "nose", "mouth", "lip", "ear", "hair", "hairstyle", "beard",
    "mustache", "moustache", "smile", "skin", "neck", "chin", "cheek", "head",
    "torso", "chest", "arm", "elbow", "shoulder", "leg", "knee", "foot",
    "feet", "toe", "finger", "fingernail", "thumbnail", "thumb", "palm",
    "hand", "knuckle", "wrist", "body", "customer", "user", "student",
    "standing", "sitting",
)

_HUMAN_RE = [
    re.compile(rf"\b{re.escape(p)}(?:s|es)?\b", re.IGNORECASE)
    for p in HUMAN_EXCLUSION_PATTERNS
]


def _looks_like_human(text: str) -> bool:
    """Return True if text refers to a person or human body part, not waste."""
    if not text:
        return False
    return any(rx.search(text) for rx in _HUMAN_RE)


# 1. Truly hazardous chemical & biohazard waste keywords (highest priority safety rule)
HAZARDOUS_KEYWORDS = frozenset({
    "chemical", "poison", "toxic", "syringe", "needle", "mercury",
    "paint", "pesticide", "aerosol", "flammable", "corrosive", "acid",
    "biohazard", "hazardous waste", "medical waste",
})

# 2. Electronics & e-waste keywords (classified as RECYCLABLE per collection policy)
ELECTRONICS_KEYWORDS = frozenset({
    "phone", "mobile", "cellphone", "smartphone", "electronic", "electronics",
    "e-waste", "ewaste", "cable", "charger", "laptop", "tablet", "circuit",
    "remote", "calculator", "headphone", "earphone", "gadget", "keyboard",
    "mouse", "pcb", "battery", "batteries", "wire", "adapter",
})

# 3. Glass & Metal keywords (Bin 1 — Glass/Metal)
GLASS_METAL_KEYWORDS = frozenset({
    "glass", "metal", "metallic", "aluminium", "aluminum", "steel", "stainless",
    "tin", "foil", "copper", "brass", "iron", "can", "cans", "canister",
    "soda can", "beer can", "tin can", "glass bottle", "glass jar", "wine bottle",
    "beer bottle", "mason jar",
})

# 4. Recyclable keywords (Bin 2 — Recyclable: plastics, paper, cardboard)
RECYCLABLE_KEYWORDS = frozenset({
    "plastic", "pet", "hdpe", "pvc", "ldpe", "pp", "polypropylene",
    "paper", "cardboard", "newspaper", "magazine", "carton", "box",
    "bottle", "container", "jug", "jar", "tub", "tray", "cup",
})

# 5. Non-Recyclable keywords (Bin 3 — Non-Recyclable)
NON_RECYCLABLE_KEYWORDS = frozenset({
    "wrapper", "sachet", "packet", "chips", "crisps", "snack", "metallized",
    "thermocol", "styrofoam", "polystyrene", "rubber", "vinyl", "synthetic",
    "pouch", "straw", "cutlery", "film", "bag", "bubble wrap", "laminate",
    "diaper", "sanitary", "tissue", "napkin", "ceramic", "porcelain",
})


def _parse_cloud_run_timestamp(value: Any) -> Optional[datetime]:
    """Parse Cloud Run's timestamp, which is ISO-8601 UTC without an offset."""
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _contains_any_keyword(text: str, keywords: frozenset[str]) -> bool:
    """Check if any keyword appears as a whole word or distinct phrase in text."""
    text_clean = text.lower()
    for kw in keywords:
        if " " in kw:
            if kw in text_clean:
                return True
        else:
            if re.search(rf"\b{re.escape(kw)}\b", text_clean):
                return True
    return False


def map_cloud_run_classification(
    classification: str,
    item_name: str,
    confidence: float,
    explanation: str,
    bin_color: str = "",
    confidence_threshold: float = 0.70,
) -> Tuple[Optional[str], bool, bool]:
    """Map Cloud Run classification response to Sortyx 2.0 categories.

    Categories:
      - 'glass_metal': Bin 1 (Glass/Metal) -> Servo 1
      - 'recyclable': Bin 2 (Recyclable) -> Servo 2
      - 'non_recyclable': Bin 3 (Non-Recyclable) -> Servo 3

    Safety rules:
      - Electronic devices and e-waste classify as RECYCLABLE.
      - Truly hazardous / medical / chemical waste flags is_hazardous=True -> manual review.
      - Low confidence (< threshold) or unknown objects route to manual review.
      - Does not reject unfamiliar objects if Cloud Run provided high-confidence classification.
    """
    cls_clean = (classification or "").strip().upper()
    item_lower = (item_name or "").lower()
    exp_lower = (explanation or "").lower()
    full_text = f"{item_lower} {exp_lower} {cls_clean.lower()}"

    # 1. HUMANS ARE NOT WASTE (highest-priority rule):
    #    Frames capturing the user's face/body must never surface as an item.
    #    NOTE: we deliberately do NOT run the human filter over `explanation` —
    #    when the user HOLDS an item, the explanation legitimately says
    #    "a hand holding a snack wrapper", and filtering on that sent every
    #    hand-held deposit to manual review so the servo never triggered.
    if _looks_like_human(item_lower):
        logger.info("Human/body detected as item ('%s') -> ignored, not waste", item_name)
        return None, False, True

    # 2. Hazardous chemical / medical safety check (next priority safety rule)
    if _contains_any_keyword(full_text, HAZARDOUS_KEYWORDS):
        logger.warning("Hazardous chemical/medical item detected in Cloud Run output: '%s'", item_name)
        return None, True, True

    # 2. Low confidence check
    if confidence < confidence_threshold:
        logger.info(
            "Confidence %.2f below threshold %.2f -> manual review",
            confidence,
            confidence_threshold,
        )
        return None, False, True

    # 3. Unidentified / Unknown check
    if (
        cls_clean in ("UNKNOWN", "OTHER", "UNIDENTIFIED", "")
        or "unknown" in item_lower
        or "could not parse" in exp_lower
        or item_lower in ("unidentified object", "black image", "empty image")
    ):
        logger.info("Unidentified/Unknown item from Cloud Run -> manual review")
        return None, False, True

    # 4. Electronic devices / e-waste are routed to manual review under the
    #    three-way scheme (plastic / metal / non-recyclable).
    if _contains_any_keyword(full_text, ELECTRONICS_KEYWORDS):
        logger.info("Electronic device / e-waste identified ('%s') -> manual review", item_name)
        return None, False, True

    # 5. Trust explicit 3-bin Cloud Run labels first
    if "GLASS" in cls_clean or "METAL" in cls_clean:
        return "glass_metal", False, False

    if _contains_any_keyword(item_lower, GLASS_METAL_KEYWORDS):
        return "glass_metal", False, False

    # 7. Trust Cloud Run's Non-Recyclable / Recyclable verdict
    if (
        "NON-RECYCLABLE" in cls_clean
        or "NON_RECYCLABLE" in cls_clean
        or "NON RECYCLABLE" in cls_clean
    ):
        return "non_recyclable", False, False
    if "RECYCLABLE" in cls_clean:
        return "recyclable", False, False

    # 8. Keyword inference for generic verdicts
    if _contains_any_keyword(full_text, NON_RECYCLABLE_KEYWORDS):
        return "non_recyclable", False, False
    if _contains_any_keyword(full_text, RECYCLABLE_KEYWORDS):
        return "recyclable", False, False

    # 9. Fallback if genuinely indeterminate
    logger.info(
        "Item '%s' material could not be determined reliably -> manual review",
        item_name,
    )
    return None, False, True


class CloudRunService(BaseAIService):
    """Sortyx 2.0 AI Provider interfacing with the existing Sortyx Cloud Run service.

    Phase 4 optimization: Uses httpx.AsyncClient with persistent connection
    pooling instead of requests.Session + asyncio.to_thread. This eliminates
    thread-dispatch overhead and enables native async HTTP with keep-alive.
    """

    def __init__(
        self,
        endpoint: str = DEFAULT_CLOUD_RUN_ENDPOINT,
        timeout: float = 15.0,
        confidence_threshold: float = 0.70,
    ) -> None:
        self._endpoint = endpoint.strip() or DEFAULT_CLOUD_RUN_ENDPOINT
        # Keep kiosk interactions responsive; allow shorter overrides but cap long waits.
        self._timeout = min(20.0, max(3.0, float(timeout)))
        self._confidence_threshold = float(confidence_threshold)
        self._client: Optional[httpx.AsyncClient] = None
        self._last_ai_provider: str = "Cloud Run Gemini 3 (Vertex AI)"

        # Quota and rate-limit tracking
        self._quota_exceeded: bool = False
        self._quota_retry_after: float = 0.0
        self._quota_message: str = ""

        self.initialise()

    # -- BaseAIService contract properties ------------------------------------

    @property
    def provider_name(self) -> str:
        return "CLOUD_RUN"

    @property
    def model_name(self) -> str:
        return self._last_ai_provider

    @property
    def endpoint(self) -> str:
        return self._endpoint

    # -- Lifecycle -----------------------------------------------------------

    def initialise(self) -> None:
        """Create a persistent httpx.AsyncClient with connection pooling.

        Phase 4: Replaces requests.Session. The client is created once and
        reused for all classification requests, maintaining persistent TCP
        connections to Cloud Run for lower latency.
        """
        try:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=5.0,
                    read=self._timeout,
                    write=5.0,
                    pool=5.0,
                ),
                limits=httpx.Limits(
                    max_connections=10,
                    max_keepalive_connections=5,
                    keepalive_expiry=30.0,
                ),
                headers={"Content-Type": "application/json"},
            )
            logger.info(
                "CloudRunService initialised with httpx.AsyncClient "
                "endpoint: %s (read_timeout=%.1fs, pool=5 keepalive)",
                self._endpoint,
                self._timeout,
            )
        except Exception as exc:
            logger.error("Failed to initialise CloudRunService httpx client: %s", exc)
            self._client = None

    async def warmup(self) -> bool:
        """Issue a lightweight connection warm-up to mitigate Cloud Run cold starts."""
        client = self._client
        if client is None:
            self.initialise()
            client = self._client
        if client is None:
            return False
        try:
            # Send a HEAD or lightweight OPTIONS probe to warm up DNS, TLS, and TCP connection pool
            resp = await client.request("OPTIONS", self._endpoint, timeout=3.0)
            logger.info("Cloud Run warm-up probe completed (status=%d)", resp.status_code)
            return True
        except Exception as exc:
            logger.debug("Cloud Run warm-up probe ignored: %s", exc)
            return False

    async def close(self) -> None:
        """Close the httpx client during application shutdown."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
            logger.info("CloudRunService httpx client closed.")

    # -- Quota and rate limit tracking ---------------------------------------

    def is_quota_exceeded(self) -> bool:
        """Check if rate limit cooldown is active."""
        if not self._quota_exceeded:
            return False
        if time.time() >= self._quota_retry_after:
            logger.info("Cloud Run rate-limit cooldown expired. Resuming classification.")
            self._quota_exceeded = False
            return False
        return True

    @property
    def quota_status(self) -> Dict[str, Any]:
        """Return structured quota status dictionary for frontend / monitoring."""
        exceeded = self.is_quota_exceeded()
        remaining_s = max(0, int(self._quota_retry_after - time.time())) if exceeded else 0
        return {
            "quota_exceeded": exceeded,
            "message": self._quota_message if exceeded else "",
            "retry_after_seconds": remaining_s,
        }

    def reset_quota_state(self) -> None:
        """Manually clear rate limit lock."""
        self._quota_exceeded = False
        self._quota_retry_after = 0.0
        self._quota_message = ""

    def mark_quota_exceeded(self, retry_after_seconds: float, message: str) -> None:
        """Record an active quota cooldown (public API used by the orchestrator)."""
        self._quota_exceeded = True
        self._quota_retry_after = time.time() + float(retry_after_seconds)
        self._quota_message = message

    # -- Classification ------------------------------------------------------

    async def classify_waste(self, image_bytes: bytes) -> GeminiClassificationResponse:
        """Asynchronously classify captured in-memory frame bytes via Cloud Run.

        Phase 4: Direct async HTTP via httpx — no asyncio.to_thread needed.
        """
        if self.is_quota_exceeded():
            raise CloudRunQuotaExceededError(
                self._quota_message
                or "Cloud Run API rate limit in effect. Please wait.",
                retry_delay_seconds=max(1.0, self._quota_retry_after - time.time()),
            )

        if not image_bytes:
            raise CloudRunAPIError("Empty image bytes provided for classification")

        # 1. Base64 conversion with data URL prefix (ASCII decode is zero-overhead)
        b64_str = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:image/jpeg;base64,{b64_str}"

        # 2. Build request payload preserving the legacy format
        payload = {
            "image_base64": data_uri,
            "location": "edge_device",
            "classification_method": "vertex_ai",
        }

        # 3. Execute async HTTP POST via persistent httpx client
        client = self._client
        if client is None:
            # Lazy re-init if closed unexpectedly
            self.initialise()
            client = self._client
        if client is None:
            raise CloudRunAPIError("httpx client is not initialised")

        t0 = time.time()

        try:
            resp = await client.post(
                self._endpoint,
                json=payload,
            )
        except httpx.TimeoutException as exc:
            logger.error("Cloud Run request timed out after %.1fs: %s", self._timeout, exc)
            raise CloudRunTimeoutError(f"Cloud Run request timed out after {self._timeout:.1f}s") from exc
        except httpx.ConnectError as exc:
            logger.error("Failed to connect to Cloud Run service at %s: %s", self._endpoint, exc)
            raise CloudRunAPIError(f"Cloud Run connection failed: {exc}") from exc
        except httpx.HTTPError as exc:
            logger.error("Cloud Run request exception: %s", exc)
            raise CloudRunAPIError(f"Cloud Run HTTP request failed: {exc}") from exc

        elapsed = time.time() - t0
        logger.info("Cloud Run response received in %.2fs (status=%d)", elapsed, resp.status_code)

        # 4. Handle HTTP status codes
        if resp.status_code == 429:
            retry_delay = 60.0
            self._quota_exceeded = True
            self._quota_retry_after = time.time() + retry_delay
            self._quota_message = "Cloud Run API rate limit reached. Standing by for 60s."
            raise CloudRunQuotaExceededError(
                self._quota_message,
                retry_delay_seconds=retry_delay,
            )

        if resp.status_code == 504:
            raise CloudRunTimeoutError(
                f"Cloud Run server error (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        if resp.status_code in (500, 502, 503):
            raise CloudRunAPIError(
                f"Cloud Run server error (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        if resp.status_code != 200:
            raise CloudRunAPIError(
                f"Cloud Run returned unexpected HTTP {resp.status_code}: {resp.text[:200]}"
            )

        # 5. Parse JSON
        try:
            data = resp.json()
        except Exception as exc:
            logger.error("Failed to parse JSON from Cloud Run response: %s", exc)
            raise CloudRunAPIError("Malformed JSON response from Cloud Run") from exc

        if not isinstance(data, dict):
            raise CloudRunAPIError("Cloud Run response root is not a JSON object")

        # 6. Extract fields
        raw_classification = str(data.get("classification") or "Unknown")
        raw_confidence = float(data.get("confidence") or 0.0)
        item_name = str(data.get("item_name") or "Unknown Item").strip()
        bin_color = str(data.get("bin_color") or "").strip()
        explanation = str(data.get("explanation") or "").strip()
        ai_provider = str(data.get("ai_provider") or "Vertex AI")
        self._last_ai_provider = ai_provider

        # Diagnostic log: record full raw response metadata without logging image Base64
        logger.info(
            "Cloud Run raw response: status=%d, classification='%s', item_name='%s', "
            "confidence=%.2f, bin_color='%s', explanation='%s', ai_provider='%s'",
            resp.status_code,
            raw_classification,
            item_name,
            raw_confidence,
            bin_color,
            explanation,
            ai_provider,
        )

        # 7. Apply safe mapping layer
        category, is_hazardous, requires_manual_review = map_cloud_run_classification(
            classification=raw_classification,
            item_name=item_name,
            confidence=raw_confidence,
            explanation=explanation,
            bin_color=bin_color,
            confidence_threshold=self._confidence_threshold,
        )

        # On successful response, clear quota flag
        self._quota_exceeded = False

        # 8. Construct standard response for downstream validation
        return GeminiClassificationResponse(
            waste_name=item_name or "Unknown Item",
            category=category,
            confidence=round(max(0.0, min(1.0, raw_confidence)), 4),
            reason=explanation or f"Classified by Cloud Run ({raw_classification})",
            is_hazardous=is_hazardous,
            requires_manual_review=requires_manual_review,
            ai=AIResponseMetadata(
                classification=raw_classification,
                bin_color=bin_color or None,
                explanation=explanation or None,
                ai_provider=ai_provider,
                timestamp=_parse_cloud_run_timestamp(data.get("timestamp")),
                processing_time_s=_to_float(data.get("processing_time")),
            ),
        )

