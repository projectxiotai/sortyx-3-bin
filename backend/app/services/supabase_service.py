"""
Sortyx 2.0 — Supabase Cloud Database Gateway.

Interfaces with the Sortyx 2.0 Supabase project using the service role key.
Schema: supabase/migrations/20261110130000_waste_events_schema.sql

Enforces:
1. Strictly backend-only usage — secret key is never exposed to clients or logs.
2. Offline queueing: when network connectivity drops, events are queued locally and synced later.
3. Preserves client-generated event IDs across retries to prevent duplicate database rows.
4. Accurate today's statistics calculated using IST calendar day.
5. Only 'completed' waste events contribute to successful sorting statistics.
6. Handles unavailable or unconfigured sensors without inventing fake readings.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

from app.core.logging_config import get_logger
from app.models.enums import BinId, WasteCategory, ClassificationStatus, SortingStatus, SensorStatus
from app.schemas.classification import AIResponseMetadata
from app.schemas.events import DailyStats
from app.utils.time_utils import get_utc_now, get_ist_today_range
from app.utils.validators import validate_category

logger = get_logger(__name__)


def _canonical_classification(raw: Optional[str]) -> Optional[str]:
    """Normalise a raw AI classification label to the canonical WasteCategory value.

    Cloud Run may return labels like ``metal``, ``GLASS-METAL`` or ``plastic``;
    all of them map onto the three-bin categories (e.g. ``glass_metal``).
    Returns the raw value unchanged when it cannot be mapped.
    """
    if not raw:
        return raw
    try:
        return validate_category(raw).value
    except ValueError:
        return raw


class SupabaseService:
    """Gateway service for database operations in Supabase."""

    def __init__(self, url: str, secret_key: str, device_id: Optional[str] = None) -> None:
        self.url = url
        self._secret_key = secret_key
        self.device_code = device_id or "sortyx-bin-01"
        self.kiosk_id: Optional[str] = None
        self._client = None
        self._is_connected = False

        # Offline queue keyed by event_id for O(1) deduplication and idempotent retries
        self._offline_events_queue: Dict[str, Dict[str, Any]] = {}
        self._bin_id_cache: Dict[str, str] = {}  # category -> bins.id

        # Backoff retry parameters
        self._flush_retry_delay: float = 5.0
        self._max_flush_retry_delay: float = 60.0
        self._last_flush_attempt: float = 0.0

        if self.url and self._secret_key and not self.url.startswith("https://your-"):
            self._init_client()
        else:
            logger.warning("Supabase credentials not configured. Running in offline/simulation mode.")

    def _init_client(self) -> None:
        """Create the client and resolve this kiosk's row and bin IDs."""
        try:
            from supabase import create_client  # type: ignore

            self._client = create_client(self.url, self._secret_key)
            kiosk = (
                self._client.table("kiosks")
                .select("id")
                .eq("device_code", self.device_code)
                .limit(1)
                .execute()
            )
            if not kiosk.data:
                logger.warning(
                    "Kiosk '%s' is not registered in the Supabase 'kiosks' table (offline mode active).",
                    self.device_code,
                )
                return
            self.kiosk_id = str(kiosk.data[0]["id"])

            bins = self._client.table("bins").select("id, category").eq("kiosk_id", self.kiosk_id).execute()
            self._bin_id_cache = {row["category"]: str(row["id"]) for row in bins.data or []}
            self._is_connected = True
            logger.info(
                "Supabase client connected. Kiosk: %s (%s), bins: %s",
                self.device_code,
                self.kiosk_id,
                ", ".join(sorted(self._bin_id_cache)) or "none",
            )
        except Exception as exc:
            logger.warning("Supabase probe failed (offline mode active): %s", exc)
            self._is_connected = False

    @staticmethod
    def _resolve_canonical_material(waste_name: str, category: Optional[WasteCategory]) -> Optional[str]:
        name_lower = waste_name.lower()
        if "plastic" in name_lower or "bottle" in name_lower or "pet" in name_lower:
            return "PET"
        if "can" in name_lower or "aluminium" in name_lower or "aluminum" in name_lower or "soda" in name_lower:
            return "Aluminium Cans"
        if "box" in name_lower or "cardboard" in name_lower:
            return "Cardboard / OCC"
        if "paper" in name_lower or "envelope" in name_lower or "newspaper" in name_lower:
            return "Paper"
        if "glass" in name_lower:
            return "Glass Bottles"
        if "thermocol" in name_lower or "foam" in name_lower or "styrofoam" in name_lower:
            return "Thermocol / EPS"
        if "wrapper" in name_lower or "chip" in name_lower or "packet" in name_lower or "foil" in name_lower:
            return "Plastic Wrappers / Pouches"
        if "wood" in name_lower or "stick" in name_lower or "chopstick" in name_lower:
            return "Wood"
        if "peel" in name_lower or "fruit" in name_lower:
            return "Fruit Waste"
        if "vegetable" in name_lower or "scrap" in name_lower:
            return "Vegetable Peels"
        if category == WasteCategory.GLASS_METAL:
            return "Glass/Metal"
        if category == WasteCategory.RECYCLABLE:
            return "Recyclable"
        return None

    def _bin_uuid(self, category: Optional[str]) -> Optional[str]:
        if not category:
            return None
        try:
            return self._bin_id_cache.get(BinId(category).value)
        except ValueError:
            return None

    @property
    def is_connected(self) -> bool:
        """Return True if Supabase client is verified connected."""
        return self._is_connected and self._client is not None

    @property
    def device_id(self) -> str:
        return self.device_code

    @property
    def offline_queue_size(self) -> int:
        """Number of items currently queued offline."""
        return len(self._offline_events_queue)

    @property
    def _offline_queue(self) -> List[Dict[str, Any]]:
        """List representation of queued events for inspection and backward-compatibility."""
        return list(self._offline_events_queue.values())

    # -- Waste events -------------------------------------------------------

    async def create_sorting_event(
        self,
        waste_name: str,
        category: Optional[WasteCategory] = None,
        confidence: float = 0.0,
        classification_status: ClassificationStatus = ClassificationStatus.CLASSIFIED,
        sorting_status: SortingStatus = SortingStatus.PENDING,
        decision_reason: str = "",
        ai: Optional[AIResponseMetadata] = None,
        is_hazardous: bool = False,
    ) -> str:
        """Insert a ``waste_events`` row and return its client-generated ID.

        Falls back to the offline queue when Supabase is unreachable.
        """
        event_id = str(uuid4())
        category_str = category.value if category else None
        now_iso = get_utc_now().isoformat()
        sorted_into_bin = classification_status == ClassificationStatus.CLASSIFIED and category_str is not None

        payload: Dict[str, Any] = {
            "id": event_id,
            "kiosk_id": self.kiosk_id,
            "bin_id": self._bin_uuid(category_str) if sorted_into_bin else None,
            "item_name": waste_name,
            "classification": _canonical_classification(ai.classification) if ai else None,
            "confidence": round(float(confidence), 4),
            "bin_color": ai.bin_color if ai else None,
            "explanation": ai.explanation if ai else None,
            "ai_provider": ai.ai_provider if ai else None,
            "ai_timestamp": ai.timestamp.isoformat() if ai and ai.timestamp else None,
            "processing_time_s": ai.processing_time_s if ai else None,
            "category": category_str,
            "material": self._resolve_canonical_material(waste_name, category),
            "is_hazardous": is_hazardous,
            "classification_status": classification_status.value,
            "sorting_status": sorting_status.value,
            "decision_reason": decision_reason or None,
            "created_at": now_iso,
            "updated_at": now_iso,
            "completed_at": now_iso if sorting_status == SortingStatus.COMPLETED else None,
        }

        if self.is_connected:
            try:
                await asyncio.to_thread(lambda: self._client.table("waste_events").insert(payload).execute())
                logger.info("Recorded waste event '%s' (%s) in Supabase.", event_id, waste_name)
                return event_id
            except Exception as exc:
                logger.warning("Failed to insert waste event '%s': %s. Queueing locally.", event_id, exc)

        self._offline_events_queue[event_id] = payload
        logger.info("Queued waste event '%s' offline. Total queued: %d", event_id, len(self._offline_events_queue))
        return event_id

    async def _update_event(self, event_id: str, fields: Dict[str, Any]) -> bool:
        if not event_id:
            return False
        fields = {**fields, "updated_at": get_utc_now().isoformat()}

        if event_id in self._offline_events_queue:
            self._offline_events_queue[event_id].update(fields)
            return True

        if self.is_connected:
            try:
                await asyncio.to_thread(
                    lambda: self._client.table("waste_events").update(fields).eq("id", event_id).execute()
                )
                return True
            except Exception as exc:
                logger.warning("Supabase update for waste event '%s' failed: %s", event_id, exc)
        return False

    async def update_sorting_event_status(
        self,
        event_id: str,
        sorting_status: SortingStatus,
        classification_status: Optional[ClassificationStatus] = None,
    ) -> bool:
        """Update the physical sorting status of an existing waste event."""
        fields: Dict[str, Any] = {"sorting_status": sorting_status.value}
        if classification_status:
            fields["classification_status"] = classification_status.value
        if sorting_status == SortingStatus.COMPLETED:
            fields["completed_at"] = get_utc_now().isoformat()
        return await self._update_event(event_id, fields)

    async def record_deposit_weight(
        self,
        event_id: str,
        weight_before_g: Optional[float],
        weight_after_g: Optional[float],
    ) -> bool:
        """Store the target bin's load before and after the deposit.

        The database derives ``weight_g`` as after minus before.
        """
        return await self._update_event(event_id, {
            "weight_before_g": round(weight_before_g, 1) if weight_before_g is not None else None,
            "weight_after_g": round(weight_after_g, 1) if weight_after_g is not None else None,
        })

    # -- Sensors --------------------------------------------------------------

    async def record_load_cell_reading(
        self,
        category: str,
        weight_g: Optional[float],
        raw_counts: Optional[float] = None,
        load_cell_status: Optional[str] = None,
        signal_ok: Optional[bool] = None,
    ) -> bool:
        """Persist one load-cell reading into the load-cell columns.

        Writes to:
        1. ``sensor_readings`` table — one row per reading with the raw HX711
           ADC counts (``raw_counts``) and converted grams (``weight_g``).
        2. ``bins`` table — latest per-bin snapshot columns
           (``latest_weight_g`` and ``latest_load_cell_status``).
        """
        bin_uuid = self._bin_uuid(category)
        if not self.is_connected or not bin_uuid:
            return False

        now_iso = get_utc_now().isoformat()
        try:
            reading: Dict[str, Any] = {
                "bin_id": bin_uuid,
                "weight_g": round(float(weight_g), 1) if weight_g is not None else None,
                "raw_counts": int(raw_counts) if raw_counts is not None else None,
                "sensor_status": SensorStatus.ONLINE.value,
                "recorded_at": now_iso,
            }
            def _sync_load_cell() -> None:
                self._client.table("sensor_readings").insert(reading).execute()
                self._client.table("bins").update(bin_update).eq("id", bin_uuid).execute()

            bin_update: Dict[str, Any] = {
                "last_reading_at": now_iso,
                "updated_at": now_iso,
            }
            if weight_g is not None:
                bin_update["latest_weight_g"] = round(float(weight_g), 1)
            if raw_counts is not None:
                bin_update["latest_raw_counts"] = int(raw_counts)
            if load_cell_status:
                bin_update["latest_load_cell_status"] = load_cell_status
            await asyncio.to_thread(_sync_load_cell)
            return True
        except Exception as exc:
            logger.debug("Supabase load-cell sync deferred for '%s': %s", category, exc)
            return False

    async def record_sensor_reading(
        self,
        category: str,
        distance_cm: Optional[float],
        fill_percentage: float,
        sensor_status: SensorStatus = SensorStatus.ONLINE,
        weight_g: Optional[float] = None,
    ) -> bool:
        """Insert a reading for one bin and update that bin's latest values.

        Does NOT invent readings when sensors are unconfigured or unavailable.
        """
        bin_uuid = self._bin_uuid(category)
        if not self.is_connected or not bin_uuid:
            return True

        now_iso = get_utc_now().isoformat()
        try:
            bin_update: Dict[str, Any] = {
                "sensor_status": sensor_status.value,
                "last_reading_at": now_iso,
                "updated_at": now_iso,
            }
            if distance_cm is not None:
                bin_update["latest_distance_cm"] = round(float(distance_cm), 2)
                bin_update["latest_fill_percentage"] = round(float(fill_percentage), 1)
            if weight_g is not None:
                bin_update["latest_weight_g"] = round(float(weight_g), 1)

            def _sync_sensor() -> None:
                if distance_cm is not None or weight_g is not None:
                    self._client.table("sensor_readings").insert({
                        "bin_id": bin_uuid,
                        "distance_cm": round(float(distance_cm), 2) if distance_cm is not None else None,
                        "fill_percentage": round(float(fill_percentage), 1) if distance_cm is not None else None,
                        "weight_g": round(float(weight_g), 1) if weight_g is not None else None,
                        "sensor_status": sensor_status.value,
                        "recorded_at": now_iso,
                    }).execute()
                self._client.table("bins").update(bin_update).eq("id", bin_uuid).execute()

            await asyncio.to_thread(_sync_sensor)
        except Exception as exc:
            logger.debug("Supabase sensor sync deferred for '%s': %s", category, exc)
        return True

    async def heartbeat(self) -> None:
        """Mark this kiosk as seen."""
        if not self.is_connected:
            return
        try:
            now_iso = get_utc_now().isoformat()
            await asyncio.to_thread(
                lambda: self._client.table("kiosks")
                .update({"last_seen_at": now_iso, "updated_at": now_iso})
                .eq("id", self.kiosk_id)
                .execute()
            )
        except Exception as exc:
            logger.debug("Supabase heartbeat deferred: %s", exc)

    # -- Statistics -------------------------------------------------------------

    @staticmethod
    def _count_category(stats: DailyStats, category: str) -> None:
        stats.total_items += 1
        if category == WasteCategory.GLASS_METAL.value:
            stats.glass_metal_count += 1
        elif category == WasteCategory.RECYCLABLE.value:
            stats.recyclable_count += 1
        elif category == WasteCategory.NON_RECYCLABLE.value:
            stats.non_recyclable_count += 1

    async def get_today_stats(self) -> DailyStats:
        """Count completed waste events for the current IST calendar day."""
        stats = DailyStats()
        start_utc, end_utc = get_ist_today_range()

        if self.is_connected:
            try:
                res = await asyncio.to_thread(
                    lambda: self._client.table("waste_events")
                    .select("category")
                    .eq("kiosk_id", self.kiosk_id)
                    .eq("sorting_status", SortingStatus.COMPLETED.value)
                    .gte("created_at", start_utc.isoformat())
                    .lt("created_at", end_utc.isoformat())
                    .execute()
                )
                for row in res.data or []:
                    self._count_category(stats, str(row.get("category") or ""))
            except Exception as exc:
                logger.debug("Supabase stats query deferred: %s. Falling back to offline counts.", exc)

        # Queued events are not in the database yet, so they are never double counted.
        for ev in self._offline_events_queue.values():
            if ev.get("sorting_status") != SortingStatus.COMPLETED.value or not ev.get("created_at"):
                continue
            try:
                created = datetime.fromisoformat(ev["created_at"])
            except ValueError:
                continue
            if start_utc <= created < end_utc:
                self._count_category(stats, str(ev.get("category") or ""))

        return stats

    # -- Offline queue ------------------------------------------------------------

    async def flush_offline_queue(self) -> int:
        """Flush queued offline events to Supabase using idempotent upsert."""
        if not self.is_connected or not self._offline_events_queue:
            return 0

        now = time.time()
        if (now - self._last_flush_attempt) < self._flush_retry_delay:
            return 0
        self._last_flush_attempt = now

        synced = 0
        for event_id, item in list(self._offline_events_queue.items()):
            row = dict(item)
            row["kiosk_id"] = row.get("kiosk_id") or self.kiosk_id
            if not row.get("bin_id") and row.get("classification_status") == ClassificationStatus.CLASSIFIED.value:
                row["bin_id"] = self._bin_uuid(row.get("category"))
            try:
                res = await asyncio.to_thread(
                    lambda: self._client.table("waste_events").upsert(row, on_conflict="id").execute()
                )
                if res.data:
                    self._offline_events_queue.pop(event_id, None)
                    synced += 1
            except Exception as exc:
                logger.warning("Failed to flush offline event '%s': %s", event_id, exc)
                self._flush_retry_delay = min(self._max_flush_retry_delay, self._flush_retry_delay * 1.5)
                break

        if synced > 0:
            self._flush_retry_delay = 5.0
            logger.info("Successfully flushed %d offline events to Supabase.", synced)
        return synced
