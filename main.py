"""Sandbox entrypoint for predicted-perps-week-01.

Runs offline with the Python standard library only. It copies the bind
receipt (PREDICTED.json, committed at the repository root) into the
grading output directory. The live trading bot is bot.py and runs on the
entrant's own machine; no secrets ever live in this repository.
"""

import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    if not os.path.isfile(source):
        print("PREDICTED.json missing at repository root", file=sys.stderr)
        return 1
    out_dir = os.environ.get("OUTPUT_DIR", "/output")
    try:
        os.makedirs(out_dir, exist_ok=True)
        dest = os.path.join(out_dir, "PREDICTED.json")
        shutil.copyfile(source, dest)
    except OSError:
        # Local dry-runs may not be able to write /output; fall back to a
        # plain ./output folder so the copy can still be verified.
        fallback = os.path.join(os.getcwd(), "output")
        os.makedirs(fallback, exist_ok=True)
        dest = os.path.join(fallback, "PREDICTED.json")
        shutil.copyfile(source, dest)
    print(f"copied PREDICTED.json -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
