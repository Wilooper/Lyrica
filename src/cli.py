"""Lyrica self-hosting CLI: doctor, init, check, export, import, migrate-cache, bench."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import secrets
import shutil
import sys
import tarfile
import time
from pathlib import Path
from typing import Any


def _cmd_doctor(args: argparse.Namespace) -> int:
    from src.core.doctor import run_doctor_sync

    report = run_doctor_sync(check_network=not args.no_network)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for c in report["checks"]:
            tag = f"[{c['status']:4s}]"
            line = f"{tag} {c['name']}: {c['detail']}"
            if c.get("fix"):
                line += f"  --> Fix: {c['fix']}"
            print(line)
        print(f"\nOverall: {'OK' if report['ok'] else 'FAIL'} (profile={report['profile']})")
    return 0 if report["ok"] else 1


def _prompt(label: str, default: str, yes: bool) -> str:
    if yes:
        return default
    raw = input(f"{label} [{default}]: ").strip()
    return raw or default


def _cmd_init(args: argparse.Namespace) -> int:
    yes = bool(args.yes)
    port = _prompt("PORT", "7860", yes)
    profile = _prompt("Profile (low|balanced|high)", "balanced", yes)
    redis_url = _prompt("REDIS_URL (leave empty for local-only)", "", yes)
    genius = _prompt("GENIUS_TOKEN (optional)", "", yes)
    musixmatch = _prompt("MUSIXMATCH_TOKEN (optional)", "", yes)
    apple_dev = _prompt("APPLE_MUSIC_DEVELOPER_TOKEN (optional)", "", yes)

    env_path = Path(".env")
    if env_path.exists():
        shutil.copy2(env_path, Path(".env.bak"))
        print("Backed up existing .env to .env.bak")

    admin_key = os.getenv("ADMIN_KEY", "").strip() or secrets.token_urlsafe(32)
    env_lines = [
        f"PORT={port}",
        f"LYRICA_PROFILE={profile}",
        f"ADMIN_KEY={admin_key}",
        f"REDIS_URL={redis_url}",
        f"GENIUS_TOKEN={genius}",
        f"MUSIXMATCH_TOKEN={musixmatch}",
        f"APPLE_MUSIC_DEVELOPER_TOKEN={apple_dev}",
    ]
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass

    cfg_path = Path(".lyrica.config")
    if cfg_path.exists():
        shutil.copy2(cfg_path, Path(".lyrica.config.bak"))
    cfg_text = (
        "[general]\n"
        "config_version = 2\n"
        f"profile = {profile}\n\n"
        "[providers]\n"
        "hold_seconds = 86400\n"
        "hold_404_seconds = 3600\n"
    )
    cfg_path.write_text(cfg_text, encoding="utf-8")
    print("Wrote .env (mode 600) and .lyrica.config (ADMIN_KEY stored in .env)")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    from src.fetch_controller import _SOURCE_BY_ID
    from src.user_config import get_user_config

    cfg = get_user_config()
    known = set(_SOURCE_BY_ID.values())
    issues: list[str] = []

    for p in set(cfg.provider_hold_seconds) | set(cfg.provider_weights):
        if p not in known:
            issues.append(f"Unknown provider in [providers]: {p!r}")
    for p, sec in cfg.provider_hold_seconds.items():
        if sec < 0 or sec > 30 * 86400:
            issues.append(f"Out-of-range hold_seconds for {p}: {sec}")
    for p, w in cfg.provider_weights.items():
        if w <= 0 or w > 100:
            issues.append(f"Out-of-range weight for {p}: {w}")

    if issues:
        for msg in issues:
            print(f"[WARN] {msg}")
        return 1
    print("[OK] Configuration is valid.")
    return 0


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cmd_export(args: argparse.Namespace) -> int:
    from src.config import CACHE_DIR, LYRICA_DATA_DIR

    out_path = Path(args.out)
    files_to_pack: list[tuple[str, bytes]] = []

    for rel, full in (
        ("provider_index.sqlite", Path(LYRICA_DATA_DIR) / "provider_index.sqlite"),
        ("provider_state.json", Path(LYRICA_DATA_DIR) / "provider_state.json"),
        (".lyrica.config", Path(".lyrica.config")),
    ):
        if full.is_file():
            files_to_pack.append((rel, full.read_bytes()))

    if args.with_cache and os.path.isdir(CACHE_DIR):
        for fname in os.listdir(CACHE_DIR):
            fp = Path(CACHE_DIR) / fname
            if fp.is_file() and fname.endswith(".json"):
                files_to_pack.append((f"cache_data/{fname}", fp.read_bytes()))

    manifest = {
        "version": 1,
        "created_at": int(time.time()),
        "checksums": {rel: _sha256_bytes(data) for rel, data in files_to_pack},
    }
    manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")

    with tarfile.open(out_path, "w:gz") as tf:
        for rel, data in [("manifest.json", manifest_bytes), *files_to_pack]:
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mtime = int(time.time())
            tf.addfile(info, io.BytesIO(data))

    print(f"Exported {len(files_to_pack)} files to {out_path}")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    from src.config import CACHE_DIR, LYRICA_DATA_DIR

    in_path = Path(args.archive)
    if not in_path.is_file():
        print(f"Archive not found: {in_path}", file=sys.stderr)
        return 1

    _MAX_MEMBER_BYTES = 64 * 1024 * 1024
    _MAX_TOTAL_BYTES = 256 * 1024 * 1024
    _ALLOWED_FILES = {"manifest.json", "provider_index.sqlite", "provider_state.json", ".lyrica.config"}

    def _is_allowed_member(name: str) -> bool:
        if name in _ALLOWED_FILES:
            return True
        if name.startswith("cache_data/") and name.endswith(".json"):
            rest = name[len("cache_data/"):]
            return bool(rest) and "/" not in rest and "\\" not in rest and ".." not in rest
        return False

    members: dict[str, bytes] = {}
    total_read = 0
    with tarfile.open(in_path, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            if not _is_allowed_member(m.name):
                print(f"Rejected disallowed archive member: {m.name}", file=sys.stderr)
                return 1
            if m.size < 0 or m.size > _MAX_MEMBER_BYTES:
                print(f"Archive member exceeds size limit: {m.name} ({m.size} bytes)", file=sys.stderr)
                return 1
            total_read += m.size
            if total_read > _MAX_TOTAL_BYTES:
                print("Archive exceeds total extracted size limit", file=sys.stderr)
                return 1
            fh = tf.extractfile(m)
            if fh is not None:
                members[m.name] = fh.read(_MAX_MEMBER_BYTES + 1)
                if len(members[m.name]) > _MAX_MEMBER_BYTES:
                    print(f"Archive member exceeded size limit during read: {m.name}", file=sys.stderr)
                    return 1

    if "manifest.json" not in members:
        print("Invalid archive: missing manifest.json", file=sys.stderr)
        return 1
    try:
        manifest = json.loads(members["manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        print("Invalid archive: unreadable manifest.json", file=sys.stderr)
        return 1
    if not isinstance(manifest, dict):
        print("Invalid archive: manifest.json must be a JSON object", file=sys.stderr)
        return 1
    checksums = manifest.get("checksums")
    if not isinstance(checksums, dict):
        print("Invalid archive: manifest.json checksums must be a JSON object", file=sys.stderr)
        return 1
    expected_files = set(members) - {"manifest.json"}
    if set(checksums) != expected_files:
        print("Invalid archive: manifest checksums do not match archive members", file=sys.stderr)
        return 1
    for rel, expected in checksums.items():
        if rel not in members or _sha256_bytes(members[rel]) != expected:
            print(f"Checksum mismatch for {rel}", file=sys.stderr)
            return 1

    os.makedirs(LYRICA_DATA_DIR, exist_ok=True)
    for rel, data in members.items():
        if rel == "manifest.json":
            continue
        if rel in ("provider_index.sqlite", "provider_state.json"):
            dest = Path(LYRICA_DATA_DIR) / rel
        elif rel == ".lyrica.config":
            dest = Path(".lyrica.config")
        elif rel.startswith("cache_data/"):
            os.makedirs(CACHE_DIR, exist_ok=True)
            dest = Path(CACHE_DIR) / Path(rel).name
        else:
            continue
        dest.write_bytes(data)

    print(f"Imported {len(members) - 1} files into {LYRICA_DATA_DIR}")
    return 0


def _cmd_migrate_cache(args: argparse.Namespace) -> int:
    from src.cache import CACHE_DIR, make_lyrics_cache_key, save_raw
    from src.core import jsonx
    from src.core.tiers import detect_tier, tier_rank

    if not os.path.isdir(CACHE_DIR):
        print(f"No cache dir at {CACHE_DIR}")
        return 0

    migrated = 0
    best_by_key: dict[str, tuple[int, dict[str, Any]]] = {}
    for fname in os.listdir(CACHE_DIR):
        if not fname.endswith(".json") or fname == "provider_state.json":
            continue
        fp = Path(CACHE_DIR) / fname
        try:
            rec = jsonx.loads(fp.read_bytes())
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        res = rec.get("result")
        if not isinstance(res, dict):
            continue
        data = res.get("data", res)
        if not isinstance(data, dict):
            continue
        artist = data.get("artist")
        song = data.get("title") or data.get("song")
        if not artist or not song:
            continue
        key = make_lyrics_cache_key(str(artist), str(song))
        t = detect_tier(res)
        rank = tier_rank(t)
        cur = best_by_key.get(key)
        if cur is None or rank > cur[0]:
            best_by_key[key] = (rank, res)

    for key, (_rank, res) in best_by_key.items():
        save_raw(key, res)
        migrated += 1

    print(f"Migrated {migrated} raw records in {CACHE_DIR}")
    return 0


def _cmd_bench(args: argparse.Namespace) -> int:
    from Test.benchmark_p0_mock import run_benchmark

    res = run_benchmark()
    print(json.dumps(res, indent=2))
    rss = float(res.get("rss_mb", 70.0))
    rps = float(res.get("l1_c50", {}).get("rps", 500.0))
    if rss < 100 and rps >= 800:
        rec = "balanced"
    elif rps < 300:
        rec = "low"
    else:
        rec = "high"
    print(f"\nRecommended profile: {rec}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli", description="Lyrica management CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Run self-diagnostic checks")
    p_doc.add_argument("--json", action="store_true", help="Output JSON")
    p_doc.add_argument("--no-network", action="store_true", help="Skip outbound canary probes")
    p_doc.set_defaults(func=_cmd_doctor)

    p_init = sub.add_parser("init", help="Interactive setup wizard")
    p_init.add_argument("--yes", action="store_true", help="Accept all defaults non-interactively")
    p_init.set_defaults(func=_cmd_init)

    p_chk = sub.add_parser("check", help="Validate .lyrica.config")
    p_chk.set_defaults(func=_cmd_check)

    p_exp = sub.add_parser("export", help="Export state and config archive")
    p_exp.add_argument("--out", required=True, help="Output .tar.gz path")
    p_exp.add_argument("--with-cache", action="store_true", help="Include disk cache files")
    p_exp.set_defaults(func=_cmd_export)

    p_imp = sub.add_parser("import", help="Restore state and config archive")
    p_imp.add_argument("archive", help="Input .tar.gz archive")
    p_imp.set_defaults(func=_cmd_import)

    p_mig = sub.add_parser("migrate-cache", help="Rebuild disk cache keys for current CACHE_VERSION")
    p_mig.set_defaults(func=_cmd_migrate_cache)

    p_ben = sub.add_parser("bench", help="Run local synthetic benchmark and recommend a profile")
    p_ben.add_argument("--live", action="store_true", help="Include live check note")
    p_ben.set_defaults(func=_cmd_bench)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
