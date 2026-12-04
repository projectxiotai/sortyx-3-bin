"""
Sortyx 2.0 — REST API Endpoints.

Provides HTTP routes for system status, bin levels, daily statistics,
manual servo testing (secured), emergency stop, and the live camera stream.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
import cv2
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.logging_config import get_logger
from app.models.enums import BinId, SystemState
from app.schemas.events import DailyStats
from app.schemas.hardware import SystemStatusResponse
from app.hardware.diagnostics import HardwareDiagnostics, HardwareDiagnosticReport
from app.services.audio_service import play_audio_clip, stop_audio_playback
from app.services.camera_service import enumerate_cameras

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["sortyx"])


class CameraSelectRequest(BaseModel):
    index: int = Field(..., ge=0, description="Device index to switch camera to")


# ---------------------------------------------------------------------------
# Shared request helpers (keep endpoint bodies free of boilerplate)
# ---------------------------------------------------------------------------


def _parse_bin_id(bin_id: str) -> BinId:
    """Convert a path parameter to a BinId enum or raise 400."""
    try:
        return BinId(bin_id.lower())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid bin '{bin_id}'. Must be glass_metal, recyclable, or non_recyclable.",
        )


def _require_service(service: Any, name: str) -> Any:
    """Fetch a service from app.state or raise 503 when not initialized."""
    if not service:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{name} service not initialized.",
        )
    return service


def _get_state_service(request: Request, attr: str) -> Any:
    """Read an optional service stored on app.state during startup."""
    return getattr(request.app.state, attr, None)


def _build_bin_payload(
    bin_id: BinId,
    num: int,
    cat: str,
    name: str,
    title: str,
    weight_svc: Any,
    ultrasonic_svc: Any,
    settings: Any,
) -> Dict[str, Any]:
    """Assemble the REST payload for one bin (fill level, sensors, weights)."""
    hw_settings = getattr(settings, "hardware", None) if settings else None
    fill_warning_pct = float(getattr(hw_settings, "fill_warning_pct", 75.0))
    fill_critical_pct = float(getattr(hw_settings, "fill_critical_pct", 90.0))
    default_weight_warn = float(getattr(hw_settings, "weight_warning_pct", 75.0))
    default_weight_crit = float(getattr(hw_settings, "weight_critical_pct", 90.0))

    weight_summary = weight_svc.get_bin_weight_summary(bin_id) if weight_svc else {}
    fill_pct = 0.0
    sensor_status: Any = "not_configured"
    distance_cm = None
    empty_cm = None
    full_cm = None
    fill_updated_at = None
    if ultrasonic_svc:
        # Use latest cached background reading — never block the event loop with GPIO.
        fill_pct, distance_cm, sensor_status = ultrasonic_svc.get_bin_fill_status(bin_id)
        if hasattr(ultrasonic_svc, "get_last_read_at"):
            fill_updated_at = ultrasonic_svc.get_last_read_at(bin_id)
        cfg = ultrasonic_svc._get_bin_config(bin_id)
        if cfg.is_configured:
            empty_cm = cfg.empty_distance_cm
            full_cm = cfg.full_distance_cm
    sensor_status = sensor_status.value if hasattr(sensor_status, "value") else str(sensor_status)
    fill_available = sensor_status in ("online", "ok") and distance_cm is not None

    return {
        "id": cat,
        "binNumber": num,
        "category": cat,
        "displayName": name,
        "title": title,
        "weightKg": weight_summary.get("weight_kg"),
        "weightG": weight_summary.get("weight_g"),
        "weightPercentage": weight_summary.get("weight_percentage"),
        "maxWeightG": weight_summary.get("max_weight_g"),
        "weightCapacityConfigured": weight_summary.get("weight_capacity_configured", False),
        "weightWarningPct": weight_summary.get("weight_warning_pct", default_weight_warn),
        "weightCriticalPct": weight_summary.get("weight_critical_pct", default_weight_crit),
        "weightUpdatedAt": weight_summary.get("weight_updated_at"),
        "weightDisplay": weight_summary.get("weight_display", "Not Calibrated"),
        "isCalibrated": weight_summary.get("is_calibrated", False),
        "loadCellConnected": weight_summary.get("load_cell_connected", False),
        "loadCellStatus": weight_summary.get("load_cell_status", "Load Cell Disconnected"),
        "rawCounts": weight_summary.get("raw_counts"),
        "signalOk": weight_summary.get("signal_ok", False),
        "weightStatus": weight_summary.get("status", "uncalibrated"),
        "tareOffset": weight_summary.get("tare_offset"),
        "scaleFactor": weight_summary.get("scale_factor"),
        "fillPercentage": round(float(fill_pct), 1),
        "fillAvailable": fill_available,
        "fillWarningPct": fill_warning_pct,
        "fillCriticalPct": fill_critical_pct,
        "fillUpdatedAt": fill_updated_at,
        "sensorStatus": sensor_status,
        "distanceCm": distance_cm,
        "emptyDistanceCm": empty_cm,
        "fullDistanceCm": full_cm,
    }


@router.get("/health")
async def health_check() -> Dict[str, str]:
    """Simple health probe for monitoring."""
    return {"status": "ok", "system": "Sortyx 2.0"}


@router.get("/diagnostics", response_model=HardwareDiagnosticReport)
async def get_hardware_diagnostics() -> HardwareDiagnosticReport:
    """Run non-destructive hardware connection & compatibility diagnostics."""
    return HardwareDiagnostics.run_full_diagnostics()


@router.get("/status", response_model=SystemStatusResponse)
async def get_system_status(request: Request) -> SystemStatusResponse:
    """Return current operational snapshot of the Sortyx system."""
    app_state = request.app.state
    sm = getattr(app_state, "state_machine", None)
    current_state = sm.current_state if sm else SystemState.IDLE

    ultrasonic = getattr(app_state, "ultrasonic_service", None)
    sensor_statuses = ultrasonic.sensor_statuses if ultrasonic else {}

    camera = getattr(app_state, "camera_service", None)
    camera_ok = camera.is_available() if camera else False

    servos = getattr(app_state, "servo_service", None)
    sim_mode = getattr(app_state.settings.app, "simulation_mode", True)
    servo_ctrl = getattr(servos, "controller", None) if servos else None
    servo_ok = (not sim_mode) and bool(servo_ctrl.is_connected if servo_ctrl is not None else servos is not None)

    ai_svc = getattr(app_state, "ai_service", None)
    gemini_quota = ai_svc.quota_status if ai_svc else {}
    provider_name = getattr(ai_svc, "provider_name", "CLOUD_RUN") if ai_svc else "CLOUD_RUN"
    model_name = getattr(ai_svc, "model_name", "sortyx-cloud-run") if ai_svc else "sortyx-cloud-run"

    return SystemStatusResponse(
        state=current_state,
        simulation_mode=getattr(app_state.settings.app, "simulation_mode", True),
        camera_available=camera_ok,
        servo_connected=servo_ok,
        sensor_statuses=sensor_statuses,
        gemini_quota=gemini_quota,
        ai_provider=provider_name,
        ai_model=model_name,
        version="2.0.0",
    )


@router.get("/camera/devices")
async def get_camera_devices(request: Request) -> List[Dict[str, Any]]:
    """Return all detected video capture devices and whether external/active."""
    camera = getattr(request.app.state, "camera_service", None)
    active_idx = getattr(camera, "_index", 0) if camera else 0
    return enumerate_cameras(active_index=active_idx)


@router.post("/camera/select")
async def select_camera_device(payload: CameraSelectRequest, request: Request) -> Dict[str, Any]:
    """Switch active camera device to specified index at runtime."""
    camera = _require_service(_get_state_service(request, "camera_service"), "Camera")
    if hasattr(camera, "switch_camera"):
        success = camera.switch_camera(payload.index)
        status_info = camera.get_status() if hasattr(camera, "get_status") else {}
        return {
            "status": "ok" if success else "failed",
            "index": payload.index,
            "connected": success,
            "camera_status": status_info,
        }
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Active camera backend does not support dynamic device switching",
    )


@router.post("/camera/reconnect")
async def reconnect_camera_device(request: Request) -> Dict[str, Any]:
    """Manually trigger camera reconnection."""
    camera = _require_service(_get_state_service(request, "camera_service"), "Camera")
    if hasattr(camera, "reconnect"):
        success = camera.reconnect()
        return {"status": "ok" if success else "failed", "connected": success}
    return {"status": "ok", "connected": camera.is_available()}


@router.get("/camera/status")
async def get_camera_status(request: Request) -> Dict[str, Any]:
    """Return current camera hardware and connection status."""
    camera = getattr(request.app.state, "camera_service", None)
    if not camera:
        return {"is_connected": False, "index": -1, "device_name": "None"}
    if hasattr(camera, "get_status"):
        return camera.get_status()
    return {
        "is_connected": camera.is_available(),
        "index": 0,
        "device_name": "Standard Camera",
    }


# Live preview is downscaled and rate-limited: a full-res 30fps MJPEG stream
# starved the event loop on the Pi and made the whole app feel laggy.
STREAM_MAX_WIDTH = 640


@router.get("/camera/stream")
async def camera_stream(request: Request) -> StreamingResponse:
    """Stream live camera feed (MJPEG).

    Frames are strictly temporary in memory and are never saved to disk.
    Stream continues uninterrupted during AI classification without freezing.
    """
    camera = getattr(request.app.state, "camera_service", None)

    async def frame_generator():
        while True:
            try:
                if not camera or not camera.is_available():
                    await asyncio.sleep(0.08)
                    continue

                frame = camera.read_frame()
                if frame is None:
                    await asyncio.sleep(0.033)
                    continue

                # Downscale before encoding: the browser display is smaller than the
                # full 1280x720 capture, and encoding full-res JPEGs at 30fps was
                # saturating the CPU and blocking the asyncio event loop (which also
                # delayed WebSocket updates and AI responses).
                h, w = frame.shape[:2]
                if w > STREAM_MAX_WIDTH:
                    scale = STREAM_MAX_WIDTH / w
                    frame = cv2.resize(frame, (STREAM_MAX_WIDTH, int(h * scale)), interpolation=cv2.INTER_AREA)

                # Encode off the event loop so other coroutines keep running smoothly
                ret, jpeg = await asyncio.to_thread(
                    cv2.imencode, ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70]
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A transient camera/OpenCV failure must not kill the MJPEG stream.
                logger.warning("MJPEG frame generation failed, retrying: %s", exc)
                await asyncio.sleep(0.2)
                continue

            if ret:
                data = jpeg.tobytes()
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(data)).encode("ascii") + b"\r\n\r\n"
                    + data
                    + b"\r\n"
                )
            await asyncio.sleep(0.066)  # ~15 FPS is plenty for a preview feed

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, pre-check=0, post-check=0, max-age=0",
            "Pragma": "no-cache",
            "Connection": "close",
        },
    )


@router.get("/camera/captured")
async def get_captured_frame(request: Request) -> Response:
    """Return the currently frozen in-memory JPEG frame, or latest camera frame."""
    sorting = getattr(request.app.state, "sorting_service", None)
    if sorting and sorting.frozen_frame_bytes:
        return Response(
            content=sorting.frozen_frame_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    # Fallback to latest live camera frame if no frozen frame is cached
    camera = getattr(request.app.state, "camera_service", None)
    if camera and camera.is_available():
        frame = camera.read_frame()
        if frame is not None:
            ret, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ret:
                return Response(
                    content=buf.tobytes(),
                    media_type="image/jpeg",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                )
    raise HTTPException(status_code=404, detail="No captured frame available")


@router.get("/bins")
async def get_bins(request: Request) -> List[Dict[str, Any]]:
    """Return real-time fill level, sensor status, and load-cell weight for each bin."""
    weight_svc = getattr(request.app.state, "weight_service", None)
    ultrasonic_svc = getattr(request.app.state, "ultrasonic_service", None)
    settings = getattr(request.app.state, "settings", None)

    bins_info = [
        (BinId.GLASS_METAL, 1, "glass_metal", "Glass/Metal", "Bin 1 – Glass/Metal"),
        (BinId.RECYCLABLE, 2, "recyclable", "Recyclable", "Bin 2 – Recyclable"),
        (BinId.NON_RECYCLABLE, 3, "non_recyclable", "Non-Recyclable", "Bin 3 – Non-Recyclable"),
    ]

    return [
        _build_bin_payload(bin_id, num, cat, name, title, weight_svc, ultrasonic_svc, settings)
        for bin_id, num, cat, name, title in bins_info
    ]


@router.get("/stats/today", response_model=DailyStats)
async def get_today_stats(request: Request) -> DailyStats:
    """Return count of items segregated today (IST calendar day)."""
    supabase = _get_state_service(request, "supabase_service")
    if supabase:
        return await supabase.get_today_stats()
    return DailyStats()


@router.post("/servo/{bin_id}/open")
async def open_bin(bin_id: str, request: Request) -> Dict[str, Any]:
    """Manually command a servo to open (for testing / calibration)."""
    bin_enum = _parse_bin_id(bin_id)
    servos = _require_service(_get_state_service(request, "servo_service"), "Servo")
    success = await servos.open_bin(bin_enum)
    return {"bin": bin_id, "opened": success}


@router.post("/servo/{bin_id}/close")
async def close_bin(bin_id: str, request: Request) -> Dict[str, Any]:
    """Manually command a servo to close."""
    bin_enum = _parse_bin_id(bin_id)
    servos = _require_service(_get_state_service(request, "servo_service"), "Servo")
    success = await servos.close_bin(bin_enum)
    return {"bin": bin_id, "closed": success}


@router.post("/emergency-stop")
async def emergency_stop(request: Request) -> Dict[str, str]:
    """Safety override: Immediately close all bin lids and abort ongoing movements."""
    servos = getattr(request.app.state, "servo_service", None)
    if servos:
        await servos.close_all_bins()

    sm = getattr(request.app.state, "state_machine", None)
    if sm:
        await sm.transition_to(SystemState.IDLE)

    logger.warning("Emergency stop triggered via REST API.")
    return {"status": "emergency_stop_executed", "message": "All bins closed."}


# ---------------------------------------------------------------------------
# Hardware Preflight & Weight Monitoring Endpoints
# ---------------------------------------------------------------------------


class WeightCalibrateRequest(BaseModel):
    known_weight_g: float = Field(..., gt=0.0, description="Reference mass in grams placed on load cell")


@router.get("/hardware/validation")
async def get_hardware_validation(request: Request) -> Dict[str, Any]:
    """Return pre-flight 10-step hardware validation and pin assignment status."""
    from app.hardware.startup_validator import HardwareStartupValidator

    settings = getattr(request.app.state, "settings", None)
    report = HardwareStartupValidator.run_preflight_checks(
        settings=settings,
        strict_refuse_on_conflict=False,
    )
    return report.model_dump(mode="json")


@router.get("/hardware/weight/status")
async def get_weight_status(request: Request) -> Dict[str, Any]:
    """Return live status and weights for all HX711 load cells."""
    weight_svc = _require_service(_get_state_service(request, "weight_service"), "Weight")
    return weight_svc.get_all_weights_summary()


@router.post("/hardware/weight/{bin_id}/tare")
async def tare_load_cell(bin_id: str, request: Request) -> Dict[str, Any]:
    """Trigger zero-offset tare calibration for specified bin's HX711 load cell."""
    bin_enum = _parse_bin_id(bin_id)
    weight_svc = _require_service(_get_state_service(request, "weight_service"), "Weight")
    offset = await weight_svc.tare_bin(bin_enum)
    return {
        "bin": bin_id,
        "tare_offset": offset,
        "success": offset is not None,
    }


@router.post("/hardware/weight/{bin_id}/calibrate")
async def calibrate_load_cell(
    bin_id: str,
    payload: WeightCalibrateRequest,
    request: Request,
) -> Dict[str, Any]:
    """Calculate and store scale factor given a known reference mass placed on load cell."""
    bin_enum = _parse_bin_id(bin_id)
    weight_svc = _require_service(_get_state_service(request, "weight_service"), "Weight")
    scale = await weight_svc.calibrate_bin(bin_enum, payload.known_weight_g)
    return {
        "bin": bin_id,
        "scale_factor": scale,
        "known_weight_g": payload.known_weight_g,
        "success": scale is not None,
    }


# ---------------------------------------------------------------------------
# Voice Guidance Host Playback Fallback (Kiosk Autoplay Safety)
# ---------------------------------------------------------------------------


class AudioPlayRequest(BaseModel):
    clip: Optional[str] = Field(
        default=None,
        pattern=r"^[a-z0-9_]+$",
        description="Pre-generated static audio clip key (without .mp3)",
    )
    text: Optional[str] = Field(
        default=None,
        max_length=500,
        description="Optional fallback text for neural voice synthesis",
    )


@router.post("/audio/play")
async def play_host_audio(payload: AudioPlayRequest) -> Dict[str, Any]:
    """Play a pre-generated soothing female MP3 clip on the Pi host audio sink."""
    if not payload.clip and not payload.text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either 'clip' or 'text' must be provided.",
        )
    try:
        return await play_audio_clip(clip=payload.clip, text=payload.text)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/audio/stop")
async def stop_host_audio() -> Dict[str, Any]:
    """Stop any currently playing host voiceover clip."""
    stopped = await stop_audio_playback()
    return {"status": "stopped", "had_active": stopped}


# ---------------------------------------------------------------------------
# MQTT ingestion status
# ---------------------------------------------------------------------------


@router.get("/mqtt/status")
async def mqtt_ingestion_status(request: Request) -> Dict[str, Any]:
    """Report MQTT ingestion health and the last device message received."""
    svc = _get_state_service(request, "mqtt_service")
    if not svc:
        return {"enabled": False, "started": False, "message": "MQTT service not initialized."}
    return {
        "enabled": bool(getattr(svc, "_settings", None) and svc._settings.enabled),
        "started": getattr(svc, "_started", False),
        "broker": f"{svc._settings.broker_host}:{svc._settings.broker_port}" if svc._settings else None,
        "topic_prefix": svc._settings.topic_prefix if svc._settings else None,
        "message_count": svc.message_count,
        "last_device_id": svc.last_device_id,
        "last_message_at": svc.last_message_at,
    }
