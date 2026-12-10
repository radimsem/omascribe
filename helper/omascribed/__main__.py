"""Entry point for `python -m omascribed`."""

from __future__ import annotations

import asyncio
import logging
import os

from .daemon import run_daemon


def main() -> int:
    level_name = os.environ.get("OMASCRIBED_LOG", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(run_daemon())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
