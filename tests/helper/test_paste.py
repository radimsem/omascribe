"""Unit tests for private stdin clipboard paste."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from omascribed import paste


def test_paste_text_uses_stdin_never_argv(monkeypatch: Any) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in ("wl-copy", "hyprctl") else None

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(paste.shutil, "which", fake_which)
    monkeypatch.setattr(paste.subprocess, "run", fake_run)
    monkeypatch.setattr(paste.time, "sleep", lambda _: None)

    secret_transcript = "my private dictated sentence"
    paste.paste_text(secret_transcript)

    assert len(calls) == 2
    wl_cmd, wl_kwargs = calls[0]
    assert wl_cmd == ["wl-copy"]
    assert secret_transcript not in wl_cmd
    assert wl_kwargs["input"] == secret_transcript
    assert wl_kwargs["text"] is True

    hypr_cmd, _ = calls[1]
    assert hypr_cmd == ["hyprctl", "dispatch", "o.universal_paste"]
    assert secret_transcript not in hypr_cmd
