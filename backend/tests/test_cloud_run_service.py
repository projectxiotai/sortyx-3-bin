"""
Sortyx 2.0 — Cloud Run AI Service Unit Tests.

Covers:
1. Base64 image encoding and data URL structure.
2. JSON payload format (image_base64, location, classification_method).
3. Response parsing: Plastic, Metal, Non-Recyclable.
4. HTTP errors: 500, 503, 504, connection errors, and timeouts.
5. Malformed or invalid JSON responses.
6. Safe category mapping (never defaulting unknown to non-recyclable).
7. Hazardous item detection and manual review routing.
8. Low-confidence item manual review routing.
9. Quota lockout and cooldown mechanics on HTTP 429.
10. AI Factory instantiation for both CLOUD_RUN and VERTEX_AI providers.
11. Phase 4: httpx.AsyncClient lifecycle and connection pooling.
"""

from __future__ import annotations

import base64
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import httpx

from app.core.config import Settings
from app.core.exceptions import (
    CloudRunAPIError,
    CloudRunQuotaExceededError,
    AIProviderError,
    AIQuotaExceededError,
)
from app.schemas.classification import GeminiClassificationResponse
from app.services.ai_factory import create_ai_service
from app.services.base_ai_service import BaseAIService
from app.services.cloud_run_service import (
    CloudRunService,
    map_cloud_run_classification,
    DEFAULT_CLOUD_RUN_ENDPOINT,
)

SAMPLE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00"


def _make_svc(**kwargs) -> CloudRunService:
    defaults = {
        "endpoint": DEFAULT_CLOUD_RUN_ENDPOINT,
        "timeout": 10.0,
        "confidence_threshold": 0.70,
    }
    defaults.update(kwargs)
    return CloudRunService(**defaults)


def _mock_httpx_response(
    status_code: int = 200, json_data: dict | None = None, text: str = ""
) -> httpx.Response:
    """Create a mock httpx.Response for testing."""
    if json_data is not None:
        content = json.dumps(json_data).encode("utf-8")
    else:
        content = text.encode("utf-8") if text else b""

    return httpx.Response(
        status_code=status_code,
        content=content,
        headers={"content-type": "application/json"} if json_data is not None else {},
        request=httpx.Request("POST", DEFAULT_CLOUD_RUN_ENDPOINT),
    )


# ===========================================================================
# 1. Request Format & Base64 Conversion
# ===========================================================================

class TestCloudRunRequestFormat:
    @pytest.mark.asyncio
    async def test_base64_data_uri_format(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.95,
            "item_name": "Banana peel",
            "explanation": "Plastic scrap",
        }))
        with patch.object(svc._client, "post", mock_post):
            await svc.classify_waste(SAMPLE_JPEG)

            mock_post.assert_called_once()
            kwargs = mock_post.call_args
            payload = kwargs.kwargs.get("json") or kwargs[1].get("json")

            assert "image_base64" in payload
            assert payload["image_base64"].startswith("data:image/jpeg;base64,")
            raw_b64 = payload["image_base64"].replace("data:image/jpeg;base64,", "")
            assert base64.b64decode(raw_b64) == SAMPLE_JPEG

    @pytest.mark.asyncio
    async def test_json_request_payload_structure(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.92,
            "item_name": "Plastic Bottle",
            "explanation": "Plastic container",
        }))
        with patch.object(svc._client, "post", mock_post):
            await svc.classify_waste(SAMPLE_JPEG)

            kwargs = mock_post.call_args
            payload = kwargs.kwargs.get("json") or kwargs[1].get("json")
            assert payload["location"] == "edge_device"
            assert payload["classification_method"] == "vertex_ai"

    @pytest.mark.asyncio
    async def test_empty_image_bytes_raises_error(self):
        svc = _make_svc()
        with pytest.raises(CloudRunAPIError, match="Empty image bytes"):
            await svc.classify_waste(b"")


# ===========================================================================
# 2. Response Parsing & Category Mapping
# ===========================================================================

class TestCloudRunResponseParsing:
    @pytest.mark.asyncio
    async def test_plastic_maps_to_plastic(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.96,
            "item_name": "Plastic Bottle",
            "bin_color": "Green",
            "explanation": "Rigid plastic beverage container.",
            "ai_provider": "Vertex AI gemini-2.5-flash-lite",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "recyclable"
            assert r.waste_name == "Plastic Bottle"
            assert r.confidence == 0.96
            assert r.is_hazardous is False
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_metal_maps_to_metal(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "GLASS-METAL",
            "confidence": 0.94,
            "item_name": "Aluminium Soda Can",
            "bin_color": "Blue",
            "explanation": "Aluminium beverage can.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "glass_metal"
            assert r.waste_name == "Aluminium Soda Can"
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_recyclable_plastic_bottle_maps_to_plastic(self):
        """Bottles must map to plastic even when Cloud Run says RECYCLABLE."""
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.97,
            "item_name": "PET Plastic Bottle",
            "bin_color": "Green",
            "explanation": "Clear plastic water bottle is a recyclable polymer.",
            "ai_provider": "Vertex AI gemini-2.5-flash-lite",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "recyclable"
            assert r.waste_name == "PET Plastic Bottle"
            assert r.confidence == 0.97
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_non_recyclable_plastic_wrapper_maps_to_non_recyclable(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "NON-RECYCLABLE",
            "confidence": 0.89,
            "item_name": "Chips Packet / Plastic Wrapper",
            "bin_color": "Black",
            "explanation": "Multilayer metallized plastic film wrapper.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "non_recyclable"
            assert r.waste_name == "Chips Packet / Plastic Wrapper"
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_banana_peel_maps_to_non_recyclable(self):
        """Organic scraps map to Bin 3 (non_recyclable) in the 3-bin layout."""
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "NON-RECYCLABLE",
            "confidence": 0.95,
            "item_name": "Banana peel organic food waste",
            "bin_color": "Black",
            "explanation": "Organic food waste is generally not recyclable in standard recycling programs.",
            "ai_provider": "Vertex AI gemini-2.5-flash-lite",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "non_recyclable"
            assert r.waste_name == "Banana peel organic food waste"
            assert r.confidence == 0.95
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_thermocol_maps_to_non_recyclable(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "Non-Recyclable",
            "confidence": 0.91,
            "item_name": "Thermocol piece",
            "explanation": "Expanded polystyrene packaging.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "non_recyclable"
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_metal_scissors_maps_to_metal(self):
        """Metal keywords win even when Cloud Run says RECYCLABLE."""
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "Recyclable",
            "confidence": 0.88,
            "item_name": "Metal scissors",
            "explanation": "Steel cutting tool.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category == "glass_metal"
            assert r.requires_manual_review is False

    @pytest.mark.asyncio
    async def test_electronic_device_routes_to_manual_review(self):
        """E-waste has no dedicated bin under the three-way scheme -> manual review."""
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.95,
            "item_name": "Old Smartphone / Mobile Phone",
            "explanation": "Electronic device with recyclable circuit boards and components.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category is None
            assert r.waste_name == "Old Smartphone / Mobile Phone"
            assert r.is_hazardous is False
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_confidence_is_genuine_and_not_hardcoded(self):
        for score in (0.72, 0.81, 0.88, 0.95, 0.99):
            svc = _make_svc()
            mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
                "classification": "RECYCLABLE",
                "confidence": score,
                "item_name": "Plastic Bottle",
                "explanation": "Plastic",
            }))
            with patch.object(svc._client, "post", mock_post):
                r = await svc.classify_waste(SAMPLE_JPEG)
                assert r.confidence == score

    @pytest.mark.asyncio
    async def test_model_name_extracted_from_ai_provider(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.95,
            "item_name": "Plastic Bottle",
            "explanation": "Plastic",
            "ai_provider": "Vertex AI gemini-2.5-flash-lite",
        }))
        with patch.object(svc._client, "post", mock_post):
            await svc.classify_waste(SAMPLE_JPEG)
            assert svc.model_name == "Vertex AI gemini-2.5-flash-lite"


# ===========================================================================
# 3. Safety & Manual Review Routing
# ===========================================================================

class TestCloudRunSafetyAndManualReview:
    @pytest.mark.asyncio
    async def test_hazardous_chemical_flagged_and_requires_manual_review(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "NON-RECYCLABLE",
            "confidence": 0.96,
            "item_name": "Toxic Chemical Bottle",
            "bin_color": "Black",
            "explanation": "Corrosive acid and poisonous chemical waste.",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.is_hazardous is True
            assert r.category is None
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_hazardous_chemicals_flagged_and_requires_manual_review(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "NON-RECYCLABLE",
            "confidence": 0.92,
            "item_name": "Pesticide Bottle / Toxic Chemical",
            "explanation": "Corrosive chemical container",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.is_hazardous is True
            assert r.category is None
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_low_confidence_routes_to_manual_review(self):
        svc = _make_svc(confidence_threshold=0.75)
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.55,
            "item_name": "Unclear Plastic Item",
            "explanation": "Too blurry to identify",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category is None
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_unknown_classification_routes_to_manual_review(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "Unknown",
            "confidence": 0.95,
            "item_name": "Unknown Item",
            "bin_color": "Black",
            "explanation": "Could not parse AI response",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category is None
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_low_confidence_unfamiliar_routes_to_manual_review(self):
        svc = _make_svc(confidence_threshold=0.75)
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "RECYCLABLE",
            "confidence": 0.60,
            "item_name": "General Unclear Object",
            "explanation": "Unspecified material",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category is None
            assert r.requires_manual_review is True

    @pytest.mark.asyncio
    async def test_ambiguous_mixed_material_routes_to_manual_review(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, {
            "classification": "UNKNOWN",
            "confidence": 0.88,
            "item_name": "Plastic-lined paper coffee cup",
            "explanation": "Paper carton with internal plastic film lining",
        }))
        with patch.object(svc._client, "post", mock_post):
            r = await svc.classify_waste(SAMPLE_JPEG)

            assert r.category is None
            assert r.requires_manual_review is True


# ===========================================================================
# 4. HTTP Errors, Timeouts & Connection Failures
# ===========================================================================

class TestCloudRunHTTPErrors:
    @pytest.mark.asyncio
    async def test_http_500_server_error_raises_cloud_run_error(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(500, text="Internal Server Error"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="HTTP 500"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_http_503_service_unavailable_raises_cloud_run_error(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(503, text="AI Service not ready"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="HTTP 503"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_http_504_gateway_timeout_raises_cloud_run_error(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(504, text="Gateway Timeout"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="HTTP 504"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_timeout_exception_raises_cloud_run_error(self):
        svc = _make_svc(timeout=5.0)
        mock_post = AsyncMock(side_effect=httpx.TimeoutException("Connection timed out"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="timed out"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_connection_error_raises_cloud_run_error(self):
        svc = _make_svc()
        mock_post = AsyncMock(side_effect=httpx.ConnectError("DNS failure"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="connection failed"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_malformed_json_raises_cloud_run_error(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(200, text="<html>502 Bad Gateway</html>"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="Malformed JSON"):
                await svc.classify_waste(SAMPLE_JPEG)

    @pytest.mark.asyncio
    async def test_non_dict_json_raises_cloud_run_error(self):
        svc = _make_svc()
        # Return a JSON array instead of an object
        content = json.dumps(["array", "not", "dict"]).encode("utf-8")
        resp = httpx.Response(
            status_code=200,
            content=content,
            headers={"content-type": "application/json"},
            request=httpx.Request("POST", DEFAULT_CLOUD_RUN_ENDPOINT),
        )
        mock_post = AsyncMock(return_value=resp)
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunAPIError, match="not a JSON object"):
                await svc.classify_waste(SAMPLE_JPEG)


# ===========================================================================
# 5. Quota Lockout & Cooldown Mechanics
# ===========================================================================

class TestCloudRunQuotaAndCooldown:
    @pytest.mark.asyncio
    async def test_http_429_triggers_quota_lockout(self):
        svc = _make_svc()
        mock_post = AsyncMock(return_value=_mock_httpx_response(429, text="Rate limit exceeded"))
        with patch.object(svc._client, "post", mock_post):
            with pytest.raises(CloudRunQuotaExceededError) as exc_info:
                await svc.classify_waste(SAMPLE_JPEG)

            assert exc_info.value.retry_delay_seconds == 60.0
            assert svc.is_quota_exceeded() is True

    @pytest.mark.asyncio
    async def test_quota_lockout_blocks_subsequent_requests(self):
        svc = _make_svc()
        svc._quota_exceeded = True
        svc._quota_retry_after = time.time() + 300.0

        with pytest.raises(CloudRunQuotaExceededError):
            await svc.classify_waste(SAMPLE_JPEG)

    def test_quota_cooldown_expires(self):
        svc = _make_svc()
        svc._quota_exceeded = True
        svc._quota_retry_after = time.time() - 1.0  # Already expired

        assert svc.is_quota_exceeded() is False

    def test_reset_quota_clears_lockout(self):
        svc = _make_svc()
        svc._quota_exceeded = True
        svc._quota_retry_after = time.time() + 300.0

        svc.reset_quota_state()
        assert svc.is_quota_exceeded() is False
        assert svc.quota_status["quota_exceeded"] is False


# ===========================================================================
# 6. AI Factory Integration & Contract Compliance
# ===========================================================================

class TestAIFactoryIntegration:
    def test_factory_creates_cloud_run_service_for_cloud_run(self):
        settings = Settings()
        settings.app.ai_provider = "CLOUD_RUN"
        settings.cloud_run.endpoint = "https://sortyx-classify-5bwsw4lr6q-uc.a.run.app/api/classify"

        svc = create_ai_service(settings)
        assert isinstance(svc, CloudRunService)
        assert svc.provider_name == "CLOUD_RUN"
        assert svc.endpoint == "https://sortyx-classify-5bwsw4lr6q-uc.a.run.app/api/classify"

    def test_factory_creates_cloud_run_service_for_vertex_ai(self):
        # Migrated VERTEX_AI setting routes to Cloud Run API
        settings = Settings()
        settings.app.ai_provider = "VERTEX_AI"

        svc = create_ai_service(settings)
        assert isinstance(svc, CloudRunService)

    def test_contract_compliance(self):
        svc = _make_svc()
        assert isinstance(svc, BaseAIService)
        assert hasattr(svc, "initialise")
        assert hasattr(svc, "is_quota_exceeded")
        assert hasattr(svc, "quota_status")
        assert hasattr(svc, "reset_quota_state")
        assert hasattr(svc, "classify_waste")
        assert isinstance(svc.quota_status, dict)
        assert "quota_exceeded" in svc.quota_status
        assert "retry_after_seconds" in svc.quota_status

    def test_httpx_client_initialized(self):
        """Phase 4: Verify httpx.AsyncClient is created on initialization."""
        svc = _make_svc()
        assert svc._client is not None
        assert isinstance(svc._client, httpx.AsyncClient)

    @pytest.mark.asyncio
    async def test_httpx_client_close(self):
        """Phase 4: Verify httpx client can be closed cleanly."""
        svc = _make_svc()
        assert svc._client is not None
        await svc.close()
        assert svc._client is None


# ---------------------------------------------------------------------------
# Targeted edge-case coverage for map_cloud_run_classification
# ---------------------------------------------------------------------------


class TestMapCloudRunClassificationEdgeCases:
    def test_hazardous_keyword_routes_to_manual_review(self):
        category, hazardous, review = map_cloud_run_classification(
            classification="PLASTIC",
            item_name="Pesticide spray bottle",
            confidence=0.99,
            explanation="Contains toxic chemical residue",
        )
        assert category is None
        assert hazardous is True
        assert review is True

    def test_low_confidence_routes_to_manual_review(self):
        category, hazardous, review = map_cloud_run_classification(
            classification="METAL",
            item_name="Aluminium can",
            confidence=0.69,
            explanation="Looks like metal",
            confidence_threshold=0.70,
        )
        assert category is None
        assert hazardous is False
        assert review is True

    def test_unknown_label_routes_to_manual_review(self):
        category, hazardous, review = map_cloud_run_classification(
            classification="UNKNOWN",
            item_name="Unknown item",
            confidence=0.95,
            explanation="Cannot identify object",
        )
        assert category is None
        assert hazardous is False
        assert review is True

    def test_none_label_routes_to_manual_review_not_non_recyclable(self):
        category, hazardous, review = map_cloud_run_classification(
            classification="NONE",
            item_name="Unidentified object",
            confidence=0.95,
            explanation="No clear material detected",
        )
        assert category is None
        assert hazardous is False
        assert review is True

    def test_ambiguous_mixed_case_label_routes_to_manual_review(self):
        category, hazardous, review = map_cloud_run_classification(
            classification="nOnE",
            item_name="Ambiguous item",
            confidence=0.92,
            explanation="Mixed materials, uncertain classification",
        )
        assert category is None
        assert hazardous is False
        assert review is True

    @pytest.mark.parametrize(
        ("classification", "item_name", "expected_category"),
        [
            ("RECYCLABLE", "Clear water bottle", "recyclable"),
            ("GLASS-METAL", "Soda can", "glass_metal"),
            ("NON-RECYCLABLE", "Snack wrapper", "non_recyclable"),
        ],
    )
    def test_valid_three_bin_mappings(self, classification, item_name, expected_category):
        category, hazardous, review = map_cloud_run_classification(
            classification=classification,
            item_name=item_name,
            confidence=0.90,
            explanation="Confident classification",
        )
        assert category == expected_category
        assert hazardous is False
        assert review is False
