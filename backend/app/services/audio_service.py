"""
Sortyx 2.0 — Host Audio Playback & Natural Voice Synthesis Service.

Plays soothing female voice guidance clips (en-US-AvaNeural) directly on the
host PipeWire/PulseAudio sink when browser autoplay policies restrict
unattended kiosk audio, and stops active playback cleanly on preemption.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import hashlib
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from app.core.logging_config import get_logger

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AUDIO_DIRS = (
    _REPO_ROOT / "frontend" / "public" / "audio",
    _REPO_ROOT / "frontend" / "dist" / "audio",
)
_CACHE_DIR = Path(tempfile.gettempdir()) / "sortyx_audio_cache"
_VOICE_NAME = "en-US-AvaNeural"
_VOICE_RATE = "-6%"
_CLIP_PATTERN = re.compile(r"^[a-z0-9_]+$")
_PLAYBACK_TIMEOUT_SECONDS = 25.0

_audio_lock = asyncio.Lock()
_active_proc: Optional[asyncio.subprocess.Process] = None
_playback_token: int = 0
_recent_diagnostics: Deque[Dict[str, Any]] = deque(maxlen=25)


def _record_diagnostic(entry: Dict[str, Any]) -> None:
    """Record bounded structured telemetry for host audio playback troubleshooting."""
    _recent_diagnostics.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **entry,
        }
    )


def get_audio_diagnostics() -> List[Dict[str, Any]]:
    """Return recent host audio playback diagnostic events."""
    return list(_recent_diagnostics)


def _resolve_target_uid() -> int:
    """Resolve the active interactive Linux user ID for PulseAudio/PipeWire."""
    uid = getattr(os, "getuid", lambda: 1000)()
    if uid == 0:
        sudo_uid = os.environ.get("SUDO_UID")
        if sudo_uid and sudo_uid.isdigit():
            return int(sudo_uid)
    return uid


def _build_audio_env() -> Dict[str, str]:
    """Ensure PulseAudio/PipeWire environment variables are set for host audio."""
    env = os.environ.copy()
    uid = _resolve_target_uid()
    runtime_dir = env.get("XDG_RUNTIME_DIR")

    if not runtime_dir:
        candidate = f"/run/user/{uid}"
        if Path(f"{candidate}/pulse/native").exists():
            runtime_dir = candidate
        else:
            # Fallback for system services running under another UID when a user audio session exists
            run_user = Path("/run/user")
            if run_user.is_dir():
                for sub in sorted(run_user.iterdir()):
                    if sub.is_dir() and (sub / "pulse" / "native").exists():
                        runtime_dir = str(sub)
                        break
            if not runtime_dir:
                runtime_dir = candidate

    env["XDG_RUNTIME_DIR"] = runtime_dir
    if not env.get("PULSE_SERVER"):
        env["PULSE_SERVER"] = f"unix:{runtime_dir}/pulse/native"
    bus_path = f"{runtime_dir}/bus"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and Path(bus_path).exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_path}"
    return env


def _build_mpv_cmd(mpv_bin: str, file_path: Path) -> List[str]:
    return [
        mpv_bin,
        "--no-video",
        "--really-quiet",
        "--no-terminal",
        "--ao=pipewire,pulse,alsa",
        str(file_path),
    ]


def _build_ffplay_cmd(ffplay_bin: str, file_path: Path) -> List[str]:
    return [ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "quiet", str(file_path)]


def _build_mpg123_cmd(mpg123_bin: str, file_path: Path) -> List[str]:
    return [mpg123_bin, "-q", str(file_path)]


def _find_player_cmd(file_path: Path) -> Optional[List[str]]:
    """Return command argv for the primary installed headless audio player."""
    mpv = shutil.which("mpv") or ("/usr/bin/mpv" if Path("/usr/bin/mpv").exists() else None)
    if mpv:
        return _build_mpv_cmd(mpv, file_path)
    ffplay = shutil.which("ffplay") or ("/usr/bin/ffplay" if Path("/usr/bin/ffplay").exists() else None)
    if ffplay:
        return _build_ffplay_cmd(ffplay, file_path)
    mpg123 = shutil.which("mpg123") or ("/usr/bin/mpg123" if Path("/usr/bin/mpg123").exists() else None)
    if mpg123:
        return _build_mpg123_cmd(mpg123, file_path)
    return None


def _find_fallback_cmds(file_path: Path, failed_cmd: List[str]) -> List[List[str]]:
    """Return alternate headless audio players if the primary player fails on a sink."""
    failed_bin = Path(failed_cmd[0]).name if failed_cmd else ""
    candidates: List[List[str]] = []

    ffplay = shutil.which("ffplay") or ("/usr/bin/ffplay" if Path("/usr/bin/ffplay").exists() else None)
    if ffplay and Path(ffplay).name != failed_bin:
        candidates.append(_build_ffplay_cmd(ffplay, file_path))

    mpg123 = shutil.which("mpg123") or ("/usr/bin/mpg123" if Path("/usr/bin/mpg123").exists() else None)
    if mpg123 and Path(mpg123).name != failed_bin:
        candidates.append(_build_mpg123_cmd(mpg123, file_path))

    return candidates


def _find_static_clip(clip: str) -> Optional[Path]:
    """Resolve a validated clip name to a bundled MP3 file."""
    if not _CLIP_PATTERN.match(clip):
        raise ValueError(f"Invalid clip identifier: {clip}")
    filename = f"{clip}.mp3"
    for directory in _AUDIO_DIRS:
        candidate = directory / filename
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


async def _synthesize_text_clip(text: str) -> Optional[Path]:
    """Synthesize dynamic text with soothing female AvaNeural voice and cache as MP3."""
    normalized = text.strip()
    if not normalized:
        return None
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    cached = _CACHE_DIR / f"tts_{digest}.mp3"
    if cached.is_file() and cached.stat().st_size > 0:
        return cached

    tmp_path = _CACHE_DIR / f".tmp_{digest}_{os.getpid()}.mp3"
    try:
        import edge_tts

        communicate = edge_tts.Communicate(normalized, _VOICE_NAME, rate=_VOICE_RATE)
        await communicate.save(str(tmp_path))
        if tmp_path.is_file() and tmp_path.stat().st_size > 0:
            tmp_path.replace(cached)
            return cached
    except Exception as exc:
        logger.warning("Failed to synthesize neural TTS clip: %s", exc)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return None


async def _resolve_audio_path(clip: Optional[str], text: Optional[str]) -> Optional[Path]:
    """Resolve either a pre-generated static MP3 clip or dynamically synthesized text."""
    if clip:
        found = _find_static_clip(clip)
        if found is not None:
            return found
    if text:
        return await _synthesize_text_clip(text)
    return None


async def _terminate_active_proc() -> bool:
    """Stop any currently playing backend audio subprocess without blocking."""
    global _active_proc
    proc = _active_proc
    _active_proc = None
    if proc is None or proc.returncode is not None:
        return False
    try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), timeout=0.5)
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass
    except ProcessLookupError:
        pass
    return True


async def stop_audio_playback() -> bool:
    """Cancel any active backend audio playback immediately."""
    global _playback_token
    async with _audio_lock:
        _playback_token += 1
        return await _terminate_active_proc()


async def _run_player_cmd(
    cmd: List[str],
    clip: Optional[str],
) -> Dict[str, Any]:
    """Execute one headless player subprocess under preemption + timeout protection."""
    global _active_proc, _playback_token

    started_at = time.monotonic()
    env = _build_audio_env()

    async with _audio_lock:
        _playback_token += 1
        my_token = _playback_token
        await _terminate_active_proc()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _active_proc = proc

    timed_out = False
    stderr_bytes = b""
    try:
        _, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=_PLAYBACK_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        timed_out = True
        async with _audio_lock:
            if _active_proc is proc:
                await _terminate_active_proc()

    async with _audio_lock:
        if _active_proc is proc:
            _active_proc = None
        canceled = my_token != _playback_token

    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    player_name = Path(cmd[0]).name if cmd else "unknown"

    if canceled:
        _record_diagnostic(
            {
                "clip": clip,
                "player": player_name,
                "status": "canceled",
                "elapsed_ms": elapsed_ms,
            }
        )
        return {"status": "canceled", "completed": False, "clip": clip}

    if timed_out:
        logger.warning(
            "Host audio playback timed out after %.1fs (clip=%s, player=%s)",
            _PLAYBACK_TIMEOUT_SECONDS,
            clip,
            player_name,
        )
        _record_diagnostic(
            {
                "clip": clip,
                "player": player_name,
                "status": "timeout",
                "elapsed_ms": elapsed_ms,
            }
        )
        return {"status": "timeout", "completed": False, "clip": clip}

    if proc.returncode != 0:
        err = stderr_bytes.decode("utf-8", errors="ignore").strip()
        logger.warning(
            "Audio player %s exited with %s for clip=%s (%dms): %s",
            player_name,
            proc.returncode,
            clip,
            elapsed_ms,
            err[:240],
        )
        _record_diagnostic(
            {
                "clip": clip,
                "player": player_name,
                "status": "error",
                "returncode": proc.returncode,
                "elapsed_ms": elapsed_ms,
                "error": err[:240],
            }
        )
        return {
            "status": "error",
            "completed": False,
            "clip": clip,
            "returncode": proc.returncode,
        }

    logger.debug(
        "Host audio completed (clip=%s, player=%s, elapsed=%dms)",
        clip,
        player_name,
        elapsed_ms,
    )
    _record_diagnostic(
        {
            "clip": clip,
            "player": player_name,
            "status": "completed",
            "elapsed_ms": elapsed_ms,
        }
    )
    return {"status": "completed", "completed": True, "clip": clip}


async def play_audio_clip(
    clip: Optional[str] = None,
    text: Optional[str] = None,
) -> Dict[str, Any]:
    """Play a soothing female voice MP3 clip on the host audio sink and await completion."""
    audio_path = await _resolve_audio_path(clip, text)
    if audio_path is None:
        logger.warning("Audio clip unavailable (clip=%s, has_text=%s)", clip, bool(text))
        _record_diagnostic({"clip": clip, "status": "unavailable"})
        return {"status": "unavailable", "completed": False, "clip": clip}

    cmd = _find_player_cmd(audio_path)
    if cmd is None:
        logger.warning("No headless audio player (mpv/ffplay/mpg123) found on host.")
        _record_diagnostic({"clip": clip, "status": "no_player"})
        return {"status": "no_player", "completed": False, "clip": clip}

    result = await _run_player_cmd(cmd, clip)
    if result["status"] in ("completed", "canceled"):
        return result

    for fallback_cmd in _find_fallback_cmds(audio_path, cmd):
        logger.info(
            "Retrying clip=%s using fallback audio player %s",
            clip,
            Path(fallback_cmd[0]).name,
        )
        fallback_result = await _run_player_cmd(fallback_cmd, clip)
        if fallback_result["status"] in ("completed", "canceled"):
            return fallback_result
        result = fallback_result

    return result
