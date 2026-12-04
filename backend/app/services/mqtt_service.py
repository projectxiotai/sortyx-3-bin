"""
Sortyx 2.0 — MQTT Ingestion Service.

Subscribes to device telemetry published by the Sortyx device over MQTT and
syncs it into the admin dashboard pipeline (Supabase + live WebSocket).

Topic layout (``MQTT_TOPIC_PREFIX`` defaults to ``sortyx``):

    {prefix}/{device_id}/data     — bin telemetry (fill, distance, weight)
    {prefix}/{device_id}/status   — device heartbeat / online status

Expected JSON payload on ``.../data``::

    {
        "device_id": "sortyx-bin-01",          // optional, falls back to topic
        "bins": {
            "1": {"distance_cm": 32.5, "fill_pct": 37.5, "weight_g": 148.2},
            "2": {"distance_cm": 28.0, "fill_pct": 60.0},
            "3": {"weight_g": 12.4}
        }
    }

Also accepts a flat single-bin payload (``bin``, ``distance_cm``,
``fill_pct``/``fill_percentage``, ``weight_g``) for ESP32-style publishers.

Every accepted message is:
1. Validated (unknown device ids are still accepted; the kiosk row lookup is
   handled by SupabaseService using its configured device code).
2. Written to Supabase via ``record_sensor_reading`` (bins + sensor_readings).
3. Broadcast over the backend WebSocket so the dashboard updates live.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional

from app.core.logging_config import get_logger
from app.core.config import MQTTSettings
from app.models.enums import SensorStatus

logger = get_logger("sortyx.mqtt")

_BIN_ALIASES = {
    "1": "glass_metal",
    "2": "recyclable",
    "3": "non_recyclable",
    "glass_metal": "glass_metal",
    "recyclable": "recyclable",
    "non_recyclable": "non_recyclable",
    "glass": "glass_metal",
    "metal": "glass_metal",
    "non_recyclable_bin": "non_recyclable",
}


def _normalize_bin_key(raw: Any) -> Optional[str]:
    key = str(raw).strip().lower()
    return _BIN_ALIASES.get(key)


class MQTTIngestService:
    """Connect to the broker, subscribe to device topics, and ingest telemetry."""

    def __init__(
        self,
        settings: MQTTSettings,
        supabase_service: Any = None,
        ws_manager: Any = None,
    ) -> None:
        self._settings = settings
        self._supabase = supabase_service
        self._ws_manager = ws_manager
        self._client = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._started = False
        self.last_message_at: Optional[str] = None
        self.last_device_id: Optional[str] = None
        self.message_count = 0

    # -- Lifecycle ------------------------------------------------------------

    def start(self) -> None:
        """Connect and subscribe (no-op when disabled or paho missing)."""
        if self._started or not self._settings.enabled:
            return
        try:
            import paho.mqtt.client as mqtt  # type: ignore
        except ImportError:
            logger.warning("paho-mqtt not installed — MQTT ingestion disabled.")
            return

        self._loop = asyncio.get_running_loop()
        client = mqtt.Client(
            client_id=self._settings.client_id,
            protocol=mqtt.MQTTv311,
        )
        if self._settings.username:
            client.username_pw_set(self._settings.username, self._settings.password or "")
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect

        try:
            client.connect_async(
                self._settings.broker_host,
                self._settings.broker_port,
                keepalive=self._settings.keepalive_s,
            )
            client.loop_start()
            self._client = client
            self._started = True
            logger.info(
                "MQTT ingestion started — broker %s:%s, prefix '%s'",
                self._settings.broker_host,
                self._settings.broker_port,
                self._settings.topic_prefix,
            )
        except Exception as exc:
            logger.warning("MQTT connect failed (%s) — ingestion disabled.", exc)

    async def stop(self) -> None:
        if not self._client:
            return
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception:
            pass
        self._client = None
        self._started = False
        logger.info("MQTT ingestion stopped.")

    # -- MQTT callbacks (run on paho's network thread) --------------------------

    def _on_connect(self, client: Any, userdata: Any, flags: Any, rc: Any, properties: Any = None) -> None:
        if int(rc) == 0:
            prefix = self._settings.topic_prefix
            qos = self._settings.qos
            client.subscribe([(f"{prefix}/+/data", qos), (f"{prefix}/+/status", qos)])
            logger.info("MQTT subscribed: '%s/+/data' and '%s/+/status'", prefix, prefix)
        else:
            logger.warning("MQTT connect refused (rc=%s).", rc)

    def _on_disconnect(self, client: Any, userdata: Any, rc: Any) -> None:
        logger.info("MQTT disconnected (rc=%s).", rc)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            logger.debug("MQTT: non-JSON payload on '%s' ignored.", msg.topic)
            return

        device_id = self._device_id_from_topic(msg.topic) or str(payload.get("device_id") or "unknown")
        self.message_count += 1
        self.last_device_id = device_id

        if msg.topic.endswith("/status"):
            self._handle_status(device_id, payload)
        else:
            self._handle_data(device_id, payload)

    # -- Topic / payload handling ------------------------------------------------

    def _device_id_from_topic(self, topic: str) -> Optional[str]:
        parts = topic.split("/")
        # {prefix}/{device_id}/data|status
        if len(parts) >= 3:
            return parts[-2]
        return None

    def _handle_status(self, device_id: str, payload: Dict[str, Any]) -> None:
        logger.debug("MQTT status from '%s': %s", device_id, payload)
        self.last_message_at = payload.get("timestamp")
        self._schedule(self._broadcast({
            "type": "device_status",
            "device_id": device_id,
            "status": payload.get("status", "online"),
            "payload": payload,
        }))

    def _handle_data(self, device_id: str, payload: Dict[str, Any]) -> None:
        readings = self._parse_bins(device_id, payload)
        if not readings:
            logger.debug("MQTT: no parseable bin data in payload from '%s'.", device_id)
            return
        self.last_message_at = str(payload.get("timestamp") or "")
        for category, data in readings:
            self._schedule(self._persist_reading(category, data))
        self._schedule(self._broadcast({
            "type": "mqtt_telemetry",
            "device_id": device_id,
            "bins": {cat: data for cat, data in readings},
        }))

    @staticmethod
    def _parse_bins(device_id: str, payload: Dict[str, Any]):
        """Extract (category, data) pairs from a multi-bin or flat payload."""
        readings = []
        bins = payload.get("bins")
        if isinstance(bins, dict):
            for key, val in bins.items():
                category = _normalize_bin_key(key)
                if category and isinstance(val, dict):
                    readings.append((category, val))
            return readings

        # Flat single-bin payload
        category = _normalize_bin_key(payload.get("bin") or payload.get("bin_id") or "")
        if not category:
            return []
        data = {
            "distance_cm": payload.get("distance_cm"),
            "fill_pct": payload.get("fill_pct", payload.get("fill_percentage")),
            "weight_g": payload.get("weight_g"),
        }
        readings.append((category, {k: v for k, v in data.items() if v is not None}))
        return readings

    # -- Fan-out to Supabase + WebSocket -----------------------------------------

    def _schedule(self, coro: Any) -> None:
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _persist_reading(self, category: str, data: Dict[str, Any]) -> None:
        if not self._supabase:
            return
        try:
            await self._supabase.record_sensor_reading(
                category=category,
                distance_cm=data.get("distance_cm"),
                fill_percentage=float(data.get("fill_pct") or 0.0),
                sensor_status=SensorStatus.ONLINE,
                weight_g=data.get("weight_g"),
            )
        except Exception as exc:
            logger.debug("MQTT: Supabase sync failed for '%s': %s", category, exc)

    async def _broadcast(self, message: Dict[str, Any]) -> None:
        if not self._ws_manager:
            return
        try:
            await self._ws_manager.broadcast_json(message)
        except Exception as exc:
            logger.debug("MQTT: WebSocket broadcast failed: %s", exc)
