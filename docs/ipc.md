# omascribe IPC Protocol

All messages are single-line UTF-8 JSON objects terminated by `\n` (NDJSON).

Runtime directory: `$XDG_RUNTIME_DIR/omascribe/` (mode `0700`).

## 1. HUD Telemetry Socket (`$XDG_RUNTIME_DIR/omascribe/hud.sock`)

`ui/Service.qml` connects to `hud.sock` using `Quickshell.Io.Socket` and stays connected for the lifetime of `omarchy-shell`.

### Client → Daemon
* `{"t":"hello","v":1}` — sent immediately on socket open; daemon replies with the latest frame.

### Daemon → Client (`t: "frame"`)
Emitted at ~30–60 Hz while dictation is active (`listening`, `transcribing`), on state transitions (`done`, `fallback`, `error`, `idle`), and silent while `idle`.

```json
{
  "t": "frame",
  "v": 1,
  "phase": "listening",
  "shown": true,
  "mode": "streaming",
  "model": "scribe_v3_live",
  "elapsed_ms": 4280,
  "fallback": false,
  "pasted": false,
  "chip": "omascribe · EN",
  "chip_code": "",
  "fallback_model": "",
  "audio": {
    "rms_db": -22.4,
    "peak": 0.64,
    "env": 0.72,
    "vad": true,
    "bands": [0.12, 0.28, 0.54, 0.78, 0.91, 0.84, 0.62, 0.45, 0.39, 0.27, 0.19, 0.14]
  },
  "transcript": {
    "committed": "Can you check the WebSocket handshake in omascribe",
    "partial": "and verify the keyterm cache"
  },
  "error": "",
  "error_code": "",
  "audio_saved": false
}
```

| Field | Type | Notes |
|---|---|---|
| `phase` | string | `"idle" \| "listening" \| "paused" \| "transcribing" \| "done" \| "cancelled" \| "error"` |
| `shown` | bool | Controls HUD enter (`180 ms`) / exit (`120 ms`) |
| `fallback` | bool | True when `done` came from local Hex fallback |
| `chip` | string | Fallback plain-text right-hand pill label (`<project> · AUTO`, `Finalizing`, `Pasted`, etc.) |
| `chip_code` | string | Structured i18n key selector (`""`, `"finalizing"`, `"pasted"`, `"cancelled"`, `"paused"`, `"fallback"`) translated in QML |
| `fallback_model` | string | Formatted local fallback model name (e.g. `"Parakeet v3"`) used with `chip.fallback` |
| `audio.bands` | `float[12]` | 12 log-spaced voice FFT bands (`80 Hz – 6 kHz`), normalized `0..1` |
| `audio.env` | float | Smoothed speech envelope `0..1` driving recording dot scale (`1..1.35`) |
| `audio.vad` | bool | True when smoothed RMS exceeds `vad_threshold_db` |
| `transcript.committed` | string | Finalized stable text confirmed by ElevenLabs |
| `transcript.partial` | string | Rolling live interim tail |
| `error` | string | Fallback plain-text error message when `phase === "error"` |
| `error_code` | string | Structured error kind (`"auth"`, `"quota"`, `"network"`, `"mic"`) translated in QML |
| `audio_saved` | bool | True only when failed PCM was saved to `~/.local/state/omascribe/failed-audio/` |

## 2. Control Socket (`$XDG_RUNTIME_DIR/omascribe/ctl.sock`)

Used by `bin/omascribe` and `~/.local/bin/omarchy-dictation-omascribe` for low-latency (<10 ms) commands.

### Requests → Replies
* `{"cmd":"start"}` → `{"ok":true,"phase":"listening"}`
* `{"cmd":"stop","print_only":false}` → `{"ok":true,"text":"...","fallback":false}` (blocks until transcription/paste completes)
* `{"cmd":"toggle"}` → same as `start` or `stop`
* `{"cmd":"status"}` → `{"ok":true,"phase":"idle","hud_clients":1,"mode":"streaming"}`
* `{"cmd":"demo","state":"auto"}` → runs simulated Direction B telemetry over `hud.sock` for visual QA
* `{"cmd":"usage","force":true}` → refreshes `~/.local/state/omarchy/agents/usage/elevenlabs.json`
