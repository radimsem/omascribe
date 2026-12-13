"""ElevenLabs Scribe v3 Live (WebSocket) and Batch (REST) transcription clients."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import websockets

from .audio import write_pcm16_wav
from .config import lookup_api_key

log = logging.getLogger(__name__)

MAX_BATCH_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PRE_CONNECT_BUFFER_BYTES = 160 * 1024  # ~5s @ 16kHz s16le mono


class ElevenLabsError(RuntimeError):
    """Structured ElevenLabs transcription error with a UI-friendly error kind."""

    def __init__(self, message: str, *, kind: str = "network") -> None:
        super().__init__(message)
        self.kind = kind


def classify_error_kind(exc: BaseException | str) -> str:
    if isinstance(exc, ElevenLabsError):
        return exc.kind
    msg = str(exc).lower()
    if any(tok in msg for tok in ("api key", "keyring", "secret-tool", "auth", "401", "403", "unauthorized")):
        return "auth"
    if any(tok in msg for tok in ("quota", "rate_limited", "rate limit", "429", "402", "credits")):
        return "quota"
    return "network"


def validate_elevenlabs_endpoint(url: str, *, allowed_schemes: tuple[str, ...]) -> str:
    """Enforce TLS and an ElevenLabs-owned host before sending audio or credentials."""
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        expected = "/".join(allowed_schemes)
        raise ElevenLabsError(
            f"Refusing non-TLS ElevenLabs endpoint (expected {expected}): {url}",
            kind="network",
        )
    if parsed.username is not None or parsed.password is not None:
        raise ElevenLabsError("Refusing ElevenLabs endpoint with embedded credentials", kind="network")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host != "api.elevenlabs.io" and not host.endswith(".elevenlabs.io"):
        raise ElevenLabsError(
            f"Refusing untrusted ElevenLabs endpoint host: {host or '(empty)'}",
            kind="network",
        )
    return url.strip()


def build_realtime_url(cfg: dict[str, Any]) -> str:
    api = cfg["api"]
    base = validate_elevenlabs_endpoint(
        str(api.get("realtime_endpoint", "wss://api.elevenlabs.io/v1/speech-to-text/realtime")),
        allowed_schemes=("wss",),
    )
    model_id = str(api.get("realtime_model_id", "scribe_v3_live"))
    commit_strategy = str(api.get("commit_strategy", "manual")).strip().lower()
    if commit_strategy not in ("manual", "vad", "turn_prediction"):
        commit_strategy = "manual"
    params: list[tuple[str, str]] = [
        ("model_id", model_id),
        ("audio_format", "pcm_16000"),
        ("commit_strategy", commit_strategy),
        ("no_verbatim", "true" if api.get("no_verbatim", True) else "false"),
    ]
    rt_lang = str(api.get("realtime_language_code") or "").strip()
    if not rt_lang:
        rt_lang = str(api.get("language_code") or "").strip()
    if rt_lang and rt_lang.lower() != "auto":
        params.append(("language_code", rt_lang))
        if model_id == "scribe_v3_live":
            for sec in api.get("secondary_language_codes") or []:
                sec_str = str(sec).strip()
                if sec_str and sec_str.lower() != "auto" and sec_str != rt_lang:
                    params.append(("secondary_languages", sec_str))
    query = urllib.parse.urlencode(params)
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{query}"


def build_multipart_body(
    fields: list[tuple[str, str]],
    file_field: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
) -> tuple[bytes, str]:
    boundary = f"----Omascribe{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(f"{value}\r\n".encode())
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _maybe_encode_opus(cfg: dict[str, Any], wav_path: Path) -> tuple[Path, str, bool]:
    if not cfg["audio"].get("encode_opus", True) or not shutil.which("ffmpeg"):
        return wav_path, "audio/wav", False
    ogg_path = wav_path.with_suffix(".ogg")
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(wav_path),
            "-c:a",
            "libopus",
            "-b:a",
            "32k",
            "-application",
            "voip",
            str(ogg_path),
        ],
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode == 0 and ogg_path.is_file() and ogg_path.stat().st_size > 0:
        return ogg_path, "audio/ogg", True
    ogg_path.unlink(missing_ok=True)
    return wav_path, "audio/wav", False


def transcribe_batch_file(
    cfg: dict[str, Any],
    audio_path: Path,
    keyterms: list[str],
    *,
    api_key: str | None = None,
) -> str:
    """Synchronous batch transcription via POST /v1/speech-to-text (scribe_v3)."""
    key = api_key or lookup_api_key(cfg)
    upload_path, mime_type, delete_upload = _maybe_encode_opus(cfg, audio_path)
    try:
        audio_bytes = upload_path.read_bytes()
        api_cfg = cfg["api"]
        model_id = str(api_cfg.get("batch_model_id", "scribe_v3"))
        fields: list[tuple[str, str]] = [
            ("model_id", model_id),
            ("tag_audio_events", "true" if api_cfg.get("tag_audio_events", False) else "false"),
            ("timestamps_granularity", str(api_cfg.get("timestamps_granularity", "none"))),
            ("no_verbatim", "true" if api_cfg.get("no_verbatim", True) else "false"),
        ]
        lang = str(api_cfg.get("language_code") or "").strip()
        if lang and lang.lower() != "auto":
            fields.append(("language_code", lang))
        if model_id == "scribe_v3":
            for sec in api_cfg.get("secondary_language_codes") or []:
                sec_str = str(sec).strip()
                if sec_str and sec_str != lang:
                    fields.append(("secondary_language_codes", sec_str))
        for term in keyterms:
            fields.append(("keyterms", term))

        body, content_type = build_multipart_body(
            fields,
            "file",
            upload_path.name,
            mime_type,
            audio_bytes,
        )
        endpoint = validate_elevenlabs_endpoint(
            str(api_cfg.get("batch_endpoint", "https://api.elevenlabs.io/v1/speech-to-text")),
            allowed_schemes=("https",),
        )
        req = urllib.request.Request(
            endpoint,
            data=body,
            method="POST",
            headers={
                "xi-api-key": key,
                "Content-Type": content_type,
                "Accept": "application/json",
            },
        )
        timeout = float(api_cfg.get("timeout_secs", 45))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BATCH_RESPONSE_BYTES + 1)
            if len(raw) > MAX_BATCH_RESPONSE_BYTES:
                raise ElevenLabsError("ElevenLabs response exceeded size limit", kind="network")
            payload = json.loads(raw.decode("utf-8"))
        return str(payload.get("text") or "").strip()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = exc.read(4096).decode("utf-8", errors="replace")[:200]
            parsed = json.loads(err_body)
            detail = str(parsed.get("detail") or err_body)
        except Exception:
            detail = f"HTTP {exc.code}"
        kind = "auth" if exc.code in (401, 403) else ("quota" if exc.code in (402, 429) else "network")
        raise ElevenLabsError(f"ElevenLabs API error ({exc.code}): {detail}", kind=kind) from None
    except urllib.error.URLError as exc:
        raise ElevenLabsError(f"Network error: {exc.reason}", kind="network") from None
    finally:
        if delete_upload:
            upload_path.unlink(missing_ok=True)


def transcribe_batch_pcm(
    cfg: dict[str, Any],
    pcm_bytes: bytes,
    keyterms: list[str],
    *,
    api_key: str | None = None,
) -> str:
    with tempfile.TemporaryDirectory(prefix="omascribe-") as tmp:
        wav_path = Path(tmp) / "dictation.wav"
        write_pcm16_wav(
            pcm_bytes,
            wav_path,
            sample_rate=int(cfg["audio"].get("sample_rate", 16000)),
            channels=int(cfg["audio"].get("channels", 1)),
        )
        return transcribe_batch_file(cfg, wav_path, keyterms, api_key=api_key)


class RealtimeScribeSession:
    """Async WebSocket session for ElevenLabs `scribe_v3_live`."""

    def __init__(
        self,
        cfg: dict[str, Any],
        keyterms: list[str],
        *,
        on_update: Callable[[str, str], None] | None = None,
        api_key: str | None = None,
        connect_fn: Any = websockets.connect,
    ) -> None:
        self.cfg = cfg
        model_id = str(cfg["api"].get("realtime_model_id", "scribe_v3_live"))
        max_term_len = 20 if model_id == "scribe_v2_realtime" else 50
        cleaned_terms: list[str] = []
        seen_terms: set[str] = set()
        for raw in keyterms:
            term = str(raw).strip()
            if not term or len(term) > max_term_len:
                continue
            key = term.casefold()
            if key in seen_terms:
                continue
            seen_terms.add(key)
            cleaned_terms.append(term)
        self.keyterms = cleaned_terms
        self.on_update = on_update
        self._api_key = api_key
        self._connect_fn = connect_fn
        self._ws: Any = None
        self._recv_task: asyncio.Task[None] | None = None
        self._committed_parts: list[str] = []
        self._partial: str = ""
        self._session_started = asyncio.Event()
        self._commit_event = asyncio.Event()
        self._has_uncommitted_speech: bool = False
        self._connected: bool = False
        self._closed: bool = False
        self._pre_connect_buf: list[tuple[bytes, bool]] = []
        self._pre_connect_bytes: int = 0
        self.keyterms_accepted: int | None = None
        self.keyterms_rejected_reason: str | None = None
        self._error: str | None = None
        self._error_kind: str | None = None
        self._sample_rate = int(cfg["audio"].get("sample_rate", 16000))
        self._send_buf = bytearray()
        # Batch PCM into ~96 ms chunks (~3072 bytes @ 16kHz s16 mono) for WebSocket efficiency
        self._ws_chunk_bytes = int(self._sample_rate * 2 * 0.096)

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def committed_text(self) -> str:
        return " ".join(part for part in self._committed_parts if part).strip()

    @property
    def partial_text(self) -> str:
        return self._partial.strip()

    @property
    def full_text(self) -> str:
        parts = [self.committed_text, self.partial_text]
        return " ".join(p for p in parts if p).strip()

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def error_kind(self) -> str | None:
        return self._error_kind

    async def start(self) -> None:
        if self._closed:
            return
        try:
            key = self._api_key or lookup_api_key(self.cfg)
        except Exception as exc:
            self._error = str(exc)
            self._error_kind = classify_error_kind(exc)
            raise
        url = build_realtime_url(self.cfg)
        ws = await asyncio.wait_for(
            self._connect_fn(
                url,
                additional_headers={"xi-api-key": key},
                ping_interval=15,
                ping_timeout=10,
                max_size=2 * 1024 * 1024,
            ),
            timeout=8.0,
        )
        if self._closed:
            try:
                await ws.close()
            except Exception:
                pass
            return
        self._ws = ws
        self._recv_task = asyncio.create_task(self._recv_loop())
        try:
            await asyncio.wait_for(self._session_started.wait(), timeout=1.5)
        except TimeoutError:
            log.debug("Timed out waiting for session_started before sending keyterms")
        if self._closed:
            await self.close()
            return
        if self.keyterms and self._ws and not self._error:
            await self._ws.send(
                json.dumps(
                    {
                        "message_type": "update_keyterms",
                        "keyterms": self.keyterms,
                    }
                )
            )
        self._connected = True
        if self._pre_connect_buf and not self._closed and not self._error:
            buffered = self._pre_connect_buf
            self._pre_connect_buf = []
            self._pre_connect_bytes = 0
            for chunk, speech in buffered:
                await self.send_pcm(chunk, has_speech=speech)

    async def send_pcm(self, pcm_bytes: bytes, *, has_speech: bool = True) -> None:
        if self._closed or self._error or not pcm_bytes:
            return
        if not self._connected or not self._ws:
            self._pre_connect_buf.append((pcm_bytes, has_speech))
            self._pre_connect_bytes += len(pcm_bytes)
            while self._pre_connect_bytes > MAX_PRE_CONNECT_BUFFER_BYTES and self._pre_connect_buf:
                old_chunk, _ = self._pre_connect_buf.pop(0)
                self._pre_connect_bytes -= len(old_chunk)
            return
        if has_speech:
            self._has_uncommitted_speech = True
        self._send_buf.extend(pcm_bytes)
        if len(self._send_buf) < self._ws_chunk_bytes:
            return
        payload_bytes = bytes(self._send_buf)
        self._send_buf.clear()
        await self._send_chunk(payload_bytes, commit=False)

    async def _send_chunk(self, pcm_bytes: bytes, *, commit: bool) -> None:
        if not self._ws:
            return
        msg = {
            "message_type": "input_audio_chunk",
            "audio_base_64": base64.b64encode(pcm_bytes).decode("ascii"),
            "commit": commit,
            "sample_rate": self._sample_rate,
        }
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as exc:
            self._error = f"WebSocket send failed: {exc}"

    async def finish(self) -> str:
        if not self._ws or not self._connected:
            await self.close()
            return self.full_text
        try:
            tail = bytes(self._send_buf)
            self._send_buf.clear()
            should_commit = bool(self._partial or self._has_uncommitted_speech)
            if should_commit:
                self._commit_event.clear()
                await self._send_chunk(tail, commit=True)
                wait_secs = float(self.cfg["api"].get("commit_wait_secs", 2.0))
                try:
                    await asyncio.wait_for(self._commit_event.wait(), timeout=wait_secs)
                except TimeoutError:
                    pass
        finally:
            await self.close()
        return self.full_text

    async def close(self) -> None:
        self._closed = True
        self._connected = False
        self._pre_connect_buf.clear()
        self._pre_connect_bytes = 0
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        if self._recv_task is not None:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except (asyncio.CancelledError, Exception):
                pass
            self._recv_task = None

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for raw in ws:
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                mtype = str(msg.get("message_type") or msg.get("type") or "")
                if mtype == "session_started":
                    self._session_started.set()
                elif mtype == "keyterms_updated":
                    self.keyterms_accepted = int(msg.get("keyterm_count", len(self.keyterms)))
                    log.info("ElevenLabs realtime accepted %d keyterms", self.keyterms_accepted)
                elif mtype == "keyterms_update_rejected":
                    reason = str(msg.get("reason") or msg.get("error") or msg.get("message") or "unknown")
                    self.keyterms_rejected_reason = reason
                    log.warning("ElevenLabs realtime rejected keyterms update: %s", reason)
                elif mtype == "partial_transcript":
                    text = str(msg.get("text") or "").strip()
                    if text != self._partial:
                        self._partial = text
                        if self.on_update:
                            self.on_update(self.committed_text, self.partial_text)
                elif mtype in ("committed_transcript", "committed_transcript_with_timestamps"):
                    text = str(msg.get("text") or "").strip()
                    if text:
                        self._committed_parts.append(text)
                    self._partial = ""
                    self._has_uncommitted_speech = False
                    self._commit_event.set()
                    if self.on_update:
                        self.on_update(self.committed_text, self.partial_text)
                elif mtype in (
                    "error",
                    "auth_error",
                    "quota_exceeded",
                    "input_error",
                    "transcriber_error",
                    "rate_limited",
                ):
                    detail = str(msg.get("error") or msg.get("message") or mtype)
                    self._error = detail
                    if mtype == "auth_error":
                        self._error_kind = "auth"
                    elif mtype in ("quota_exceeded", "rate_limited"):
                        self._error_kind = "quota"
                    else:
                        self._error_kind = classify_error_kind(detail)
                    log.warning("ElevenLabs realtime error (%s): %s", mtype, detail)
                    self._commit_event.set()
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._ws is not None and not self._closed:
                self._error = f"WebSocket closed: {exc}"
                self._error_kind = "network"
                self._commit_event.set()
