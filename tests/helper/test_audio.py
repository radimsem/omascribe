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


def _voice_pcm16(rms_db: float, secs: float = 2.0, f0: float = 140.0, rate: int = 16000) -> bytes:
    t = np.arange(int(rate * secs), dtype=np.float64) / rate
    sig = sum((1.0 / h**1.2) * np.sin(2.0 * math.pi * f0 * h * t) for h in range(1, 40) if f0 * h < 7000)
    sig = sig * (0.5 + 0.5 * np.sin(2.0 * math.pi * 4.0 * t))
    sig = sig / np.sqrt(np.mean(sig**2)) * 10 ** (rms_db / 20.0)
    return (sig * 32767.0).astype(np.int16).tobytes()


def _mean_speech_bands(rms_db: float) -> float:
    analyzer = VoiceAnalyzer(sample_rate=16000)
    pcm = _voice_pcm16(rms_db)
    values = []
    for i in range(0, len(pcm), 1024):
        frame = analyzer.analyze_pcm16(pcm[i : i + 1024])
        if frame.vad:
            values.extend(frame.bands)
    return float(np.mean(values))


def test_quiet_microphone_speech_moves_ribbon_close_to_loud_speech() -> None:
    quiet = _mean_speech_bands(-40.0)
    loud = _mean_speech_bands(-24.0)
    assert quiet > 0.25
    assert quiet > 0.6 * loud
    assert loud <= 1.0
