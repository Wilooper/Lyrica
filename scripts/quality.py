#!/usr/bin/env python3
"""Cross-platform quality gate runner for Lyrica.

Runs mandatory and optional/CI-enforced checks in order and reports
PASS / FAIL / SKIP (optional tool missing) for each check.

Usage:
    python scripts/quality.py           # local mode: skip missing optional tools
    python scripts/quality.py --strict  # CI mode: missing optional tools fail
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Check:
    name: str
    cmd: tuple[str, ...]
    mandatory: bool
    tool: str | None = None  # external CLI executable to check via shutil.which


def build_checks(python: str) -> list[Check]:
    return [
        # Mandatory checks (always required)
        Check(
            name="compileall",
            cmd=(python, "-m", "compileall", "-q", "src", "run.py"),
            mandatory=True,
        ),
        Check(
            name="pytest",
            cmd=(python, "-m", "pytest", "Test/", "-q", "--tb=short"),
            mandatory=True,
        ),
        Check(
            name="verify_docs",
            cmd=(python, "scripts/verify_docs.py"),
            mandatory=True,
        ),
        # Optional / CI-enforced checks (fail if missing when --strict is set)
        Check(
            name="ruff check",
            cmd=("ruff", "check", "src", "Test", "scripts"),
            mandatory=False,
            tool="ruff",
        ),
        Check(
            name="ruff format",
            cmd=("ruff", "format", "--check", "src", "Test", "scripts"),
            mandatory=False,
            tool="ruff",
        ),
        Check(
            name="mypy",
            cmd=("mypy", "src"),
            mandatory=False,
            tool="mypy",
        ),
        Check(
            name="bandit",
            cmd=("bandit", "-q", "-r", "src", "-ll"),
            mandatory=False,
            tool="bandit",
        ),
        Check(
            name="pip-audit",
            cmd=("pip-audit", "-r", "requirements.txt"),
            mandatory=False,
            tool="pip-audit",
        ),
        Check(
            name="gitleaks",
            cmd=("gitleaks", "detect", "--no-banner"),
            mandatory=False,
            tool="gitleaks",
        ),
    ]


def run_check(check: Check, strict: bool) -> str:
    """Execute a single check and return one of: PASS, FAIL, SKIP."""
    if check.tool is not None and shutil.which(check.tool) is None:
        if strict or check.mandatory:
            print(f"[FAIL] {check.name}: required tool '{check.tool}' not found", flush=True)
            return "FAIL"
        print(f"[SKIP] {check.name} (optional tool missing: {check.tool})", flush=True)
        return "SKIP"

    print(f"\n==> Running: {check.name} ({' '.join(check.cmd)})", flush=True)
    result = subprocess.run(check.cmd, cwd=REPO_ROOT, check=False)
    if result.returncode == 0:
        print(f"[PASS] {check.name}", flush=True)
        return "PASS"

    print(f"[FAIL] {check.name} (exit code {result.returncode})", flush=True)
    return "FAIL"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Lyrica quality gate checks.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat missing optional tools and any check failure as fatal.",
    )
    args = parser.parse_args(argv)

    checks = build_checks(sys.executable)
    results: list[tuple[Check, str]] = []

    for check in checks:
        status = run_check(check, strict=args.strict)
        results.append((check, status))

    print("\n" + "=" * 60)
    print("Quality Gate Summary")
    print("=" * 60)
    for check, status in results:
        kind = "mandatory" if check.mandatory else "optional"
        if status == "SKIP":
            detail = "SKIP (optional tool missing)"
        else:
            detail = status
        print(f"  {check.name:<15} [{kind:<9}] {detail}")

    mandatory_failed = any(check.mandatory and status == "FAIL" for check, status in results)
    any_failed = any(status == "FAIL" for _, status in results)

    passed = sum(1 for _, s in results if s == "PASS")
    failed = sum(1 for _, s in results if s == "FAIL")
    skipped = sum(1 for _, s in results if s == "SKIP")
    print("-" * 60)
    print(f"Totals: {passed} PASS, {failed} FAIL, {skipped} SKIP")

    if mandatory_failed or (args.strict and any_failed):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
