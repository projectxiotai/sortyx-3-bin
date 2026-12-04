"""
Sortyx 2.0 — Classification validation service.

This module is the **single authority** that decides whether a Gemini
classification result should trigger a servo activation.  It validates
confidence, category, hazardous flags, and maps the result to a bin.
"""

from __future__ import annotations

import re
from typing import Optional

from app.core.logging_config import get_logger
from app.core.exceptions import ClassificationError
from app.models.enums import (
    WasteCategory,
    ClassificationStatus,
    BinId,
    CATEGORY_TO_BIN,
)
from app.schemas.classification import (
    GeminiClassificationResponse,
    ClassificationResult,
)

logger = get_logger(__name__)

# Humans are not waste. If the AI says the item itself is a person or a human
# body part, it is ignored - it can never be accepted, never routed to a bin,
# and never shown as a "detected item". Whole-word matching (with optional
# plural suffix).
_HUMAN_WORDS = (
    "person", "people", "human", "man", "woman", "men", "women",
    "boy", "girl", "child", "kid", "adult", "face", "forehead", "eyebrow",
    "eye", "nose", "mouth", "lip", "ear", "hair", "hairstyle", "beard",
    "mustache", "moustache", "smile", "skin", "neck", "chin", "cheek", "head",
    "torso", "chest", "arm", "elbow", "shoulder", "leg", "knee", "foot",
    "feet", "toe", "finger", "fingernail", "thumbnail", "thumb", "palm",
    "hand", "knuckle", "wrist", "body", "customer", "user", "student",
    "standing", "sitting",
)
_HUMAN_RES = [
    re.compile(rf"\b{re.escape(w)}(?:s|es)?\b", re.IGNORECASE)
    for w in _HUMAN_WORDS
]

# Real waste items whose names legitimately contain human/body words. Without
# this whitelist, "Hand Sanitizer", "Earbuds", "Eyeglasses" etc. would be
# wrongly rejected as "human detected" and the servo would never open for them.
_HUMAN_WORD_WHITELIST_RES = [
    re.compile(
        r"\b(hand[ -]?(sanitiz|gel|cream|wash|lotion|soap|warm|tool|bag|towel|kerchief)\w*"
        r"|handbag|handheld"
        r"|arm ?bands?|armrest"
        r"|eyeglass(?:es)?|eye ?drops?|eye ?mask|eye ?shadow|eyebrow ?pencil"
        r"|ear ?buds?|ear ?phones?|ear ?plugs?|ear ?muffs?"
        r"|lego(?:s)?|leg ?warmers?"
        r"|toe ?(rings?|socks?|separators?)"
        r"|lips ?(tick|balm)"
        r"|mannequin)\b",
        re.IGNORECASE,
    )
]


# Item names / categories the AI returns when it cannot identify anything
# useful — these always go to manual review instead of a bin.
AMBIGUOUS_ITEM_NAMES = frozenset({
    "", "unknown", "unidentified", "unidentified object", "none",
    "ambiguous", "hand", "human hand", "person", "empty hand",
})
AMBIGUOUS_CATEGORIES = frozenset({
    "unknown", "other", "none", "manual_review", "unidentified",
})


def _looks_like_human(text: str) -> bool:
    """Return True if text refers to a person or human body part, not waste."""
    if not text:
        return False
    if any(rx.search(text) for rx in _HUMAN_WORD_WHITELIST_RES):
        return False
    return any(rx.search(text) for rx in _HUMAN_RES)


class ClassificationService:
    """Validate and enrich raw Gemini classifications.

    Parameters
    ----------
    confidence_threshold:
        Minimum confidence required to accept a classification.
        Defaults to ``0.75`` (75 %).
    """

    def __init__(self, confidence_threshold: float = 0.75) -> None:
        if not 0.0 <= confidence_threshold <= 1.0:
            raise ClassificationError(
                f"Invalid confidence_threshold: {confidence_threshold}"
            )
        self._threshold = confidence_threshold
        logger.info(
            "ClassificationService initialised (threshold=%.0f%%)",
            confidence_threshold * 100,
        )

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _result(
        waste_name: str,
        confidence: float,
        reason: str,
        classification_status: ClassificationStatus,
        decision_reason: str,
        *,
        category: Optional[WasteCategory] = None,
        bin_id: Optional[BinId] = None,
        requires_manual_review: bool = False,
        is_hazardous: bool = False,
    ) -> ClassificationResult:
        """Single construction point so every rejection path stays consistent."""
        return ClassificationResult(
            waste_name=waste_name,
            category=category,
            confidence=confidence,
            reason=reason,
            is_hazardous=is_hazardous,
            requires_manual_review=requires_manual_review,
            classification_status=classification_status,
            bin_id=bin_id,
            decision_reason=decision_reason,
        )

    # -- public API ----------------------------------------------------------

    def validate_classification(
        self, response: GeminiClassificationResponse
    ) -> ClassificationResult:
        """Validate a classifier response; see ``_decide`` for the rules."""
        result = self._decide(response)
        result.ai = response.ai
        return result

    def _decide(
        self, response: GeminiClassificationResponse
    ) -> ClassificationResult:
        """Validate a Gemini response and produce a final result.

        Decision hierarchy (evaluated top-to-bottom; first match wins):

        1. **Hazardous** → ``HAZARDOUS`` status, no servo.
        2. **Manual review requested** → ``MANUAL_REVIEW`` status, no servo.
        3. **Invalid category** → ``REJECTED``, no servo.
        4. **Low confidence** (below threshold) → ``REJECTED``, no servo.
        5. **Accepted** → ``CLASSIFIED`` with bin assignment, servo OK.

        Parameters
        ----------
        response:
            The raw classification from Gemini.

        Returns
        -------
        ClassificationResult
            Enriched result that includes bin assignment and a flag
            indicating whether the servo should activate.
        """
        waste_name = response.waste_name.strip()
        confidence = response.confidence
        reason = response.reason

        logger.info(
            "Validating classification: name=%s, category=%s, confidence=%.2f, "
            "hazardous=%s, manual_review=%s",
            waste_name,
            response.category,
            confidence,
            response.is_hazardous,
            response.requires_manual_review,
        )

        # ---- 1. Hazardous ---------------------------------------------------
        if response.is_hazardous or response.category == "hazardous":
            logger.warning("HAZARDOUS item detected: %s", waste_name)
            return self._result(
                waste_name, confidence, reason,
                ClassificationStatus.HAZARDOUS,
                "Item flagged as hazardous — servo will NOT activate",
                requires_manual_review=True,
                is_hazardous=True,
            )

        # ---- 2. Humans are not waste (highest-priority ignore rule) --------
        # Only reject when the ITEM ITSELF is a human/body part. We intentionally
        # do NOT test `reason` here: when a person is HOLDING an object, the AI
        # legitimately describes "a hand holding a plastic bottle" in its reason,
        # and rejecting on that blocked every deposit and kept the servo closed.
        if _looks_like_human(waste_name):
            logger.info("Human/body detected as item ('%s') -> ignored, not waste", waste_name)
            return self._result(
                waste_name, confidence, reason,
                ClassificationStatus.MANUAL_REVIEW,
                "Human detected - humans are not waste; servo will NOT activate",
                requires_manual_review=True,
            )

        # ---- 3. Manual review or Unknown ------------------------------------
        if (
            response.requires_manual_review
            or response.category is None
            or waste_name.lower() in AMBIGUOUS_ITEM_NAMES
            or response.category in AMBIGUOUS_CATEGORIES
        ):
            logger.info("Manual review requested for: %s", waste_name)
            return self._result(
                waste_name, confidence, reason,
                ClassificationStatus.MANUAL_REVIEW,
                "Manual review required — servo will NOT activate",
                requires_manual_review=True,
            )

        # ---- 4. Category validation -----------------------------------------
        try:
            category = WasteCategory(response.category)
        except (ValueError, KeyError):
            logger.warning("Invalid category '%s' for item: %s", response.category, waste_name)
            return self._result(
                waste_name, confidence, reason,
                ClassificationStatus.MANUAL_REVIEW,
                f"Unknown or unmapped category '{response.category}' requires manual review",
                requires_manual_review=True,
            )

        # ---- 5. Confidence check --------------------------------------------
        if confidence < self._threshold:
            logger.info(
                "Low confidence (%.2f < %.2f) for: %s",
                confidence,
                self._threshold,
                waste_name,
            )
            return self._result(
                waste_name, confidence, reason,
                ClassificationStatus.REJECTED,
                f"Confidence {confidence:.0%} below threshold {self._threshold:.0%}",
                category=category,
            )

        # ---- 6. Accepted ----------------------------------------------------
        bin_id = CATEGORY_TO_BIN[category]
        logger.info(
            "Classification ACCEPTED: %s -> %s (bin=%s, conf=%.0f%%)",
            waste_name,
            category.value,
            bin_id.value,
            confidence * 100,
        )
        return self._result(
            waste_name, confidence, reason,
            ClassificationStatus.CLASSIFIED,
            f"Classified as {category.value} with {confidence:.0%} confidence",
            category=category,
            bin_id=bin_id,
        )
