"""Sole sandbox entrypoint: copy receipt bytes unchanged, without keys or trading."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    source = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json"
    destination = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")) / source.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source, destination)
    except OSError as exc:
        print(f"Receipt copy failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
