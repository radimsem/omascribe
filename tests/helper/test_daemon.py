"""Unit tests for daemon cancel and pause/resume session transitions."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from omascribed.audio import VoiceAnalyzer
from omascribed.config import DEFAULT_CONFIG, deep_merge
from omascribed.daemon import ActiveSession, OmascribeDaemon, format_fallback_model_label


class DummyCapture:
    def __init__(self) -> None:
        self.stopped = False

    async def start(self) -> None:
        self.stopped = False

    async def read_chunk(self) -> bytes:
        return b""

    async def stop(self) -> None:
        self.stopped = True


class DummyRealtime:
    def __init__(self, text: str = "hello world") -> None:
        self._text = text
        self.error: str | None = None
        self.closed = False
        self.finished = False

    async def finish(self) -> str:
        self.finished = True
        self.closed = True
        return self._text

    async def close(self) -> None:
        self.closed = True


async def test_cancel_discards_session_and_clears_active_marker(tmp_path: Path) -> None:
    daemon = OmascribeDaemon(rdir=tmp_path)
    cap = DummyCapture()
    rt = DummyRealtime("should not paste")
    sess = ActiveSession(
        cfg=DEFAULT_CONFIG,
        mode="streaming",
        project_name="flowchart",
        keyterms=[],
        chip="flowchart · EN/CS",
        started_monotonic=time.monotonic(),
        capture=cap,  # type: ignore[arg-type]
        analyzer=VoiceAnalyzer(),
        realtime=rt,  # type: ignore[arg-type]
    )
    daemon._session = sess
    daemon._phase = "listening"
    daemon._set_active_marker(True)
    assert daemon.active_marker_path.exists()

    resp = await daemon.cancel_dictation()
    assert resp["ok"] is True
    assert resp["phase"] == "cancelled"
    assert daemon._session is None
    assert cap.stopped is True
    assert rt.closed is True
    assert rt.finished is False
    assert not daemon.active_marker_path.exists()
    assert daemon._last_frame["phase"] == "cancelled"
    assert daemon._last_frame["pasted"] is False


async def test_pause_commits_prefix_and_stops_capture(tmp_path: Path) -> None:
    daemon = OmascribeDaemon(rdir=tmp_path)
    cap = DummyCapture()
    rt = DummyRealtime("First sentence.")
    sess = ActiveSession(
        cfg=DEFAULT_CONFIG,
        mode="streaming",
        project_name="flowchart",
        keyterms=[],
        chip="flowchart · EN/CS",
        started_monotonic=time.monotonic(),
        capture=cap,  # type: ignore[arg-type]
        analyzer=VoiceAnalyzer(),
        realtime=rt,  # type: ignore[arg-type]
    )
    daemon._session = sess
    daemon._phase = "listening"
    daemon._set_active_marker(True)

    resp: dict[str, Any] = await daemon.pause_dictation()
    assert resp["ok"] is True
    assert resp["phase"] == "paused"
    assert sess.paused is True
    assert sess.committed_prefix == "First sentence."
    assert sess.realtime is None
    assert cap.stopped is True
    assert daemon.active_marker_path.exists()
    assert daemon._last_frame["phase"] == "paused"
    assert daemon._last_frame["chip"] == "Paused"
    assert daemon._last_frame["chip_code"] == "paused"


async def test_stop_drains_tail_audio_before_stopping_capture(tmp_path: Path) -> None:
    class StreamingCapture(DummyCapture):
        def __init__(self) -> None:
            super().__init__()
            self.chunks_served = 0

        async def read_chunk(self) -> bytes:
            await asyncio.sleep(0.015)
            self.chunks_served += 1
            return b"\x00\x10" * 512

    class RecordingRealtime(DummyRealtime):
        def __init__(self) -> None:
            super().__init__("final word captured")
            self.received_chunks = 0

        async def send_pcm(self, pcm_bytes: bytes, *, has_speech: bool = True) -> None:
            self.received_chunks += 1

    daemon = OmascribeDaemon(rdir=tmp_path)
    cfg = deep_merge(DEFAULT_CONFIG, {"audio": {"tail_drain_ms": 60, "min_duration_ms": 10}})
    cap = StreamingCapture()
    rt = RecordingRealtime()
    sess = ActiveSession(
        cfg=cfg,
        mode="streaming",
        project_name="omascribe",
        keyterms=[],
        chip="omascribe · EN/CS",
        started_monotonic=time.monotonic(),
        capture=cap,  # type: ignore[arg-type]
        analyzer=VoiceAnalyzer(),
        realtime=rt,  # type: ignore[arg-type]
    )
    daemon._session = sess
    daemon._phase = "listening"
    sess.pump_task = asyncio.create_task(daemon._audio_pump(sess))

    resp = await daemon.stop_dictation(print_only=True)
    assert resp["ok"] is True
    assert resp["text"] == "final word captured"
    assert cap.stopped is True
    assert rt.received_chunks >= 2


async def test_start_ignored_while_finalizing(tmp_path: Path) -> None:
    daemon = OmascribeDaemon(rdir=tmp_path)
    daemon._finalizing = True
    daemon._phase = "transcribing"
    resp = await daemon.start_dictation()
    assert resp["ok"] is True
    assert resp["phase"] == "transcribing"
    assert daemon._session is None


async def test_dead_microphone_emits_mic_error(tmp_path: Path) -> None:
    daemon = OmascribeDaemon(rdir=tmp_path)
    cap = DummyCapture()  # read_chunk() immediately returns b"" (EOF)
    sess = ActiveSession(
        cfg=DEFAULT_CONFIG,
        mode="streaming",
        project_name="omascribe",
        keyterms=[],
        chip="omascribe · AUTO",
        started_monotonic=time.monotonic(),
        capture=cap,  # type: ignore[arg-type]
        analyzer=VoiceAnalyzer(),
    )
    daemon._session = sess
    daemon._phase = "listening"
    daemon._set_active_marker(True)

    await daemon._audio_pump(sess)
    assert daemon._session is None
    assert daemon._phase == "error"
    assert daemon._last_frame["error_code"] == "mic"
    assert daemon._last_frame["audio_saved"] is False
    assert not daemon.active_marker_path.exists()


def test_format_fallback_model_label() -> None:
    assert format_fallback_model_label({"fallback": {"hex_model": "parakeet_v3"}}) == "Parakeet v3"
    assert format_fallback_model_label({"fallback": {"hex_model": "whisper-large-v3"}}) == "Whisper Large v3"
    assert format_fallback_model_label({"fallback": {"hex_model": ""}}) == "Hex"


async def test_run_demo_refused_while_dictation_active_or_non_idle(tmp_path: Path) -> None:
    daemon = OmascribeDaemon(rdir=tmp_path)
    daemon._phase = "listening"
    resp = await daemon.run_demo("auto")
    assert resp == {"ok": False, "error": "dictation active"}
    assert daemon._demo_task is None

    daemon._phase = "idle"
    daemon._finalizing = True
    resp2 = await daemon.run_demo("done")
    assert resp2 == {"ok": False, "error": "dictation active"}
    assert daemon._demo_task is None
