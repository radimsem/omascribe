"""Universal clipboard paste via Wayland stdin pipe and Hyprland."""

from __future__ import annotations

import shutil
import subprocess
import time


def paste_text(text: str) -> None:
    if not text:
        return
    if not shutil.which("wl-copy"):
        return
    # Stream transcript over stdin (private pipe, never argv) so dictated text
    # is never exposed through local process inspection (/proc/*/cmdline).
    proc = subprocess.run(
        ["wl-copy"],
        input=text,
        text=True,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        return
    if shutil.which("hyprctl"):
        time.sleep(0.15)
        subprocess.run(
            ["hyprctl", "dispatch", "o.universal_paste"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
