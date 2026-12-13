<p align="center">
  <img src="assets/omascribe-logo.svg" width="112" height="112" alt="omascribe logo">
</p>

<h1 align="center">omascribe</h1>

Real-time **ElevenLabs Scribe v3** voice dictation for **Omarchy 4**, featuring a click-through top-center frequency-reactive **voice ribbon HUD** (Quickshell/QtQuick), live multilingual streaming transcription (`scribe_v3_live`), opt-in per-project keyterms, local **Hex `parakeet_v3`** offline fallback, and **Omarchy Agents** credit balance tracking.

## How it looks

<p align="center">
  <img src="docs/screenshots/hud-demo.gif" width="760" alt="omascribe HUD under the Omarchy bar: the voice ribbon reacts to speech while live captions stream in, then the capsule confirms the paste">
</p>

The HUD sits under the bar, never takes focus, and lets clicks pass through. Captions stream in while you speak and settle as Scribe commits them.

| Finalizing | Pasted | Paused |
|---|---|---|
| ![HUD finalizing the transcript](docs/screenshots/hud-transcribing.png) | ![HUD confirming the paste](docs/screenshots/hud-done.png) | ![HUD paused with the resume hint](docs/screenshots/hud-paused.png) |

Run `omascribe demo` to play the same sequence on your own desktop and theme.

## Features

- **Live Streaming (`scribe_v3_live`)** over WebSocket (~150 ms latency) with `commit_strategy = "manual"`, `no_verbatim = true`, a 200 ms end-of-dictation audio drain (preventing clipped final words and silent-tail hallucinations), live left-aligned captions, and instant universal paste on release.
- **Multilingual & Bilingual Pinning:** Defaults to automatic language detection (`language_code = "auto"`) out of the box, or pin a primary language plus `secondary_language_codes` (e.g., `eng` + `["ces"]`) for accurate mid-sentence code-switching without stray third-language tokens.
- **Filler & Stutter Cleanup:** Drops vocal hesitation fillers (`uh`, `um`, `ehm`, `hmm`) and cut-off stutters (`w-`, `tr-`) while preserving real hyphenated words (`push-to-talk`, `speech-to-text`).
- **Optional Batch Polish (`scribe_v3`):** Toggle `batch_polish = true` in `~/.config/omascribe/config.toml` or switch to pure batch mode (`mode = "batch"`).
- **Direction B Voice Ribbon HUD** (`ui/HudWindow.qml`): anchored top-center 10 px below the bar, 3-harmonic FFT voice ribbon (12 log-spaced bands from 80 Hz to 6 kHz), zero focus stealing, and zero redundant post-dictation notifications.
- **Cancel & Pause/Resume Shortcuts:** Auto-loaded via Omarchy's `dictation-backend.lua` (`~/.config/omascribe/shortcuts.lua`) with `non_consuming = true`, active only while recording so keys never interfere with apps when idle.
- **Per-project keyterms (opt-in, capped ≤ 100):** Auto-detects the active git repository (or configured `project_roots`) from the focused Hyprland window and merges repo `.elevenlabs-keyterms` + `~/.config/omascribe/projects/<name>.txt` + optional cached repo auto-extraction (`auto_extract_project_terms = true`) + `~/.config/omascribe/base.txt`.
- **Offline Fallback:** Preserves the last 20 failed WAVs in `~/.local/state/omascribe/failed-audio/` and falls back transparently to local Hex `parakeet_v3`.
- **Agents Panel Credit Balance:** Refreshes `~/.local/state/omarchy/agents/usage/elevenlabs.json` every 15 minutes and after each dictation, showing your subscription plan and remaining credit balance meter.

## Install

```bash
omarchy plugin add https://github.com/radimsem/omascribe --enable
~/.config/omarchy/plugins/radimsem.omascribe/bin/omascribe setup
omarchy-dictation-use omascribe
omarchy-restart-hyprctl
```

### Development Checkout

```bash
git clone https://github.com/radimsem/omascribe.git
cd omascribe
ln -s "$PWD" ~/.config/omarchy/plugins/radimsem.omascribe
omarchy-shell shell rescanPlugins
omarchy plugin enable radimsem.omascribe
bin/omascribe setup
omarchy-dictation-use omascribe
omarchy-restart-hyprctl
omarchy-restart-shell
```

### API Key (GNOME Keyring)

Store your ElevenLabs API key in GNOME Keyring (never in plaintext config files):

```bash
secret-tool store --label="ElevenLabs API key" service elevenlabs account api-key
```

### Optional: ElevenLabs Logo in Omarchy Agents Panel

Omarchy's built-in Agents panel resolves provider SVGs from `/usr/share/omarchy/shell/plugins/agents/assets/`. This repo ships dark (`#fff`) and light (`#111`) marks under `assets/`:

```bash
sudo cp assets/elevenlabs.svg assets/elevenlabs-light.svg /usr/share/omarchy/shell/plugins/agents/assets/
omarchy-restart-shell
```

## Shortcuts

| Shortcut | Action |
|---|---|
| `Right Alt` (hold) / `F9` (hold) | Push-to-talk dictation |
| `Alt + Space` / `Super + Ctrl + X` | Toggle dictation start / finish & paste |
| `Alt + P` *(while dictating)* | Pause / resume dictation (commits segment & closes WS while paused) |
| `Escape` *(while dictating)* | Cancel & discard dictation with zero paste |

## Commands

```bash
omascribe setup                 # Install uv venv, config, shortcuts.lua, systemd unit & adapter
omascribe status [--json]       # Check unit, sockets, mode, and connected HUD clients
omascribe demo [auto|idle|live|paused|transcribing|done|cancelled|fallback|error]
omascribe keyterms [--project <name>]
omascribe retry-last [--print]
omascribe transcribe <file> [--print]
omascribe usage [--force] [--print]
omascribe uninstall [--purge]
```

## Checks & Tests

```bash
uv run --project helper ruff check --config helper/ruff.toml helper tests
uv run --project helper pytest -c helper/pyproject.toml tests/helper
node --test "tests/js/*.test.mjs"
scripts/qmllint.sh
```

MIT licensed.
