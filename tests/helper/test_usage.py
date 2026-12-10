"""Unit tests for Omarchy Agents panel ElevenLabs usage collector."""

from __future__ import annotations

import urllib.error
from pathlib import Path

from omascribed.config import DEFAULT_CONFIG
from omascribed.usage import build_usage_record, write_usage_record


def test_build_usage_record_formats_monthly_percentage_and_preserves_stale(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")  # type: ignore[attr-defined]
    out = tmp_path / "elevenlabs.json"

    rec = build_usage_record(
        DEFAULT_CONFIG,
        force=True,
        output_path=out,
        fetcher=lambda _k: {
            "tier": "creator",
            "character_count": 10000,
            "character_limit": 200000,
            "next_character_count_reset_unix": 1798969138,
        },
    )
    assert rec["ready"] is True
    assert rec["limitsStale"] is False
    assert rec["tierLabel"] == "Creator"
    assert rec["balance"] is None
    assert rec["limits"][0]["label"] == "Monthly"
    assert rec["limits"][0]["percent"] == 0.05
    assert "95.0% left (190,000 / 200,000 credits) · 5.0% used" == rec["accountName"]
    write_usage_record(rec, out)

    def _boom(_k: str) -> dict[str, object]:
        raise urllib.error.URLError("offline")

    stale = build_usage_record(DEFAULT_CONFIG, force=True, output_path=out, fetcher=_boom)
    assert stale["limitsStale"] is True
    assert stale["retryAdvised"] is True
    assert stale["limits"][0]["percent"] == 0.05
