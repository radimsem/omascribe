"""Omarchy Agents panel usage record writer for ElevenLabs credits."""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import load_config, lookup_api_key

SUBSCRIPTION_URL = "https://api.elevenlabs.io/v1/user/subscription"
MIN_REFRESH_SECS = 15
MAX_SUBSCRIPTION_RESPONSE_BYTES = 256 * 1024


def usage_output_path() -> Path:
    return (
        Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        / "omarchy"
        / "agents"
        / "usage"
        / "elevenlabs.json"
    )


def _recent_dates(days: int = 7) -> list[str]:
    today = date.today()
    return [(today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]


def base_record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schemaVersion": 1,
        "id": "elevenlabs",
        "name": "ElevenLabs",
        "updatedAt": datetime.now(UTC).isoformat(),
        "ready": False,
        "hasLocalStats": False,
        "hasPromptStats": False,
        "tierLabel": "",
        "accountName": "",
        "usageStatusText": "",
        "authHelpText": "",
        "limits": [],
        "balance": None,
        "limitsStale": False,
        "limitsFetchedAt": 0,
        "todayPrompts": 0,
        "todaySessions": 0,
        "todayTotalTokens": 0,
        "todayTokensByModel": {},
        "recentDays": [{"date": d, "messageCount": 0} for d in _recent_dates()],
        "totalPrompts": 0,
        "totalSessions": 0,
        "activeDays": 0,
        "activeDates": [],
        "modelUsage": {},
    }
    record.update(overrides)
    return record


def _load_previous(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def fetch_subscription(api_key: str) -> dict[str, Any]:
    req = urllib.request.Request(
        SUBSCRIPTION_URL,
        method="GET",
        headers={"xi-api-key": api_key, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read(MAX_SUBSCRIPTION_RESPONSE_BYTES + 1)
        if len(raw) > MAX_SUBSCRIPTION_RESPONSE_BYTES:
            raise ValueError("ElevenLabs subscription response exceeded size limit")
        return json.loads(raw.decode("utf-8"))


def build_usage_record(
    cfg: dict[str, Any] | None = None,
    *,
    force: bool = False,
    output_path: Path | None = None,
    fetcher: Any = fetch_subscription,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    target = output_path or usage_output_path()
    prev = _load_previous(target)
    now_ms = int(time.time() * 1000)

    if not force and prev and not prev.get("limitsStale"):
        fetched_at = int(prev.get("limitsFetchedAt") or 0)
        if fetched_at > 0 and (now_ms - fetched_at) < MIN_REFRESH_SECS * 1000:
            return prev

    try:
        api_key = lookup_api_key(cfg)
    except Exception:
        return base_record(
            ready=False,
            usageStatusText="Waiting for auth",
            authHelpText=(
                "Store your ElevenLabs API key in GNOME Keyring (service=elevenlabs, account=api-key)."
            ),
        )

    def _stale_from_prev() -> dict[str, Any]:
        if prev and prev.get("limits"):
            return dict(prev)
        return base_record(ready=True)

    try:
        sub = fetcher(api_key)
    except urllib.error.HTTPError as exc:
        stale = _stale_from_prev()
        stale["updatedAt"] = datetime.now(UTC).isoformat()
        stale["limitsStale"] = True
        if exc.code in (401, 403):
            stale["usageStatusText"] = "Sign-in expired"
            stale["authHelpText"] = "ElevenLabs rejected the API key in GNOME Keyring."
        else:
            stale["usageStatusText"] = "ElevenLabs unavailable"
            stale["authHelpText"] = f"ElevenLabs subscription API returned HTTP {exc.code}."
        return stale
    except Exception as exc:
        stale = _stale_from_prev()
        stale["updatedAt"] = datetime.now(UTC).isoformat()
        stale["limitsStale"] = True
        stale["retryAdvised"] = True
        stale["authHelpText"] = f"Could not reach ElevenLabs API: {exc}"
        return stale

    tier_raw = str(sub.get("tier") or "API").strip()
    tier = tier_raw.replace("_", " ").title()
    used = max(0, int(sub.get("character_count") or 0))
    limit = max(0, int(sub.get("character_limit") or 0))
    remaining = max(0, limit - used)
    used_ratio = round(min(1.0, used / limit), 4) if limit > 0 else 0.0
    used_pct = used_ratio * 100.0
    remaining_pct = max(0.0, 100.0 - used_pct)

    reset_unix = sub.get("next_character_count_reset_unix")
    resets_at = ""
    if isinstance(reset_unix, (int, float)) and reset_unix > 0:
        resets_at = datetime.fromtimestamp(reset_unix, tz=UTC).isoformat()

    account_name = (
        f"{remaining_pct:.1f}% left ({remaining:,} / {limit:,} credits) · {used_pct:.1f}% used"
        if limit > 0
        else f"{used:,} credits used"
    )

    return base_record(
        ready=True,
        tierLabel=tier,
        accountName=account_name,
        limits=[
            {
                "label": "Monthly",
                "title": "Monthly",
                "percent": used_ratio,
                "resetsAt": resets_at,
            }
        ],
        balance=None,
        limitsFetchedAt=now_ms,
        limitsStale=False,
    )


def write_usage_record(record: dict[str, Any], output_path: Path | None = None) -> Path:
    target = output_path or usage_output_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".elevenlabs.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, separators=(",", ":"), allow_nan=False)
            fh.write("\n")
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def refresh_usage(cfg: dict[str, Any] | None = None, *, force: bool = False) -> dict[str, Any]:
    record = build_usage_record(cfg, force=force)
    write_usage_record(record)
    return record
