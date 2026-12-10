"""Unit tests for daemon cancel and pause/resume session transitions."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from omascribed.audio import VoiceAnalyzer
from omascribed.config import DEFAULT_CONFIG
from omascribed.daemon import ActiveSession, OmascribeDaemon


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
    assert daemon._last_frame["chip"] == "Paused · Alt+P"
