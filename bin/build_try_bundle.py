#!/usr/bin/env python3
"""Pack what the live terminal on the site mounts into the guest into one JSON file.

    python3 bin/build_try_bundle.py            # rewrites site/assets/try-bundle.json
    python3 bin/build_try_bundle.py --check    # exit 1 if the file on disk is stale

The site is served from one directory, so the open-core scripts (which live outside it) are
copied into the bundle as text. The bundle holds no timestamps and sorts its keys: the same
tree gives the same bytes, and a test compares it with the sources.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "site" / "assets" / "try-bundle.json"
FILES = (
    "LICENSE",
    "hooks/guard_bash.py",
    "hooks/stop_gate.py",
    "bin/loop_lag.py",
    "bin/pr_stats.py",
    "bin/watch_release.py",
    "bin/wilson.py",
    "demo/make_demo_repo.sh",
    "demo/prs.json",
)


def build() -> str:
    files = {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}
    apks = sorted(p.name for p in (ROOT / "site" / "vendor" / "apk").glob("*.apk"))
    return json.dumps({"files": files, "apks": apks}, indent=1, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    text = build()
    if "--check" in argv:
        return 0 if OUT.is_file() and OUT.read_text(encoding="utf-8") == text else 1
    OUT.write_text(text, encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(text)} bytes, {len(FILES)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
