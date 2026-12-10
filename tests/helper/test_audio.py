"""Unit tests for PipeWire voice FFT analyzer and WAV serialization."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
from omascribed.audio import BAND_COUNT, VoiceAnalyzer, pcm16_duration_ms, write_pcm16_wav


def _sine_pcm16(freq_hz: float, duration_secs: float = 0.064, amp: float = 0.5, rate: int = 16000) -> bytes:
    t = np.arange(int(rate * duration_secs), dtype=np.float32) / rate
    sig = (amp * np.sin(2.0 * math.pi * freq_hz * t) * 32767.0).astype(np.int16)
    return sig.tobytes()


def test_silence_keeps_vad_false_and_breathing_baseline() -> None:
    analyzer = VoiceAnalyzer(sample_rate=16000, vad_threshold_db=-42.0)
    silence = np.zeros(512, dtype=np.int16).tobytes()
    frame = analyzer.analyze_pcm16(silence)
    assert frame.vad is False
    assert frame.rms_db <= -59.0
    assert len(frame.bands) == BAND_COUNT
    assert all(b == 0.07 for b in frame.bands)


def test_speech_tone_activates_vad_and_targets_expected_frequency_region() -> None:
    low_analyzer = VoiceAnalyzer(sample_rate=16000)
    low_frame = low_analyzer.analyze_pcm16(_sine_pcm16(200.0, amp=0.6))
    assert low_frame.vad is True
    assert low_frame.rms_db > -20.0
    assert sum(low_frame.bands[:4]) > sum(low_frame.bands[8:])

    high_analyzer = VoiceAnalyzer(sample_rate=16000)
    high_frame = high_analyzer.analyze_pcm16(_sine_pcm16(3500.0, amp=0.6))
    assert high_frame.vad is True
    assert sum(high_frame.bands[8:]) > sum(high_frame.bands[:4])


def test_write_pcm16_wav_and_duration(tmp_path: Path) -> None:
    pcm = _sine_pcm16(440.0, duration_secs=0.5)
    assert pcm16_duration_ms(pcm) == 500
    wav_path = write_pcm16_wav(pcm, tmp_path / "clip.wav")
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 8000
