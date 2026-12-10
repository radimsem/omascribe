"""Universal clipboard paste via Omarchy."""

from __future__ import annotations

import shutil
import subprocess


def paste_text(text: str) -> None:
    if not text:
        return
    if shutil.which("omarchy-clipboard-paste-text"):
        subprocess.run(["omarchy-clipboard-paste-text", "--universal", text], check=False)
    elif shutil.which("wl-copy"):
        subprocess.run(["wl-copy"], input=text, text=True, check=False)
