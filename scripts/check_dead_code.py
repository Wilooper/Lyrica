"""Run vulture dead-code check with vulture_whitelist.py."""

from __future__ import annotations

import subprocess
import sys


def main() -> int:
    cmd = [sys.executable, "-m", "vulture", "src", "vulture_whitelist.py", "--min-confidence", "60"]
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
