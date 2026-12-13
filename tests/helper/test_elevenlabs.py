"""Unit tests for ElevenLabs WebSocket and batch multipart protocol."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from omascribed.config import DEFAULT_CONFIG, deep_merge
from omascribed.elevenlabs import (
    ElevenLabsError,
    RealtimeScribeSession,
    build_multipart_body,
    build_realtime_url,
    transcribe_batch_file,
    validate_elevenlabs_endpoint,
)


class FakeWebSocket:
    def __init__(self, incoming: list[dict[str, Any]]) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming = [json.dumps(m) for m in incoming]
        self.closed = False

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def close(self) -> None:
        self.closed = True

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        if not self._incoming:
            await asyncio.sleep(0.05)
            raise StopAsyncIteration
        return self._incoming.pop(0)


def test_build_realtime_url_includes_scribe_v3_live_and_pcm16k() -> None:
    url = build_realtime_url(DEFAULT_CONFIG)
    assert "model_id=scribe_v3_live" in url
    assert "audio_format=pcm_16000" in url
    assert "commit_strategy=manual" in url
    assert "no_verbatim=true" in url
    # General default is auto-detect (no language_code / secondary_languages forced)
    assert "language_code=" not in url
    assert "secondary_languages=" not in url


def test_build_realtime_url_inherits_primary_language_and_respects_auto() -> None:
    bilingual_cfg = deep_merge(
        DEFAULT_CONFIG,
        {
            "api": {
                "language_code": "eng",
                "secondary_language_codes": ["ces"],
                "realtime_language_code": "",
            }
        },
    )
    inherited_url = build_realtime_url(bilingual_cfg)
    assert "language_code=eng" in inherited_url
    assert "secondary_languages=ces" in inherited_url

    auto_cfg = deep_merge(bilingual_cfg, {"api": {"realtime_language_code": "auto"}})
    auto_url = build_realtime_url(auto_cfg)
    assert "language_code=" not in auto_url
    assert "secondary_languages=" not in auto_url


def test_build_multipart_body_repeats_secondary_language_and_keyterms() -> None:
    body, ctype = build_multipart_body(
        [
            ("model_id", "scribe_v3"),
            ("language_code", "eng"),
            ("secondary_language_codes", "ces"),
            ("keyterms", "FlowChart"),
            ("keyterms", "Caflou"),
        ],
        "file",
        "clip.ogg",
        "audio/ogg",
        b"OggS",
    )
    assert "multipart/form-data; boundary=" in ctype
    assert b'name="secondary_language_codes"\r\n\r\nces' in body
    assert b'name="keyterms"\r\n\r\nFlowChart' in body
    assert b'name="keyterms"\r\n\r\nCaflou' in body


async def test_realtime_session_streams_updates_and_commits() -> None:
    fake_ws = FakeWebSocket(
        [
            {"message_type": "session_started"},
            {"message_type": "keyterms_updated", "keyterm_count": 2},
            {"message_type": "partial_transcript", "text": "check flow chart"},
            {"message_type": "committed_transcript", "text": "check FlowChart"},
        ]
    )

    async def fake_connect(url: str, **kwargs: Any) -> FakeWebSocket:
        assert kwargs["additional_headers"]["xi-api-key"] == "test-key"
        return fake_ws

    seen: list[tuple[str, str]] = []
    sess = RealtimeScribeSession(
        DEFAULT_CONFIG,
        ["FlowChart", "Caflou"],
        on_update=lambda c, p: seen.append((c, p)),
        api_key="test-key",
        connect_fn=fake_connect,
    )
    await sess.start()
    await sess.send_pcm(b"\x00\x01" * 2048, has_speech=True)
    await asyncio.sleep(0.02)
    final = await sess.finish()

    assert final == "check FlowChart"
    assert sess.keyterms_accepted == 2
    assert sess.keyterms_rejected_reason is None
    assert fake_ws.sent[0]["message_type"] == "update_keyterms"
    assert fake_ws.sent[0]["keyterms"] == ["FlowChart", "Caflou"]
    assert any(m.get("message_type") == "input_audio_chunk" and "audio_base_64" in m for m in fake_ws.sent)
    assert seen[-1] == ("check FlowChart", "")


async def test_realtime_session_skips_commit_on_silent_tail_and_logs_rejection() -> None:
    fake_ws = FakeWebSocket(
        [
            {"message_type": "session_started"},
            {"message_type": "keyterms_update_rejected", "reason": "too_many_terms"},
        ]
    )

    async def fake_connect(url: str, **kwargs: Any) -> FakeWebSocket:
        return fake_ws

    sess = RealtimeScribeSession(
        DEFAULT_CONFIG,
        ["skill"],
        api_key="test-key",
        connect_fn=fake_connect,
    )
    await sess.start()
    # Only silence sent (has_speech=False) -> finish() must not force a commit=True
    await sess.send_pcm(b"\x00\x00" * 512, has_speech=False)
    await asyncio.sleep(0.02)
    final = await sess.finish()

    assert final == ""
    assert sess.keyterms_rejected_reason == "too_many_terms"
    assert not any(m.get("commit") is True for m in fake_ws.sent)


async def test_realtime_session_buffers_pre_connect_audio_and_replays() -> None:
    fake_ws = FakeWebSocket(
        [
            {"message_type": "session_started"},
            {"message_type": "committed_transcript", "text": "hello early"},
        ]
    )

    async def fake_connect(url: str, **kwargs: Any) -> FakeWebSocket:
        await asyncio.sleep(0.02)
        return fake_ws

    sess = RealtimeScribeSession(
        DEFAULT_CONFIG,
        [],
        api_key="test-key",
        connect_fn=fake_connect,
    )
    start_task = asyncio.create_task(sess.start())
    # Send PCM before WebSocket connects -> must be buffered and replayed
    await sess.send_pcm(b"\x01\x02" * 2048, has_speech=True)
    await start_task
    assert sess.connected is True
    assert any(m.get("message_type") == "input_audio_chunk" for m in fake_ws.sent)
    final = await sess.finish()
    assert final == "hello early"


async def test_realtime_session_close_during_connect_prevents_socket_leak() -> None:
    fake_ws = FakeWebSocket([])
    gate = asyncio.Event()

    async def slow_connect(url: str, **kwargs: Any) -> FakeWebSocket:
        await gate.wait()
        return fake_ws

    sess = RealtimeScribeSession(
        DEFAULT_CONFIG,
        [],
        api_key="test-key",
        connect_fn=slow_connect,
    )
    start_task = asyncio.create_task(sess.start())
    await asyncio.sleep(0.01)
    await sess.close()
    gate.set()
    await start_task
    assert fake_ws.closed is True
    assert sess.connected is False


def test_validate_elevenlabs_endpoint_enforces_tls_and_host(tmp_path: Any) -> None:
    assert (
        validate_elevenlabs_endpoint(
            "https://api.elevenlabs.io/v1/speech-to-text",
            allowed_schemes=("https",),
        )
        == "https://api.elevenlabs.io/v1/speech-to-text"
    )
    assert (
        validate_elevenlabs_endpoint(
            "wss://api.eu.residency.elevenlabs.io/v1/speech-to-text/realtime",
            allowed_schemes=("wss",),
        )
        == "wss://api.eu.residency.elevenlabs.io/v1/speech-to-text/realtime"
    )

    for bad_url in (
        "http://api.elevenlabs.io/v1/speech-to-text",
        "https://evil.example.com/v1/speech-to-text",
        "https://api.elevenlabs.io.evil.com/v1/speech-to-text",
        "https://user:pass@api.elevenlabs.io/v1/speech-to-text",
    ):
        with pytest.raises(ElevenLabsError):
            validate_elevenlabs_endpoint(bad_url, allowed_schemes=("https",))

    # Batch upload refuses untrusted endpoint before making any network request
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFF")
    bad_cfg = deep_merge(
        DEFAULT_CONFIG,
        {
            "api": {"batch_endpoint": "http://api.elevenlabs.io/v1/speech-to-text"},
            "audio": {"encode_opus": False},
        },
    )
    with pytest.raises(ElevenLabsError):
        transcribe_batch_file(bad_cfg, wav, [], api_key="test-key")

    bad_rt_cfg = deep_merge(
        DEFAULT_CONFIG,
        {"api": {"realtime_endpoint": "ws://api.elevenlabs.io/v1/speech-to-text/realtime"}},
    )
    with pytest.raises(ElevenLabsError):
        build_realtime_url(bad_rt_cfg)
