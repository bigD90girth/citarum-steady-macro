#!/usr/bin/env python3
"""Sandbox entrypoint for the make.fun checker.

The race harness runs this file in a sandbox and expects PREDICTED.json to
appear in the output directory, so it can verify that the repo, the
predicted.gg agent and the bind order all belong to the same entry. All
this does is copy that one file — no network, no trading, no surprises.

Source: $MAKEFUN_BOT_DIR/PREDICTED.json, falling back to the repo root
(next to this file). Destination: $MAKEFUN_OUTPUT_DIR/PREDICTED.json,
falling back to /output.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def source_path() -> Path:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR")
    if bot_dir:
        candidate = Path(bot_dir) / "PREDICTED.json"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent / "PREDICTED.json"


def output_dir() -> Path:
    return Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))


def main() -> int:
    source = source_path()
    if not source.is_file():
        print(f"PREDICTED.json not found at {source}", file=sys.stderr)
        return 1
    destination_dir = output_dir()
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"could not copy PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    print(f"copied {source} -> {destination_dir / 'PREDICTED.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
