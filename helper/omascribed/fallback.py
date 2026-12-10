"""Local Hex fallback and failed-audio retention."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from .audio import write_pcm16_wav
from .config import ensure_private_dir, state_dir


def failed_audio_dir(base_state: Path | None = None) -> Path:
    return (base_state or state_dir()) / "failed-audio"


def save_failed_pcm(
    cfg: dict[str, Any],
    pcm_bytes: bytes,
    *,
    base_state: Path | None = None,
) -> Path | None:
    keep = int(cfg["ux"].get("keep_failed_recordings", 20))
    if keep <= 0 or not pcm_bytes:
        return None
    dest_dir = ensure_private_dir(failed_audio_dir(base_state))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"dictation-{stamp}.wav"
    write_pcm16_wav(
        pcm_bytes,
        dest,
        sample_rate=int(cfg["audio"].get("sample_rate", 16000)),
        channels=int(cfg["audio"].get("channels", 1)),
    )
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    saved = sorted(dest_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in saved[keep:]:
        old.unlink(missing_ok=True)
    return dest


def fallback_transcribe_hex(cfg: dict[str, Any], wav_path: Path) -> str | None:
    fb = cfg.get("fallback", {})
    if not fb.get("enabled", True) or fb.get("engine") != "hex":
        return None
    if not shutil.which("hex"):
        return None
    hex_model = str(fb.get("hex_model") or "").strip()
    attempts: list[list[str]] = []
    if hex_model:
        attempts.append(["hex", "model", "transcribe", "--model", hex_model, str(wav_path)])
    attempts.append(["hex", "model", "transcribe", str(wav_path)])
    for cmd in attempts:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            text = (proc.stdout or "").strip()
            if proc.returncode == 0 and text:
                return text
        except Exception:
            continue
    return None
