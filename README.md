<p align="center">
  <img src="assets/omascribe-logo.svg" width="112" height="112" alt="omascribe logo">
</p>

<h1 align="center">omascribe</h1>

<p align="center">Voice dictation for Omarchy, powered by ElevenLabs.</p>

Hold a key, speak, and release. Your words show up as live captions while you talk and get pasted into the focused app when you stop.

<p align="center">
  <img src="docs/screenshots/hud-demo.gif" width="760" alt="omascribe HUD under the Omarchy bar: the voice ribbon reacts to speech while live captions stream in, then the capsule confirms the paste">
</p>

| Finalizing | Pasted | Paused |
|---|---|---|
| ![HUD finalizing the transcript](docs/screenshots/hud-transcribing.png) | ![HUD confirming the paste](docs/screenshots/hud-done.png) | ![HUD paused with the resume hint](docs/screenshots/hud-paused.png) |

Run `omascribe demo` to play this sequence on your own desktop and theme.

## Features

- **Live captions.** Text streams in as you speak and is pasted when you release the key.
- **Quiet HUD.** A small capsule under the bar that never takes focus and lets clicks pass through.
- **Any language.** Detects the language automatically, or pin one or two for mixed speech.
- **Clean text.** Drops fillers like "um" and cut-off stutters, keeps real hyphenated words.
- **Project vocabulary.** Optional per-project terms help with names and jargon.
- **Offline fallback.** If the connection fails, a local model transcribes the saved audio.
- **Usage in the Agents panel.** Shows your ElevenLabs plan and remaining credits.

## Install

```bash
omarchy plugin add https://github.com/radimsem/omascribe --enable
~/.config/omarchy/plugins/radimsem.omascribe/bin/omascribe setup
omarchy-dictation-use omascribe
omarchy-restart-hyprctl
```

Store your ElevenLabs API key in GNOME Keyring. It is never written to a config file.

```bash
secret-tool store --label="ElevenLabs API key" service elevenlabs account api-key
```

### From a local checkout

```bash
git clone https://github.com/radimsem/omascribe.git
cd omascribe
ln -s "$PWD" ~/.config/omarchy/plugins/radimsem.omascribe
omarchy-shell shell rescanPlugins
omarchy plugin enable radimsem.omascribe
```

Then run `bin/omascribe setup` and the last two install commands, followed by `omarchy-restart-shell`.

### ElevenLabs logo in the Agents panel

The Agents panel reads provider icons from a system folder. Copy the bundled ones there:

```bash
sudo cp assets/elevenlabs.svg assets/elevenlabs-light.svg /usr/share/omarchy/shell/plugins/agents/assets/
omarchy-restart-shell
```

## Shortcuts

| Shortcut | Action |
|---|---|
| Hold `Right Alt` or `F9` | Push to talk |
| `Alt + Space` or `Super + Ctrl + X` | Start, then finish and paste |
| `Alt + P` while dictating | Pause or resume |
| `Escape` while dictating | Cancel without pasting |

## Configure

Settings live in `~/.config/omascribe/config.toml`. To pin English with Czech as a second language:

```toml
[api]
language_code = "eng"
secondary_language_codes = ["ces"]
```

See [config.example.toml](config.example.toml) for every option.

## Commands

| Command | What it does |
|---|---|
| `omascribe setup` | Install the helper, config, shortcuts, and systemd unit |
| `omascribe status` | Show the service, sockets, and HUD connection |
| `omascribe demo [state]` | Play the HUD demo, or one state such as `paused` |
| `omascribe keyterms` | Print the vocabulary for the current project |
| `omascribe retry-last` | Transcribe the last failed recording again |
| `omascribe transcribe <file>` | Transcribe an audio file |
| `omascribe usage` | Refresh plan and credit usage |
| `omascribe uninstall` | Remove the service and keep your config. Add `--purge` to also delete the Python environment |

## Development

```bash
uv run --project helper ruff check --config helper/ruff.toml helper tests
uv run --project helper pytest -c helper/pyproject.toml tests/helper
node --test "tests/js/*.test.mjs"
scripts/qmllint.sh
```

MIT licensed.
