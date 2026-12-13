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
        "language_code": "auto",
        "secondary_language_codes": [],
        "realtime_language_code": "",
        "commit_strategy": "manual",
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
        "tail_drain_ms": 200,
    },
    "keyterms": {
        "max_terms": 100,
        "auto_extract_project_terms": False,
        "auto_extract_max_terms": 35,
        "project_roots": [],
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


def repo_name(git_root: Path) -> str:
    """Name a checkout after its main repository; a linked worktree folder is often a hash."""
    dot_git = git_root / ".git"
    if not dot_git.is_file():
        return git_root.name
    try:
        line = dot_git.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):
            return git_root.name
        gitdir = (git_root / line.removeprefix("gitdir:").strip()).resolve()
        commondir_file = gitdir / "commondir"
        common = (gitdir / commondir_file.read_text(encoding="utf-8").strip()).resolve()
    except OSError:
        return git_root.name
    # A bare common dir like repo.git has no checkout folder above it to name.
    if common.name == ".git":
        return common.parent.name
    return common.name.removesuffix(".git") or git_root.name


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
                return repo_name(git_root), git_root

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


_GENERIC_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "app",
        "apps",
        "array",
        "assets",
        "bin",
        "bool",
        "boolean",
        "build",
        "check",
        "checks",
        "clean",
        "cmd",
        "code",
        "common",
        "components",
        "config",
        "configuration",
        "const",
        "core",
        "data",
        "default",
        "defaults",
        "demo",
        "dev",
        "dist",
        "doc",
        "docs",
        "error",
        "example",
        "examples",
        "export",
        "false",
        "feature",
        "features",
        "file",
        "files",
        "for",
        "format",
        "from",
        "func",
        "function",
        "get",
        "git",
        "help",
        "helper",
        "helpers",
        "hooks",
        "http",
        "https",
        "import",
        "index",
        "info",
        "init",
        "install",
        "internal",
        "int",
        "json",
        "key",
        "keys",
        "lib",
        "libs",
        "license",
        "lint",
        "list",
        "local",
        "log",
        "logs",
        "main",
        "make",
        "mit",
        "mode",
        "model",
        "models",
        "module",
        "modules",
        "name",
        "new",
        "node",
        "node_modules",
        "none",
        "note",
        "null",
        "number",
        "object",
        "optional",
        "out",
        "output",
        "overview",
        "package",
        "packages",
        "page",
        "pages",
        "path",
        "pkg",
        "prod",
        "project",
        "projects",
        "public",
        "readme",
        "release",
        "remote",
        "repo",
        "return",
        "root",
        "run",
        "script",
        "scripts",
        "server",
        "service",
        "services",
        "set",
        "setup",
        "shared",
        "shortcuts",
        "spec",
        "src",
        "start",
        "state",
        "static",
        "status",
        "stop",
        "str",
        "string",
        "style",
        "styles",
        "target",
        "temp",
        "test",
        "tests",
        "text",
        "the",
        "this",
        "tmp",
        "todo",
        "toml",
        "tool",
        "tools",
        "true",
        "type",
        "types",
        "ui",
        "update",
        "usage",
        "use",
        "user",
        "util",
        "utils",
        "value",
        "var",
        "vendor",
        "version",
        "view",
        "views",
        "warning",
        "with",
        "work",
        "yaml",
        "yml",
    }
)

_BACKTICK_TOKEN_RE = re.compile(r"`([A-Za-z][A-Za-z0-9_.-]{1,39})`")
_CAMEL_OR_ACRONYM_RE = re.compile(
    r"\b(?:[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{3,}[0-9]*)\b"
)
_VALID_TERM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{1,49}$")


_FILE_EXT_SUFFIXES = (
    ".py",
    ".js",
    ".mjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".md",
    ".txt",
    ".sh",
    ".lua",
    ".qml",
    ".css",
    ".html",
    ".svg",
    ".png",
    ".wav",
    ".ogg",
    ".lock",
)
_NOISE_TOKENS = frozenset({"uh", "um", "uhm", "ehm", "erm", "hmm", "hm", "mm", "pyproject"})


def _clean_extracted_term(raw: str) -> str | None:
    term = raw.strip().strip("`'\".,:;()[]{}")
    if len(term) < 2 or len(term) > 50:
        return None
    if term[-1] in "-_.":
        return None
    if len(term) == 2 and term.islower():
        return None
    lower = term.casefold()
    if lower in _GENERIC_STOPWORDS or lower in _NOISE_TOKENS:
        return None
    if lower.endswith(_FILE_EXT_SUFFIXES):
        return None
    if not _VALID_TERM_RE.match(term):
        return None
    if not any(ch.isalpha() for ch in term):
        return None
    return term


def _project_fingerprint(project_dir: Path) -> dict[str, list[int]]:
    fp: dict[str, list[int]] = {}
    candidates = [
        project_dir,
        project_dir / "package.json",
        project_dir / "pyproject.toml",
        project_dir / "Cargo.toml",
        project_dir / "AGENTS.md",
        project_dir / "CLAUDE.md",
        project_dir / "README.md",
    ]
    for path in candidates:
        try:
            st = path.stat()
            rel = "." if path == project_dir else path.name
            fp[rel] = [st.st_mtime_ns, st.st_size]
        except OSError:
            continue
    return fp


def _extract_terms_from_project_dir(project_dir: Path, max_terms: int) -> list[str]:
    if max_terms <= 0 or not project_dir.is_dir():
        return []

    raw_candidates: list[str] = [project_dir.name]

    # 1. Manifests (package.json, pyproject.toml, Cargo.toml)
    pkg_json = project_dir / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore")[:65536])
            if isinstance(data, dict):
                name = str(data.get("name") or "").split("/")[-1]
                if name:
                    raw_candidates.append(name)
                for dep_section in ("dependencies", "devDependencies"):
                    deps = data.get(dep_section)
                    if isinstance(deps, dict):
                        for dep in list(deps.keys())[:25]:
                            dep_name = str(dep).split("/")[-1]
                            raw_candidates.append(dep_name)
        except Exception:
            pass

    for toml_name in ("pyproject.toml", "Cargo.toml"):
        toml_path = project_dir / toml_name
        if toml_path.is_file():
            try:
                data = tomllib.loads(toml_path.read_text(encoding="utf-8", errors="ignore")[:65536])
                proj = data.get("project") or data.get("package")
                if isinstance(proj, dict):
                    if proj.get("name"):
                        raw_candidates.append(str(proj["name"]))
                    scripts = proj.get("scripts")
                    if isinstance(scripts, dict):
                        raw_candidates.extend(str(k) for k in list(scripts.keys())[:10])
                bins = data.get("bin")
                if isinstance(bins, list):
                    for entry in bins[:10]:
                        if isinstance(entry, dict) and entry.get("name"):
                            raw_candidates.append(str(entry["name"]))
            except Exception:
                pass

    # 2. Top-level & shallow source directory/module names
    try:
        for entry in sorted(project_dir.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                raw_candidates.append(entry.name)
                if entry.name in ("src", "lib", "app", "packages", "helper"):
                    try:
                        for sub in sorted(entry.iterdir(), key=lambda p: p.name)[:20]:
                            if not sub.name.startswith("."):
                                raw_candidates.append(sub.stem if sub.is_file() else sub.name)
                    except OSError:
                        pass
    except OSError:
        pass

    # 3. Docs (AGENTS.md, CLAUDE.md, README.md): backticked identifiers & CamelCase/acronyms
    for doc_name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        doc_path = project_dir / doc_name
        if not doc_path.is_file():
            continue
        try:
            text = doc_path.read_text(encoding="utf-8", errors="ignore")[:65536]
        except OSError:
            continue
        for match in _BACKTICK_TOKEN_RE.findall(text):
            if "/" not in match and not match.startswith("-"):
                raw_candidates.append(match)
        for match in _CAMEL_OR_ACRONYM_RE.findall(text):
            raw_candidates.append(match)

    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        term = _clean_extracted_term(raw)
        if not term:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(term)
        if len(result) >= max_terms:
            break
    return result


def extract_project_keyterms(
    project_dir: Path | None,
    *,
    max_terms: int = 35,
    cache_dir: Path | None = None,
) -> list[str]:
    """Extract distinctive keyterms from a project repo, cached by file mtimes."""
    if project_dir is None or max_terms <= 0 or not project_dir.is_dir():
        return []

    resolved = project_dir.resolve()
    cache_key = str(resolved)
    fp = _project_fingerprint(resolved)
    cdir = cache_dir or state_dir()
    cache_path = cdir / "project-keyterms-cache.json"

    cache_data: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache_data = loaded
                entry = cache_data.get(cache_key)
                if (
                    isinstance(entry, dict)
                    and entry.get("fp") == fp
                    and entry.get("max_terms") == max_terms
                    and isinstance(entry.get("terms"), list)
                ):
                    return [str(t) for t in entry["terms"][:max_terms]]
        except Exception:
            cache_data = {}

    terms = _extract_terms_from_project_dir(resolved, max_terms)
    cache_data[cache_key] = {"fp": fp, "max_terms": max_terms, "terms": terms}
    try:
        ensure_private_dir(cdir)
        cache_path.write_text(json.dumps(cache_data, indent=2), encoding="utf-8")
    except OSError:
        pass
    return terms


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
    cache_dir: Path | None = None,
) -> tuple[str | None, list[str]]:
    """Merge per-project keyterms (manual + cached auto-extracted) + base.txt, capped at max_terms."""
    base_dir = cfg_dir or config_dir()
    kt_cfg = cfg["keyterms"]
    max_terms = max(0, int(kt_cfg.get("max_terms", 100)))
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
    if project_dir is not None and bool(kt_cfg.get("auto_extract_project_terms", True)):
        auto_cap = max(0, int(kt_cfg.get("auto_extract_max_terms", 35)))
        ordered.extend(extract_project_keyterms(project_dir, max_terms=auto_cap, cache_dir=cache_dir))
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
