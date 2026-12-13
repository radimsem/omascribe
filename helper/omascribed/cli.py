"""CLI entrypoint for `bin/omascribe`."""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import detect_project, load_config, resolve_keyterms, runtime_dir
from .elevenlabs import transcribe_batch_file
from .fallback import failed_audio_dir
from .paste import paste_text
from .usage import build_usage_record, write_usage_record


def ctl_request(payload: dict[str, Any], *, timeout: float = 60.0) -> dict[str, Any]:
    sock_path = runtime_dir() / "ctl.sock"
    if not sock_path.exists():
        raise RuntimeError(
            "omascribe daemon is not running (run `omascribe setup` or start omascribe.service)"
        )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        sock.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            part = sock.recv(4096)
            if not part:
                break
            chunks.append(part)
            if b"\n" in part:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        raise RuntimeError("Empty reply from omascribe daemon")
    return json.loads(raw)


def cmd_status(as_json: bool) -> int:
    unit_proc = subprocess.run(
        ["systemctl", "--user", "is-active", "omascribe.service"],
        capture_output=True,
        text=True,
        check=False,
    )
    unit_active = unit_proc.returncode == 0
    ctl_ok = False
    daemon_info: dict[str, Any] = {}
    try:
        daemon_info = ctl_request({"cmd": "status"}, timeout=3.0)
        ctl_ok = bool(daemon_info.get("ok"))
    except Exception as exc:
        daemon_info = {"error": str(exc)}

    out = {
        "unit_active": unit_active,
        "socket_ok": ctl_ok,
        "daemon": daemon_info,
    }
    if as_json:
        print(json.dumps(out, indent=2))
    else:
        print(f"unit:        {'active' if unit_active else 'inactive'}")
        print(f"socket:      {'ok' if ctl_ok else 'unreachable'}")
        if ctl_ok:
            print(f"phase:       {daemon_info.get('phase')}")
            print(f"mode:        {daemon_info.get('mode')} (batch_polish={daemon_info.get('batch_polish')})")
            print(f"hud_clients: {daemon_info.get('hud_clients')}")
    return 0 if (unit_active and ctl_ok) else 1


def cmd_dictation(action: str, print_only: bool) -> int:
    try:
        resp = ctl_request({"cmd": action, "print_only": print_only}, timeout=65.0)
    except Exception as exc:
        print(f"omascribe: {exc}", file=sys.stderr)
        return 1
    if print_only and resp.get("text"):
        print(resp["text"])
    return 0 if resp.get("ok") else 1


def _transcribe_audio_file(audio_file: Path, *, print_only: bool, project: str | None) -> tuple[int, str]:
    if not audio_file.is_file():
        print(f"Audio file not found: {audio_file}", file=sys.stderr)
        return 1, ""
    cfg = load_config()
    proj_name, proj_dir = (project, _find_project_dir(cfg, project)) if project else detect_project(cfg)
    _, keyterms = resolve_keyterms(cfg, proj_name, proj_dir)
    try:
        text = transcribe_batch_file(cfg, audio_file, keyterms)
    except Exception as exc:
        print(f"omascribe: {exc}", file=sys.stderr)
        return 1, ""
    if print_only:
        if text:
            print(text)
    elif text:
        paste_text(text)
    return 0, text


def cmd_transcribe(audio_file: Path, *, print_only: bool, project: str | None) -> int:
    rc, _ = _transcribe_audio_file(audio_file, print_only=print_only, project=project)
    return rc


def cmd_retry_last(*, print_only: bool) -> int:
    fdir = failed_audio_dir()
    if not fdir.is_dir():
        print("No failed recordings saved.", file=sys.stderr)
        return 1
    files = sorted(fdir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        print("No failed recordings saved.", file=sys.stderr)
        return 1
    latest = files[0]
    rc, text = _transcribe_audio_file(latest, print_only=print_only, project=None)
    if rc == 0 and text:
        latest.unlink(missing_ok=True)
        return 0
    if rc == 0 and not text:
        print("omascribe: empty transcript; kept failed recording.", file=sys.stderr)
        return 1
    return rc


def _find_project_dir(cfg: dict[str, Any], project: str) -> Path | None:
    for root_raw in cfg["keyterms"].get("project_roots", []):
        candidate = Path(root_raw).expanduser() / project
        if candidate.is_dir():
            return candidate
    cwd = Path.cwd()
    if cwd.name == project:
        return cwd
    return None


def cmd_keyterms(project: str | None) -> int:
    cfg = load_config()
    proj_name, proj_dir = (project, _find_project_dir(cfg, project)) if project else detect_project(cfg)
    resolved_project, terms = resolve_keyterms(cfg, proj_name, proj_dir)
    max_terms = int(cfg["keyterms"].get("max_terms", 100))
    print(f"project: {resolved_project or '(none)'}")
    if proj_dir:
        print(f"dir:     {proj_dir}")
    print(f"count:   {len(terms)} / {max_terms}")
    for term in terms:
        print(f"  - {term}")
    return 0


def cmd_usage(*, force: bool, print_only: bool) -> int:
    record = build_usage_record(force=force)
    if print_only:
        print(json.dumps(record, indent=2))
    else:
        write_usage_record(record)
    return 0


def cmd_demo(state: str) -> int:
    try:
        resp = ctl_request({"cmd": "demo", "state": state}, timeout=5.0)
    except Exception as exc:
        print(f"omascribe: {exc}", file=sys.stderr)
        return 1
    if not resp.get("ok") and resp.get("error"):
        print(f"omascribe: {resp['error']}", file=sys.stderr)
    return 0 if resp.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omascribe")
    sub = parser.add_subparsers(dest="command", required=True)

    st = sub.add_parser("status")
    st.add_argument("--json", dest="as_json", action="store_true")

    dc = sub.add_parser("dictation")
    dc.add_argument("action", choices=["start", "stop", "toggle", "cancel", "pause"])
    dc.add_argument("--print", dest="print_only", action="store_true")

    rl = sub.add_parser("retry-last")
    rl.add_argument("--print", dest="print_only", action="store_true")

    tr = sub.add_parser("transcribe")
    tr.add_argument("audio_file", type=Path)
    tr.add_argument("--print", dest="print_only", action="store_true")
    tr.add_argument("--project", default=None)

    kt = sub.add_parser("keyterms")
    kt.add_argument("--project", default=None)

    us = sub.add_parser("usage")
    us.add_argument("--force", action="store_true")
    us.add_argument("--print", dest="print_only", action="store_true")

    dm = sub.add_parser("demo")
    dm.add_argument(
        "state",
        nargs="?",
        default="auto",
        choices=["auto", "idle", "live", "paused", "transcribing", "done", "cancelled", "fallback", "error"],
    )

    args = parser.parse_args(argv)
    if args.command == "status":
        return cmd_status(args.as_json)
    if args.command == "dictation":
        return cmd_dictation(args.action, args.print_only)
    if args.command == "retry-last":
        return cmd_retry_last(print_only=args.print_only)
    if args.command == "transcribe":
        return cmd_transcribe(args.audio_file, print_only=args.print_only, project=args.project)
    if args.command == "keyterms":
        return cmd_keyterms(args.project)
    if args.command == "usage":
        return cmd_usage(force=args.force, print_only=args.print_only)
    if args.command == "demo":
        return cmd_demo(args.state)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
