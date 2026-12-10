"""Configuration, GNOME Keyring lookup, and per-project keyterm resolution."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "api": {
        "mode": "streaming",
        "batch_polish": False,
        "realtime_endpoint": "wss://api.elevenlabs.io/v1/speech-to-text/realtime",
        "realtime_model_id": "scribe_v3_live",
        "batch_endpoint": "https://api.elevenlabs.io/v1/speech-to-text",
        "batch_model_id": "scribe_v3",
        "language_code": "eng",
        "secondary_language_codes": ["ces"],
        "realtime_language_code": "",
        "no_verbatim": True,
        "tag_audio_events": False,
        "timestamps_granularity": "none",
        "timeout_secs": 45,
        "commit_wait_secs": 2.0,
    },
    "keyring": {
        "service": "elevenlabs",
        "accounts": ["api-key", "api"],
    },
    "audio": {
        "sample_rate": 16000,
        "channels": 1,
        "min_duration_ms": 250,
        "encode_opus": True,
        "vad_threshold_db": -42.0,
    },
    "keyterms": {
        "max_terms": 100,
        "project_roots": [
            "~/personal/projects",
            "~/personal/work",
            "~/personal/learn",
            "~/personal/university",
        ],
    },
    "ux": {
        "keep_failed_recordings": 20,
        "refresh_usage": True,
        "usage_refresh_secs": 900,
    },
    "text": {
        "strip_fillers": True,
    },
    "fallback": {
        "enabled": True,
        "engine": "hex",
        "hex_model": "parakeet_v3",
    },
}


def config_dir() -> Path:
    override = os.environ.get("OMASCRIBE_CONFIG_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "omascribe"


def state_dir() -> Path:
    override = os.environ.get("OMASCRIBE_STATE_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "omascribe"


def runtime_dir() -> Path:
    override = os.environ.get("OMASCRIBE_RUNTIME_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "omascribe"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(cfg_dir: Path | None = None) -> dict[str, Any]:
    base_dir = cfg_dir or config_dir()
    cfg_path = base_dir / "config.toml"
    if not cfg_path.is_file():
        return deep_merge(DEFAULT_CONFIG, {})
    try:
        with cfg_path.open("rb") as fh:
            user_cfg = tomllib.load(fh)
        return deep_merge(DEFAULT_CONFIG, user_cfg)
    except Exception:
        return deep_merge(DEFAULT_CONFIG, {})


def lookup_api_key(cfg: dict[str, Any]) -> str:
    env_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if env_key:
        return env_key
    if not shutil.which("secret-tool"):
        raise RuntimeError("secret-tool not found and ELEVENLABS_API_KEY is unset")
    service = str(cfg["keyring"].get("service", "elevenlabs"))
    accounts = list(cfg["keyring"].get("accounts", ["api-key", "api"]))
    for account in accounts:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", service, "account", str(account)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        key = (proc.stdout or "").strip()
        if proc.returncode == 0 and key:
            return key
    raise RuntimeError(f"ElevenLabs API key not found in GNOME Keyring (service={service})")


def _descendant_pids(root_pid: int, max_depth: int = 3) -> list[int]:
    result = [root_pid]
    frontier = [root_pid]
    for _ in range(max_depth):
        next_frontier: list[int] = []
        for pid in frontier:
            task_dir = Path(f"/proc/{pid}/task")
            if not task_dir.is_dir():
                continue
            try:
                for tid_dir in task_dir.iterdir():
                    children_file = tid_dir / "children"
                    if not children_file.is_file():
                        continue
                    for token in children_file.read_text(encoding="utf-8").split():
                        if token.isdigit():
                            child = int(token)
                            if child not in result:
                                result.append(child)
                                next_frontier.append(child)
            except OSError:
                continue
        if not next_frontier:
            break
        frontier = next_frontier
    return result


def _find_git_root(path: Path) -> Path | None:
    cur = path
    for _ in range(8):
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def detect_project(
    cfg: dict[str, Any],
    cfg_dir: Path | None = None,
) -> tuple[str | None, Path | None]:
    """Detect active project name and directory from focused Hyprland window."""
    if not shutil.which("hyprctl"):
        return None, None
    try:
        proc = subprocess.run(
            ["hyprctl", "activewindow", "-j"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None, None
        win = json.loads(proc.stdout)
    except Exception:
        return None, None

    roots = [Path(os.path.expanduser(r)).resolve() for r in cfg["keyterms"].get("project_roots", [])]
    pid = int(win.get("pid") or 0)

    if pid > 0:
        for candidate_pid in reversed(_descendant_pids(pid)):
            try:
                cwd = Path(f"/proc/{candidate_pid}/cwd").resolve()
            except OSError:
                continue
            for root in roots:
                try:
                    rel = cwd.relative_to(root)
                except ValueError:
                    continue
                if rel.parts:
                    project_name = rel.parts[0]
                    return project_name, root / project_name
            git_root = _find_git_root(cwd)
            if git_root and git_root != Path.home():
                return git_root.name, git_root

    title = f"{win.get('title') or ''} {win.get('initialTitle') or ''}".lower()
    if title.strip():
        base_dir = cfg_dir or config_dir()
        candidates: list[tuple[str, Path | None]] = []
        projects_cfg_dir = base_dir / "projects"
        if projects_cfg_dir.is_dir():
            for txt in sorted(projects_cfg_dir.glob("*.txt")):
                candidates.append((txt.stem, None))
        for root in roots:
            if root.is_dir():
                try:
                    for entry in root.iterdir():
                        if entry.is_dir() and not entry.name.startswith("."):
                            candidates.append((entry.name, entry))
                except OSError:
                    continue
        candidates.sort(key=lambda item: len(item[0]), reverse=True)
        for name, path in candidates:
            if re.search(rf"(?<![a-z0-9]){re.escape(name.lower())}(?![a-z0-9])", title):
                return name, path

    return None, None


def _read_term_file(path: Path) -> list[str]:
    if not path.is_file():
        return []
    terms: list[str] = []
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if len(line) <= 50:
                terms.append(line)
    except OSError:
        pass
    return terms


def resolve_keyterms(
    cfg: dict[str, Any],
    project_name: str | None = None,
    project_dir: Path | None = None,
    cfg_dir: Path | None = None,
) -> tuple[str | None, list[str]]:
    """Merge per-project keyterms (priority) + base.txt, capped at max_terms (<=100)."""
    base_dir = cfg_dir or config_dir()
    max_terms = max(0, int(cfg["keyterms"].get("max_terms", 100)))
    if max_terms == 0:
        return project_name, []

    ordered: list[str] = []
    if project_dir is not None:
        ordered.extend(_read_term_file(project_dir / ".elevenlabs-keyterms"))
    if project_name:
        ordered.extend(_read_term_file(base_dir / "projects" / f"{project_name}.txt"))
        base_proj = project_name.split("-")[0]
        if base_proj and base_proj != project_name:
            ordered.extend(_read_term_file(base_dir / "projects" / f"{base_proj}.txt"))
    ordered.extend(_read_term_file(base_dir / "base.txt"))

    deduped: list[str] = []
    seen: set[str] = set()
    for term in ordered:
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(term)
        if len(deduped) >= max_terms:
            break
    return project_name, deduped


_ISO3_TO_2 = {
    "eng": "EN",
    "ces": "CS",
    "cze": "CS",
    "slk": "SK",
    "deu": "DE",
    "ger": "DE",
    "fra": "FR",
    "spa": "ES",
    "pol": "PL",
    "ita": "IT",
    "por": "PT",
    "nld": "NL",
    "jpn": "JA",
    "kor": "KO",
    "zho": "ZH",
}


def _short_lang(code: str) -> str:
    norm = code.strip().lower()
    if not norm or norm == "auto":
        return ""
    return _ISO3_TO_2.get(norm, norm[:2].upper())


def language_chip_tag(cfg: dict[str, Any]) -> str:
    codes: list[str] = []
    primary = _short_lang(str(cfg["api"].get("language_code") or ""))
    if primary:
        codes.append(primary)
    for sec in cfg["api"].get("secondary_language_codes") or []:
        short = _short_lang(str(sec))
        if short and short not in codes:
            codes.append(short)
    return "/".join(codes) if codes else "AUTO"
