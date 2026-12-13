"""Persistent async daemon for omascribe (hud.sock + ctl.sock + 15-min usage refresh)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audio import PipeWireCapture, VoiceAnalyzer, pcm16_duration_ms
from .cleanup import clean_transcript
from .config import (
    detect_project,
    ensure_private_dir,
    language_chip_tag,
    load_config,
    resolve_keyterms,
    runtime_dir,
)
from .elevenlabs import RealtimeScribeSession, classify_error_kind, transcribe_batch_pcm
from .fallback import fallback_transcribe_hex, save_failed_pcm
from .paste import paste_text
from .usage import refresh_usage

log = logging.getLogger(__name__)

DEMO_WORDS: list[tuple[str, int, str | None]] = [
    ("Can", 250, None),
    ("you", 430, None),
    ("check", 640, None),
    ("the", 900, None),
    ("WebSocket", 1080, "web socket"),
    ("handshake", 1450, None),
    ("in", 1850, None),
    ("omascribe", 2050, "alma scribe"),
    ("and", 2750, None),
    ("verify", 2960, None),
    ("the", 3350, None),
    ("keyterm", 3550, "key term"),
    ("cache", 4050, None),
    ("against", 4550, None),
    ("Quickshell?", 5000, "quick shell"),
    ("Then", 5900, None),
    ("open", 6150, None),
    ("a", 6420, None),
    ("short", 6560, None),
    ("pull", 6850, None),
    ("request", 7150, None),
    ("for", 7550, None),
    ("the", 7720, None),
    ("three", 7900, None),
    ("cleanups.", 8200, None),
]
DEMO_COMMITS: list[tuple[int, int]] = [(2650, 8), (3900, 12), (5650, 15), (7450, 21), (9200, 25)]


MAX_HUD_CLIENT_BUFFER_BYTES = 64 * 1024


def format_fallback_model_label(cfg: dict[str, Any]) -> str:
    raw = str(cfg.get("fallback", {}).get("hex_model") or "").strip()
    if not raw:
        return "Hex"
    parts = [p for p in raw.replace("-", "_").split("_") if p]
    if not parts:
        return "Hex"
    formatted = [p if p.lower().startswith("v") and p[1:].isdigit() else p.capitalize() for p in parts]
    return " ".join(formatted)


def format_error_text(error_code: str, *, audio_saved: bool) -> str:
    base_messages = {
        "auth": "ElevenLabs API key missing or rejected.",
        "quota": "ElevenLabs quota or rate limit reached.",
        "mic": "Microphone capture stopped unexpectedly.",
        "network": "ElevenLabs unreachable.",
    }
    base = base_messages.get(error_code, base_messages["network"])
    if audio_saved:
        return f"{base} Audio saved, run retry-last."
    return base


@dataclass
class ActiveSession:
    cfg: dict[str, Any]
    mode: str
    project_name: str | None
    keyterms: list[str]
    chip: str
    started_monotonic: float
    capture: PipeWireCapture
    analyzer: VoiceAnalyzer
    pcm_buffer: bytearray = field(default_factory=bytearray)
    realtime: RealtimeScribeSession | None = None
    connect_task: asyncio.Task[None] | None = None
    pump_task: asyncio.Task[None] | None = None
    committed_prefix: str = ""
    committed: str = ""
    partial: str = ""
    realtime_failed: bool = False
    realtime_error_kind: str | None = None
    paused: bool = False
    draining: bool = False
    pause_started_monotonic: float = 0.0
    paused_total_secs: float = 0.0

    def full_committed(self) -> str:
        parts = [self.committed_prefix.strip(), self.committed.strip()]
        return " ".join(p for p in parts if p).strip()

    def elapsed_ms(self) -> int:
        now = self.pause_started_monotonic if self.paused else time.monotonic()
        return max(0, int((now - self.started_monotonic - self.paused_total_secs) * 1000))


class OmascribeDaemon:
    def __init__(self, rdir: Path | None = None) -> None:
        self.rdir = ensure_private_dir(rdir or runtime_dir())
        self.hud_sock_path = self.rdir / "hud.sock"
        self.ctl_sock_path = self.rdir / "ctl.sock"
        self.active_marker_path = self.rdir / "active"
        self.hud_clients: set[asyncio.StreamWriter] = set()
        self._lock = asyncio.Lock()
        self._session: ActiveSession | None = None
        self._finalizing: bool = False
        self._phase: str = "idle"
        self._demo_task: asyncio.Task[None] | None = None
        self._hide_task: asyncio.Task[None] | None = None
        self._last_frame: dict[str, Any] = self._make_idle_frame()
        self._hud_server: asyncio.AbstractServer | None = None
        self._ctl_server: asyncio.AbstractServer | None = None

    def _make_idle_frame(self) -> dict[str, Any]:
        return {
            "t": "frame",
            "v": 1,
            "phase": "idle",
            "shown": False,
            "mode": "streaming",
            "model": "scribe_v3_live",
            "elapsed_ms": 0,
            "fallback": False,
            "pasted": False,
            "chip": "",
            "chip_code": "",
            "fallback_model": "",
            "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.07] * 12},
            "transcript": {"committed": "", "partial": ""},
            "error": "",
            "error_code": "",
            "audio_saved": False,
        }

    def _broadcast_frame(self, frame: dict[str, Any]) -> None:
        self._last_frame = frame
        if not self.hud_clients:
            return
        raw = (json.dumps(frame, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        dead: list[asyncio.StreamWriter] = []
        for writer in self.hud_clients:
            if writer.is_closing():
                dead.append(writer)
                continue
            transport = writer.transport
            if transport is not None and transport.get_write_buffer_size() > MAX_HUD_CLIENT_BUFFER_BYTES:
                log.warning(
                    "Dropping slow HUD client (write buffer exceeded %d bytes)",
                    MAX_HUD_CLIENT_BUFFER_BYTES,
                )
                dead.append(writer)
                continue
            try:
                writer.write(raw)
            except Exception:
                dead.append(writer)
        for writer in dead:
            self.hud_clients.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()

    def _set_active_marker(self, active: bool) -> None:
        if active:
            try:
                self.active_marker_path.write_text("1\n", encoding="utf-8")
            except OSError:
                pass
        else:
            self.active_marker_path.unlink(missing_ok=True)

    def _cancel_hide(self) -> None:
        if self._hide_task and not self._hide_task.done():
            self._hide_task.cancel()
        self._hide_task = None

    def _schedule_hide(self, delay_secs: float) -> None:
        self._cancel_hide()

        async def _hide() -> None:
            try:
                await asyncio.sleep(delay_secs)
                if self._session is None:
                    self._phase = "idle"
                    self._broadcast_frame(self._make_idle_frame())
            except asyncio.CancelledError:
                pass

        self._hide_task = asyncio.create_task(_hide())

    async def start_dictation(self) -> dict[str, Any]:
        async with self._lock:
            if self._session is not None or self._finalizing:
                return {"ok": True, "phase": self._phase}
            if self._demo_task and not self._demo_task.done():
                self._demo_task.cancel()
            self._cancel_hide()

            cfg = load_config()
            mode = str(cfg["api"].get("mode", "streaming")).lower()
            if mode not in ("streaming", "batch"):
                mode = "streaming"

            project_name, project_dir = await asyncio.to_thread(detect_project, cfg)
            resolved_project, keyterms = resolve_keyterms(cfg, project_name, project_dir)
            lang_tag = language_chip_tag(cfg)
            chip = f"{resolved_project} · {lang_tag}" if resolved_project else lang_tag

            sample_rate = int(cfg["audio"].get("sample_rate", 16000))
            channels = int(cfg["audio"].get("channels", 1))
            vad_db = float(cfg["audio"].get("vad_threshold_db", -42.0))

            capture = PipeWireCapture(sample_rate=sample_rate, channels=channels, chunk_ms=32)
            await capture.start()
            analyzer = VoiceAnalyzer(sample_rate=sample_rate, vad_threshold_db=vad_db)

            sess = ActiveSession(
                cfg=cfg,
                mode=mode,
                project_name=resolved_project,
                keyterms=keyterms,
                chip=chip,
                started_monotonic=time.monotonic(),
                capture=capture,
                analyzer=analyzer,
            )
            self._session = sess
            self._phase = "listening"
            self._set_active_marker(True)

            self._broadcast_frame(
                {
                    "t": "frame",
                    "v": 1,
                    "phase": "listening",
                    "shown": True,
                    "mode": mode,
                    "model": cfg["api"].get("realtime_model_id" if mode == "streaming" else "batch_model_id"),
                    "elapsed_ms": 0,
                    "fallback": False,
                    "pasted": False,
                    "chip": chip,
                    "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.07] * 12},
                    "transcript": {"committed": "", "partial": ""},
                    "error": "",
                }
            )

            if mode == "streaming":
                self._start_realtime_for(sess)

            sess.pump_task = asyncio.create_task(self._audio_pump(sess))
            return {"ok": True, "phase": "listening", "project": resolved_project, "keyterms": len(keyterms)}

    def _start_realtime_for(self, sess: ActiveSession) -> None:
        strip_fillers = bool(sess.cfg.get("text", {}).get("strip_fillers", True))

        def _on_transcript(committed: str, partial: str) -> None:
            if self._session is not sess or sess.paused:
                return
            sess.committed = clean_transcript(committed, enabled=strip_fillers)
            sess.partial = clean_transcript(partial, enabled=strip_fillers)
            frame = dict(self._last_frame)
            frame["transcript"] = {"committed": sess.full_committed(), "partial": sess.partial}
            frame["elapsed_ms"] = sess.elapsed_ms()
            self._broadcast_frame(frame)

        sess.realtime = RealtimeScribeSession(sess.cfg, sess.keyterms, on_update=_on_transcript)
        sess.connect_task = asyncio.create_task(self._connect_realtime(sess))

    async def _connect_realtime(self, sess: ActiveSession) -> None:
        rt = sess.realtime
        if not rt:
            return
        try:
            await rt.start()
        except asyncio.CancelledError:
            await rt.close()
            raise
        except Exception as exc:
            log.warning("Realtime Scribe connect failed; will use batch/fallback on stop: %s", exc)
            sess.realtime_failed = True
            sess.realtime_error_kind = classify_error_kind(exc)
            await rt.close()
            if sess.realtime is rt:
                sess.realtime = None

    async def _stop_connect_task(self, sess: ActiveSession) -> None:
        task = sess.connect_task
        sess.connect_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _audio_pump(self, sess: ActiveSession) -> None:
        try:
            while self._session is sess or sess.draining:
                chunk = await sess.capture.read_chunk()
                if not chunk:
                    if self._session is sess and not sess.paused and not sess.draining:
                        await self._handle_capture_died(sess)
                    break
                sess.pcm_buffer.extend(chunk)
                af = sess.analyzer.analyze_pcm16(chunk)
                if sess.realtime and not sess.realtime_failed:
                    await sess.realtime.send_pcm(chunk, has_speech=af.vad)
                elapsed_ms = sess.elapsed_ms()
                self._broadcast_frame(
                    {
                        "t": "frame",
                        "v": 1,
                        "phase": "listening",
                        "shown": True,
                        "mode": sess.mode,
                        "model": sess.cfg["api"].get(
                            "realtime_model_id" if sess.mode == "streaming" else "batch_model_id"
                        ),
                        "elapsed_ms": elapsed_ms,
                        "fallback": False,
                        "pasted": False,
                        "chip": sess.chip,
                        "chip_code": "",
                        "fallback_model": "",
                        "audio": {
                            "rms_db": af.rms_db,
                            "peak": af.peak,
                            "env": af.env,
                            "vad": af.vad,
                            "bands": af.bands,
                        },
                        "transcript": {"committed": sess.full_committed(), "partial": sess.partial},
                        "error": "",
                        "error_code": "",
                        "audio_saved": False,
                    }
                )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.warning("Audio pump stopped: %s", exc)

    async def _handle_capture_died(self, sess: ActiveSession) -> None:
        async with self._lock:
            if self._session is not sess:
                return
            self._session = None
            self._set_active_marker(False)
        log.warning("Microphone capture (pw-record) ended unexpectedly")
        await self._stop_connect_task(sess)
        if sess.realtime is not None:
            await sess.realtime.close()
            sess.realtime = None
        await sess.capture.stop()
        self._phase = "error"
        self._broadcast_frame(
            {
                "t": "frame",
                "v": 1,
                "phase": "error",
                "shown": True,
                "mode": sess.mode,
                "model": sess.cfg["api"].get("realtime_model_id", "scribe_v3_live"),
                "elapsed_ms": sess.elapsed_ms(),
                "fallback": False,
                "pasted": False,
                "chip": "",
                "chip_code": "",
                "fallback_model": "",
                "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                "transcript": {"committed": "", "partial": ""},
                "error": format_error_text("mic", audio_saved=False),
                "error_code": "mic",
                "audio_saved": False,
            }
        )
        self._schedule_hide(3.5)

    async def cancel_dictation(self) -> dict[str, Any]:
        async with self._lock:
            sess = self._session
            if sess is None:
                self._set_active_marker(False)
                return {"ok": True, "phase": self._phase}
            self._session = None
            self._set_active_marker(False)

        await sess.capture.stop()
        await self._stop_connect_task(sess)
        if sess.pump_task:
            sess.pump_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sess.pump_task
        if sess.realtime is not None:
            await sess.realtime.close()
            sess.realtime = None

        self._phase = "cancelled"
        self._broadcast_frame(
            {
                "t": "frame",
                "v": 1,
                "phase": "cancelled",
                "shown": True,
                "mode": sess.mode,
                "model": sess.cfg["api"].get("realtime_model_id", "scribe_v3_live"),
                "elapsed_ms": sess.elapsed_ms(),
                "fallback": False,
                "pasted": False,
                "chip": "Cancelled",
                "chip_code": "cancelled",
                "fallback_model": "",
                "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                "transcript": {"committed": "", "partial": ""},
                "error": "",
                "error_code": "",
                "audio_saved": False,
            }
        )
        self._schedule_hide(0.35)
        return {"ok": True, "phase": "cancelled"}

    async def pause_dictation(self) -> dict[str, Any]:
        async with self._lock:
            sess = self._session
            if sess is None:
                return {"ok": True, "phase": self._phase}

            if not sess.paused:
                tail_drain_ms = max(0, int(sess.cfg["audio"].get("tail_drain_ms", 200)))
                if sess.pump_task and tail_drain_ms > 0:
                    await asyncio.sleep(tail_drain_ms / 1000.0)
                sess.paused = True
                sess.pause_started_monotonic = time.monotonic()
                await sess.capture.stop()
                await self._stop_connect_task(sess)
                if sess.pump_task:
                    sess.pump_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await sess.pump_task
                    sess.pump_task = None

                # Commit pre-pause speech and close WS so no credits burn or idle-timeout while paused.
                if sess.realtime is not None:
                    try:
                        seg = await sess.realtime.finish()
                        if seg:
                            parts = [sess.committed_prefix.strip(), seg.strip()]
                            sess.committed_prefix = " ".join(p for p in parts if p).strip()
                    except Exception:
                        pass
                    sess.realtime = None
                elif sess.committed or sess.partial:
                    parts = [sess.committed_prefix.strip(), sess.committed.strip(), sess.partial.strip()]
                    sess.committed_prefix = " ".join(p for p in parts if p).strip()

                sess.committed = ""
                sess.partial = ""
                self._phase = "paused"
                self._broadcast_frame(
                    {
                        "t": "frame",
                        "v": 1,
                        "phase": "paused",
                        "shown": True,
                        "mode": sess.mode,
                        "model": sess.cfg["api"].get("realtime_model_id", "scribe_v3_live"),
                        "elapsed_ms": sess.elapsed_ms(),
                        "fallback": False,
                        "pasted": False,
                        "chip": "Paused",
                        "chip_code": "paused",
                        "fallback_model": "",
                        "audio": {
                            "rms_db": -60.0,
                            "peak": 0.0,
                            "env": 0.0,
                            "vad": False,
                            "bands": [0.0] * 12,
                        },
                        "transcript": {"committed": sess.committed_prefix, "partial": ""},
                        "error": "",
                        "error_code": "",
                        "audio_saved": False,
                    }
                )
                return {"ok": True, "phase": "paused"}

            # Resume from paused state
            sess.paused_total_secs += max(0.0, time.monotonic() - sess.pause_started_monotonic)
            sess.paused = False
            sample_rate = int(sess.cfg["audio"].get("sample_rate", 16000))
            channels = int(sess.cfg["audio"].get("channels", 1))
            vad_db = float(sess.cfg["audio"].get("vad_threshold_db", -42.0))
            sess.capture = PipeWireCapture(sample_rate=sample_rate, channels=channels, chunk_ms=32)
            await sess.capture.start()
            sess.analyzer = VoiceAnalyzer(sample_rate=sample_rate, vad_threshold_db=vad_db)
            if sess.mode == "streaming" and not sess.realtime_failed:
                self._start_realtime_for(sess)
            sess.pump_task = asyncio.create_task(self._audio_pump(sess))
            self._phase = "listening"
            self._broadcast_frame(
                {
                    "t": "frame",
                    "v": 1,
                    "phase": "listening",
                    "shown": True,
                    "mode": sess.mode,
                    "model": sess.cfg["api"].get(
                        "realtime_model_id" if sess.mode == "streaming" else "batch_model_id"
                    ),
                    "elapsed_ms": sess.elapsed_ms(),
                    "fallback": False,
                    "pasted": False,
                    "chip": sess.chip,
                    "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.07] * 12},
                    "transcript": {"committed": sess.committed_prefix, "partial": ""},
                    "error": "",
                }
            )
            return {"ok": True, "phase": "listening"}

    async def stop_dictation(self, *, print_only: bool = False) -> dict[str, Any]:
        async with self._lock:
            sess = self._session
            if sess is None:
                self._set_active_marker(False)
                return {"ok": True, "text": "", "fallback": False}
            tail_drain_ms = max(0, int(sess.cfg["audio"].get("tail_drain_ms", 200)))
            if not sess.paused and sess.pump_task and tail_drain_ms > 0:
                sess.draining = True
            self._finalizing = True
            self._session = None
            self._set_active_marker(False)

        try:
            return await self._finalize_session(sess, tail_drain_ms=tail_drain_ms, print_only=print_only)
        except Exception as exc:
            log.exception("Unexpected error finalizing dictation: %s", exc)
            err_code = classify_error_kind(exc)
            self._phase = "error"
            self._broadcast_frame(
                {
                    "t": "frame",
                    "v": 1,
                    "phase": "error",
                    "shown": True,
                    "mode": sess.mode,
                    "model": sess.cfg["api"].get("batch_model_id", "scribe_v3"),
                    "elapsed_ms": sess.elapsed_ms(),
                    "fallback": False,
                    "pasted": False,
                    "chip": "",
                    "chip_code": "",
                    "fallback_model": "",
                    "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                    "transcript": {"committed": "", "partial": ""},
                    "error": format_error_text(err_code, audio_saved=False),
                    "error_code": err_code,
                    "audio_saved": False,
                }
            )
            self._schedule_hide(3.5)
            return {"ok": False, "error": str(exc), "text": "", "fallback": False}
        finally:
            self._finalizing = False

    async def _finalize_session(
        self,
        sess: ActiveSession,
        *,
        tail_drain_ms: int,
        print_only: bool,
    ) -> dict[str, Any]:
        if not sess.paused:
            if sess.draining:
                await asyncio.sleep(tail_drain_ms / 1000.0)
                sess.draining = False
            await sess.capture.stop()
            if sess.pump_task:
                sess.pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await sess.pump_task

        await self._stop_connect_task(sess)

        pcm_bytes = bytes(sess.pcm_buffer)
        sample_rate = int(sess.cfg["audio"].get("sample_rate", 16000))
        channels = int(sess.cfg["audio"].get("channels", 1))
        min_ms = int(sess.cfg["audio"].get("min_duration_ms", 250))
        duration_ms = pcm16_duration_ms(pcm_bytes, sample_rate=sample_rate, channels=channels)
        elapsed_ms = sess.elapsed_ms()

        if duration_ms < min_ms and not sess.committed_prefix:
            if sess.realtime:
                await sess.realtime.close()
            self._phase = "idle"
            self._broadcast_frame(self._make_idle_frame())
            return {"ok": True, "text": "", "fallback": False}

        self._phase = "transcribing"
        self._broadcast_frame(
            {
                "t": "frame",
                "v": 1,
                "phase": "transcribing",
                "shown": True,
                "mode": sess.mode,
                "model": sess.cfg["api"].get("batch_model_id", "scribe_v3"),
                "elapsed_ms": elapsed_ms,
                "fallback": False,
                "pasted": False,
                "chip": "Finalizing",
                "chip_code": "finalizing",
                "fallback_model": "",
                "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                "transcript": {"committed": sess.full_committed(), "partial": sess.partial},
                "error": "",
                "error_code": "",
                "audio_saved": False,
            }
        )

        text = sess.committed_prefix.strip()
        used_fallback = False
        err_msg = ""
        err_code = sess.realtime_error_kind or "network"

        batch_polish = bool(sess.cfg["api"].get("batch_polish", False))
        need_batch = sess.mode == "batch" or sess.realtime_failed or batch_polish
        if sess.realtime is None and not text:
            need_batch = True

        if sess.realtime is not None:
            rt = sess.realtime
            if not getattr(rt, "connected", True):
                await rt.close()
                need_batch = True
            else:
                try:
                    live_text = await rt.finish()
                    if rt.error:
                        err_msg = rt.error
                        err_code = getattr(rt, "error_kind", None) or classify_error_kind(rt.error)
                        need_batch = True
                    elif live_text:
                        parts = [text, live_text.strip()]
                        text = " ".join(p for p in parts if p).strip()
                except Exception as exc:
                    err_msg = str(exc)
                    err_code = classify_error_kind(exc)
                    need_batch = True

        if need_batch:
            try:
                batch_text = await asyncio.to_thread(transcribe_batch_pcm, sess.cfg, pcm_bytes, sess.keyterms)
                if batch_text:
                    text = batch_text
                    err_msg = ""
            except Exception as exc:
                err_msg = str(exc)
                err_code = classify_error_kind(exc)

        saved_wav: Path | None = None
        if not text and err_msg:
            with contextlib.suppress(Exception):
                saved_wav = save_failed_pcm(sess.cfg, pcm_bytes)
            if saved_wav is not None:
                fb_text = await asyncio.to_thread(fallback_transcribe_hex, sess.cfg, saved_wav)
                if fb_text:
                    text = fb_text
                    used_fallback = True
                    err_msg = ""

        if err_msg and not text:
            audio_saved = saved_wav is not None
            self._phase = "error"
            self._broadcast_frame(
                {
                    "t": "frame",
                    "v": 1,
                    "phase": "error",
                    "shown": True,
                    "mode": sess.mode,
                    "model": sess.cfg["api"].get("batch_model_id", "scribe_v3"),
                    "elapsed_ms": elapsed_ms,
                    "fallback": False,
                    "pasted": False,
                    "chip": "",
                    "chip_code": "",
                    "fallback_model": "",
                    "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                    "transcript": {"committed": "", "partial": ""},
                    "error": format_error_text(err_code, audio_saved=audio_saved),
                    "error_code": err_code,
                    "audio_saved": audio_saved,
                }
            )
            self._schedule_hide(3.5)
            return {"ok": False, "error": err_msg, "text": "", "fallback": False}

        strip_fillers = bool(sess.cfg.get("text", {}).get("strip_fillers", True))
        if text:
            text = clean_transcript(text, enabled=strip_fillers)

        if not text:
            self._phase = "idle"
            self._broadcast_frame(self._make_idle_frame())
            return {"ok": True, "text": "", "fallback": False}

        if not print_only:
            await asyncio.to_thread(paste_text, text)

        fb_label = format_fallback_model_label(sess.cfg) if used_fallback else ""
        self._phase = "done"
        self._broadcast_frame(
            {
                "t": "frame",
                "v": 1,
                "phase": "done",
                "shown": True,
                "mode": sess.mode,
                "model": str(sess.cfg.get("fallback", {}).get("hex_model") or "hex")
                if used_fallback
                else sess.cfg["api"].get("realtime_model_id", "scribe_v3_live"),
                "elapsed_ms": elapsed_ms,
                "fallback": used_fallback,
                "pasted": True,
                "chip": f"Local · {fb_label}" if used_fallback else "Pasted",
                "chip_code": "fallback" if used_fallback else "pasted",
                "fallback_model": fb_label,
                "audio": {"rms_db": -60.0, "peak": 0.0, "env": 0.0, "vad": False, "bands": [0.0] * 12},
                "transcript": {"committed": text, "partial": ""},
                "error": "",
                "error_code": "",
                "audio_saved": False,
            }
        )
        # Approved design: Done holds for 650 ms, then exits cleanly with no desktop notification.
        self._schedule_hide(0.65 if not used_fallback else 1.4)

        if sess.cfg["ux"].get("refresh_usage", True) and not used_fallback:
            asyncio.create_task(self._refresh_usage_safe(sess.cfg, force=False))

        return {"ok": True, "text": text, "fallback": used_fallback}

    async def _refresh_usage_safe(
        self, cfg: dict[str, Any] | None = None, *, force: bool = False
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(refresh_usage, cfg, force=force)
        except Exception as exc:
            log.debug("Usage refresh failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    async def run_demo(self, state: str = "auto") -> dict[str, Any]:
        if self._session is not None or self._finalizing or self._phase != "idle":
            return {"ok": False, "error": "dictation active"}
        if self._demo_task and not self._demo_task.done():
            self._demo_task.cancel()
        self._cancel_hide()

        async def _sim() -> None:
            try:
                if state in ("error", "fallback", "done", "transcribing", "idle", "paused", "cancelled"):
                    frame = self._make_idle_frame()
                    frame["shown"] = True
                    if state == "error":
                        frame["phase"] = "error"
                        frame["error"] = format_error_text("network", audio_saved=True)
                        frame["error_code"] = "network"
                        frame["audio_saved"] = True
                    elif state == "paused":
                        frame["phase"] = "paused"
                        frame["chip"] = "Paused"
                        frame["chip_code"] = "paused"
                        frame["transcript"]["committed"] = (
                            "Can you check the WebSocket handshake in omascribe?"
                        )
                    elif state == "cancelled":
                        frame["phase"] = "cancelled"
                        frame["chip"] = "Cancelled"
                        frame["chip_code"] = "cancelled"
                    elif state == "fallback":
                        frame["phase"] = "done"
                        frame["fallback"] = True
                        frame["pasted"] = True
                        frame["chip"] = "Local · Parakeet v3"
                        frame["chip_code"] = "fallback"
                        frame["fallback_model"] = "Parakeet v3"
                        frame["transcript"]["committed"] = (
                            "Can you check the WebSocket handshake in omascribe?"
                        )
                    elif state == "done":
                        frame["phase"] = "done"
                        frame["pasted"] = True
                        frame["chip"] = "Pasted"
                        frame["chip_code"] = "pasted"
                        frame["transcript"]["committed"] = (
                            "Can you check the WebSocket handshake in omascribe?"
                        )
                    elif state == "transcribing":
                        frame["phase"] = "transcribing"
                        frame["chip"] = "Finalizing"
                        frame["transcript"]["committed"] = (
                            "Can you check the WebSocket handshake in omascribe"
                        )
                        frame["transcript"]["partial"] = "and verify the keyterm cache"
                    else:
                        frame["phase"] = "listening"
                        frame["chip"] = "omascribe · EN"
                    self._broadcast_frame(frame)
                    await asyncio.sleep(3.5)
                    self._broadcast_frame(self._make_idle_frame())
                    return

                # Full auto sequence mirroring sim.js (~12s)
                t0 = time.monotonic()
                while True:
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    if elapsed_ms < 1200:
                        # Silent breathing
                        self._broadcast_frame(
                            {
                                "t": "frame",
                                "v": 1,
                                "phase": "listening",
                                "shown": True,
                                "mode": "streaming",
                                "model": "scribe_v3_live",
                                "elapsed_ms": elapsed_ms,
                                "fallback": False,
                                "pasted": False,
                                "chip": "omascribe · EN",
                                "audio": {
                                    "rms_db": -55.0,
                                    "peak": 0.05,
                                    "env": 0.0,
                                    "vad": False,
                                    "bands": [0.07] * 12,
                                },
                                "transcript": {"committed": "", "partial": ""},
                                "error": "",
                            }
                        )
                    elif elapsed_ms < 11600:
                        st = elapsed_ms - 1200
                        committed_n = 0
                        for cms, count in DEMO_COMMITS:
                            if st >= cms:
                                committed_n = count
                        c_words: list[str] = []
                        p_words: list[str] = []
                        for idx, (word, wms, guess) in enumerate(DEMO_WORDS):
                            if st < wms:
                                break
                            if idx < committed_n:
                                c_words.append(word)
                            else:
                                shown_w = guess if (guess and st < wms + 520) else word
                                p_words.append(shown_w)
                        env = 0.55 + 0.35 * math.sin(st * 0.012) * math.sin(st * 0.005)
                        bands = [
                            round(
                                max(0.05, min(1.0, env * (0.4 + 0.5 * abs(math.sin(st * 0.006 + i * 0.5))))),
                                4,
                            )
                            for i in range(12)
                        ]
                        self._broadcast_frame(
                            {
                                "t": "frame",
                                "v": 1,
                                "phase": "listening",
                                "shown": True,
                                "mode": "streaming",
                                "model": "scribe_v3_live",
                                "elapsed_ms": elapsed_ms,
                                "fallback": False,
                                "pasted": False,
                                "chip": "omascribe · EN",
                                "audio": {
                                    "rms_db": -22.0,
                                    "peak": 0.7,
                                    "env": round(env, 3),
                                    "vad": True,
                                    "bands": bands,
                                },
                                "transcript": {"committed": " ".join(c_words), "partial": " ".join(p_words)},
                                "error": "",
                            }
                        )
                    elif elapsed_ms < 12400:
                        full = " ".join(w[0] for w in DEMO_WORDS)
                        self._broadcast_frame(
                            {
                                "t": "frame",
                                "v": 1,
                                "phase": "transcribing",
                                "shown": True,
                                "mode": "streaming",
                                "model": "scribe_v3_live",
                                "elapsed_ms": elapsed_ms,
                                "fallback": False,
                                "pasted": False,
                                "chip": "Finalizing",
                                "audio": {
                                    "rms_db": -60.0,
                                    "peak": 0.0,
                                    "env": 0.0,
                                    "vad": False,
                                    "bands": [0.0] * 12,
                                },
                                "transcript": {"committed": full, "partial": ""},
                                "error": "",
                            }
                        )
                    elif elapsed_ms < 13100:
                        full = " ".join(w[0] for w in DEMO_WORDS)
                        self._broadcast_frame(
                            {
                                "t": "frame",
                                "v": 1,
                                "phase": "done",
                                "shown": True,
                                "mode": "streaming",
                                "model": "scribe_v3_live",
                                "elapsed_ms": elapsed_ms,
                                "fallback": False,
                                "pasted": True,
                                "chip": "Pasted",
                                "audio": {
                                    "rms_db": -60.0,
                                    "peak": 0.0,
                                    "env": 0.0,
                                    "vad": False,
                                    "bands": [0.0] * 12,
                                },
                                "transcript": {"committed": full, "partial": ""},
                                "error": "",
                            }
                        )
                    else:
                        self._broadcast_frame(self._make_idle_frame())
                        break
                    await asyncio.sleep(0.033)
            except asyncio.CancelledError:
                pass

        self._demo_task = asyncio.create_task(_sim())
        return {"ok": True}

    async def _handle_hud_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.hud_clients.add(writer)
        try:
            # Push current frame immediately on connect
            writer.write((json.dumps(self._last_frame, separators=(",", ":")) + "\n").encode("utf-8"))
            await writer.drain()
            while not reader.at_eof():
                line = await reader.readline()
                if not line:
                    break
                with contextlib.suppress(Exception):
                    msg = json.loads(line.decode("utf-8"))
                    if msg.get("t") == "hello":
                        writer.write(
                            (json.dumps(self._last_frame, separators=(",", ":")) + "\n").encode("utf-8")
                        )
                        await writer.drain()
        except Exception:
            pass
        finally:
            self.hud_clients.discard(writer)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_ctl_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not line:
                return
            req = json.loads(line.decode("utf-8"))
            cmd = str(req.get("cmd") or "")
            if cmd == "start":
                resp = await self.start_dictation()
            elif cmd == "stop":
                resp = await self.stop_dictation(print_only=bool(req.get("print_only", False)))
            elif cmd == "cancel":
                resp = await self.cancel_dictation()
            elif cmd == "pause":
                resp = await self.pause_dictation()
            elif cmd == "toggle":
                if self._finalizing:
                    resp = {"ok": True, "phase": self._phase}
                elif self._session is not None:
                    resp = await self.stop_dictation(print_only=bool(req.get("print_only", False)))
                else:
                    resp = await self.start_dictation()
            elif cmd == "status":
                cfg = load_config()
                resp = {
                    "ok": True,
                    "phase": self._phase,
                    "hud_clients": len(self.hud_clients),
                    "mode": cfg["api"].get("mode", "streaming"),
                    "batch_polish": bool(cfg["api"].get("batch_polish", False)),
                }
            elif cmd == "demo":
                resp = await self.run_demo(str(req.get("state") or "auto"))
            elif cmd == "usage":
                rec = await self._refresh_usage_safe(force=bool(req.get("force", True)))
                resp = {"ok": True, "ready": rec.get("ready", False), "tierLabel": rec.get("tierLabel", "")}
            else:
                resp = {"ok": False, "error": f"Unknown command: {cmd}"}
            writer.write((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            with contextlib.suppress(Exception):
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _usage_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            cfg = load_config()
            interval = max(60, int(cfg["ux"].get("usage_refresh_secs", 900)))
            if cfg["ux"].get("refresh_usage", True):
                await self._refresh_usage_safe(cfg, force=False)
            await asyncio.sleep(interval)

    async def serve(self) -> None:
        for sock_path in (self.hud_sock_path, self.ctl_sock_path, self.active_marker_path):
            sock_path.unlink(missing_ok=True)
        self._hud_server = await asyncio.start_unix_server(
            self._handle_hud_client, path=str(self.hud_sock_path)
        )
        self._ctl_server = await asyncio.start_unix_server(
            self._handle_ctl_client, path=str(self.ctl_sock_path)
        )
        self.hud_sock_path.chmod(0o600)
        self.ctl_sock_path.chmod(0o600)

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop_event.set)

        usage_task = asyncio.create_task(self._usage_loop())
        log.info("omascribed listening on %s and %s", self.hud_sock_path, self.ctl_sock_path)
        try:
            async with self._hud_server, self._ctl_server:
                await stop_event.wait()
        finally:
            usage_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await usage_task
            for sock_path in (self.hud_sock_path, self.ctl_sock_path, self.active_marker_path):
                sock_path.unlink(missing_ok=True)


async def run_daemon() -> None:
    daemon = OmascribeDaemon()
    await daemon.serve()
