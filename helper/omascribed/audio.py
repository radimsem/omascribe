"""PipeWire 16 kHz PCM audio capture and 12-band log-spaced voice FFT analyzer."""

from __future__ import annotations

import asyncio
import math
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

BAND_COUNT = 12
MIN_VOICE_HZ = 80.0
MAX_VOICE_HZ = 6000.0

# Ribbon level calibration: normalized band values target AGC_TARGET at the recent speech peak.
BAND_FLOOR_DB = -68.0
BAND_SPAN_DB = 50.0
SPECTRAL_TILT_DB = 24.0
AGC_TARGET = 0.85
AGC_MAX_GAIN = 4.0
AGC_PEAK_FLOOR = 0.2
AGC_INITIAL_PEAK = 0.35
AGC_HALF_LIFE_SECS = 2.5


@dataclass(slots=True)
class AudioFrame:
    rms_db: float
    peak: float
    env: float
    vad: bool
    bands: list[float]


class VoiceAnalyzer:
    """Computes 12 log-spaced FFT bands (80 Hz - 6 kHz), RMS dBFS, peak, and VAD."""

    def __init__(
        self,
        sample_rate: int = 16000,
        band_count: int = BAND_COUNT,
        vad_threshold_db: float = -42.0,
        fft_size: int = 512,
    ) -> None:
        self.sample_rate = sample_rate
        self.band_count = band_count
        self.vad_threshold_db = vad_threshold_db
        self.fft_size = fft_size
        self._window = np.hanning(fft_size).astype(np.float32)
        self._freqs = np.fft.rfftfreq(fft_size, d=1.0 / sample_rate)
        edges = np.geomspace(MIN_VOICE_HZ, min(MAX_VOICE_HZ, sample_rate / 2.0 - 1.0), band_count + 1)
        self._bin_slices: list[tuple[int, int]] = []
        for idx in range(band_count):
            lo = int(np.searchsorted(self._freqs, edges[idx], side="left"))
            hi = int(np.searchsorted(self._freqs, edges[idx + 1], side="right"))
            if hi <= lo:
                hi = min(len(self._freqs), lo + 1)
            self._bin_slices.append((lo, hi))
        # Voice energy falls with frequency; lift upper bands so the high harmonic still moves.
        self._tilt_db = np.linspace(0.0, SPECTRAL_TILT_DB, band_count).tolist()
        self._ring = np.zeros(fft_size, dtype=np.float32)
        self._env = 0.0
        self._vad_hold = 0
        self._agc_peak = AGC_INITIAL_PEAK

    def analyze_pcm16(self, pcm_bytes: bytes) -> AudioFrame:
        if not pcm_bytes:
            return AudioFrame(rms_db=-60.0, peak=0.0, env=0.0, vad=False, bands=[0.07] * self.band_count)

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return AudioFrame(rms_db=-60.0, peak=0.0, env=0.0, vad=False, bands=[0.07] * self.band_count)

        rms = float(np.sqrt(np.mean(samples * samples)))
        peak = float(np.max(np.abs(samples)))
        rms_db = 20.0 * math.log10(max(rms, 1e-6))
        rms_db = max(-60.0, min(0.0, rms_db))

        # Voice activity with a brief 200ms hangover so syllables stay connected
        if rms_db >= self.vad_threshold_db:
            self._vad_hold = 6
        elif self._vad_hold > 0:
            self._vad_hold -= 1
        vad = self._vad_hold > 0

        # Smooth normalized speech envelope (0..1)
        target_env = max(0.0, min(1.0, (rms_db - self.vad_threshold_db) / 30.0)) if vad else 0.0
        alpha = 0.45 if target_env > self._env else 0.18
        self._env += (target_env - self._env) * alpha

        # Feed sliding FFT ring buffer
        n = samples.size
        if n >= self.fft_size:
            self._ring[:] = samples[-self.fft_size :]
        else:
            self._ring[:-n] = self._ring[n:]
            self._ring[-n:] = samples

        spectrum = np.abs(np.fft.rfft(self._ring * self._window)) / (self.fft_size * 0.25)
        raw: list[float] = []
        for idx, (lo, hi) in enumerate(self._bin_slices):
            energy = float(np.mean(spectrum[lo:hi])) if hi > lo else 0.0
            band_db = 20.0 * math.log10(max(energy, 1e-6)) + self._tilt_db[idx]
            raw.append(max(0.0, min(1.0, (band_db - BAND_FLOOR_DB) / BAND_SPAN_DB)))

        gain = 1.0
        if vad:
            # Speech level depends on the microphone, so normalize against a slowly decaying
            # recent peak instead of absolute dBFS; quiet mics then move the ribbon like loud ones.
            secs = n / float(self.sample_rate)
            self._agc_peak = max(max(raw), self._agc_peak * math.pow(0.5, secs / AGC_HALF_LIFE_SECS))
            gain = max(1.0, min(AGC_MAX_GAIN, AGC_TARGET / max(self._agc_peak, AGC_PEAK_FLOOR)))

        bands: list[float] = []
        for value in raw:
            # Silence settles on the breathing baseline (0.07) drawn by the HUD.
            norm = max(0.05, min(1.0, value * gain)) if vad else 0.07
            bands.append(round(norm, 4))

        return AudioFrame(
            rms_db=round(rms_db, 2),
            peak=round(min(1.0, peak), 4),
            env=round(self._env, 4),
            vad=vad,
            bands=bands,
        )


def write_pcm16_wav(pcm_bytes: bytes, dest: Path, sample_rate: int = 16000, channels: int = 1) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return dest


def pcm16_duration_ms(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> int:
    bytes_per_sec = sample_rate * channels * 2
    if bytes_per_sec <= 0:
        return 0
    return int((len(pcm_bytes) / bytes_per_sec) * 1000)


class PipeWireCapture:
    """Streams raw 16 kHz mono s16le PCM from `pw-record` stdout."""

    def __init__(self, sample_rate: int = 16000, channels: int = 1, chunk_ms: int = 32) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.chunk_bytes = int(sample_rate * channels * 2 * (chunk_ms / 1000.0))
        self._proc: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            "pw-record",
            "--rate",
            str(self.sample_rate),
            "--channels",
            str(self.channels),
            "--format",
            "s16",
            "--latency",
            "32ms",
            "--raw",
            "-",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

    async def read_chunk(self) -> bytes:
        if not self._proc or not self._proc.stdout:
            return b""
        return await self._proc.stdout.read(self.chunk_bytes)

    async def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if not proc or proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
