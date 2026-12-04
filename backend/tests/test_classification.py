"""
Sortyx 2.0 — AI Classification Validation Unit Tests.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.enums import BinId, ClassificationStatus, WasteCategory
from app.schemas.classification import GeminiClassificationResponse, ClassificationResult
from app.services.classification_service import ClassificationService


def test_valid_plastic_classification(
    classification_service: ClassificationService,
    sample_glass_metal_response: GeminiClassificationResponse,
) -> None:
    result = classification_service.validate_classification(sample_glass_metal_response)
    assert result.category == WasteCategory.GLASS_METAL
    assert result.bin_id == BinId.GLASS_METAL
    assert result.classification_status == ClassificationStatus.CLASSIFIED
    assert result.confidence >= 0.75
    assert not result.is_hazardous


def test_valid_metal_classification(
    classification_service: ClassificationService,
    sample_recyclable_response: GeminiClassificationResponse,
) -> None:
    result = classification_service.validate_classification(sample_recyclable_response)
    assert result.category == WasteCategory.RECYCLABLE
    assert result.bin_id == BinId.RECYCLABLE
    assert result.classification_status == ClassificationStatus.CLASSIFIED
    assert not result.is_hazardous


def test_valid_non_recyclable_classification(
    classification_service: ClassificationService,
    sample_non_bio_response: GeminiClassificationResponse,
) -> None:
    result = classification_service.validate_classification(sample_non_bio_response)
    assert result.category == WasteCategory.NON_RECYCLABLE
    assert result.bin_id == BinId.NON_RECYCLABLE
    assert result.classification_status == ClassificationStatus.CLASSIFIED
    assert not result.is_hazardous


def test_low_confidence_rejected(classification_service: ClassificationService) -> None:
    low_conf = GeminiClassificationResponse(
        waste_name="Ambiguous Object",
        category="glass_metal",
        confidence=0.45,  # Below 0.75
        reason="Uncertain image resolution.",
        is_hazardous=False,
        requires_manual_review=False,
    )
    result = classification_service.validate_classification(low_conf)
    assert result.classification_status == ClassificationStatus.REJECTED
    assert result.bin_id is None  # Never assigns a bin on low confidence


def test_hazardous_waste_never_assigned_bin(
    classification_service: ClassificationService,
    sample_hazardous_response: GeminiClassificationResponse,
) -> None:
    result = classification_service.validate_classification(sample_hazardous_response)
    assert result.is_hazardous is True
    assert result.bin_id is None
    assert result.classification_status in (
        ClassificationStatus.HAZARDOUS,
        ClassificationStatus.MANUAL_REVIEW,
    )


def test_manual_review_item_never_assigned_bin(
    classification_service: ClassificationService,
) -> None:
    review_item = GeminiClassificationResponse(
        waste_name="Chemical Bottle",
        category="non_recyclable",
        confidence=0.88,
        reason="Contains liquid residue.",
        is_hazardous=False,
        requires_manual_review=True,
    )
    result = classification_service.validate_classification(review_item)
    assert result.requires_manual_review is True
    assert result.bin_id is None


def test_malformed_category_raises() -> None:
    with pytest.raises(ValidationError):
        GeminiClassificationResponse(
            waste_name="Sample Item",
            category="nuclear_waste",  # Invalid category
            confidence=0.90,
            reason="Sample",
            is_hazardous=False,
            requires_manual_review=False,
        )


def test_item_held_by_hand_still_classified(
    classification_service: ClassificationService,
) -> None:
    """Regression: a hand HOLDING the object must not block the servo."""
    held_items = [
        ("Plastic Bottle", "a hand holding a plastic water bottle"),
        ("Banana Peel", "an arm extended holding banana peel over the bin"),
        ("Aluminium Can", "person holding crushed aluminium can"),
        ("Soda Can", "hand gripping soda can in front of camera"),
    ]
    for name, reason in held_items:
        resp = GeminiClassificationResponse(
            waste_name=name,
            category="glass_metal" if "Bottle" in name else "recyclable",
            confidence=0.9,
            reason=reason,
            is_hazardous=False,
            requires_manual_review=False,
        )
        result = classification_service.validate_classification(resp)
        assert result.classification_status == ClassificationStatus.CLASSIFIED, name
        assert result.bin_id is not None, name


def test_human_as_item_still_rejected(
    classification_service: ClassificationService,
) -> None:
    """When the ITEM itself is a person/body part, no servo."""
    resp = GeminiClassificationResponse(
        waste_name="Human Hand",
        category="non_recyclable",
        confidence=0.9,
        reason="close-up of a hand",
        is_hazardous=False,
        requires_manual_review=False,
    )
    result = classification_service.validate_classification(resp)
    assert result.bin_id is None
    assert "Human detected" in result.decision_reason


def test_body_word_in_reason_alone_does_not_reject(
    classification_service: ClassificationService,
) -> None:
    resp = GeminiClassificationResponse(
        waste_name="Notebook",
        category="non_recyclable",
        confidence=0.85,
        reason="a wrist and forearm resting near a paper notebook",
        is_hazardous=False,
        requires_manual_review=False,
    )
    result = classification_service.validate_classification(resp)
    assert result.classification_status == ClassificationStatus.CLASSIFIED
    assert result.bin_id == BinId.NON_RECYCLABLE


def test_waste_items_with_body_words_whitelisted(
    classification_service: ClassificationService,
) -> None:
    """Hand sanitizer, earbuds, eyeglasses etc. are waste, not humans."""
    cases = [
        ("Hand Sanitizer Bottle", "glass_metal", BinId.GLASS_METAL),
        ("Wireless Earbuds", "recyclable", BinId.RECYCLABLE),
    ]
    for name, category, expected_bin in cases:
        resp = GeminiClassificationResponse(
            waste_name=name,
            category=category,
            confidence=0.88,
            reason=f"{name} discarded as waste",
            is_hazardous=False,
            requires_manual_review=False,
        )
        result = classification_service.validate_classification(resp)
        assert result.classification_status == ClassificationStatus.CLASSIFIED, name
        assert result.bin_id == expected_bin, name

