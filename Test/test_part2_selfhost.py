"""Acceptance tests for Part 2 self-hosting features (S1-S11)."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.asgi import create_app
from src.cli import main as cli_main
from src.core.profiles import PROFILES, resolve_profile
from src.core.providers import redact


@pytest.fixture
def client():
    app = create_app()
    with TestClient(app) as c:
        yield c


def test_s2_profiles_complete_and_env_overrides_win(monkeypatch):
    required = {"workers", "l1_max_mb", "lookup_concurrency", "httpx_keepalive", "fast_max_parallel", "warmup", "provider_index"}
    for name, cfg in PROFILES.items():
        assert required.issubset(cfg.keys()), f"Profile {name} missing keys"

    monkeypatch.setenv("LYRICA_PROFILE", "low")
    monkeypatch.setenv("LYRICA_L1_MAX_MB", "128")
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    prof = resolve_profile()
    assert prof.name == "low"
    assert prof.l1_max_mb == 128
    assert prof.workers == 3
    assert prof.lookup_concurrency == 8


def test_s3_doctor_json_structured(capsys):
    rc = cli_main(["doctor", "--json", "--no-network"])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert "ok" in data and "checks" in data and "profile" in data
    names = {c["name"] for c in data["checks"]}
    assert {"python_version", "data_dir", "admin_key", "profile"}.issubset(names)
    assert rc in (0, 1)


def test_s4_s9_init_yes_and_check(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc = cli_main(["init", "--yes"])
    assert rc == 0
    assert (tmp_path / ".env").is_file()
    assert (tmp_path / ".lyrica.config").is_file()
    assert "ADMIN_KEY=" in (tmp_path / ".env").read_text(encoding="utf-8")

    # Running check on the generated .lyrica.config must pass
    from src.user_config import reload_user_config
    reload_user_config()
    rc_chk = cli_main(["check"])
    assert rc_chk == 0


def test_s6_admin_endpoints_protected_and_redact(client):
    with patch("src.lyrics_core.ADMIN_KEY", "test-secret-key"):
        for path in ("/admin/status.json", "/admin/doctor", "/admin/index/stats", "/admin/providers"):
            r = client.get(path)
            assert r.status_code in (401, 403), f"{path} should reject missing key"
            r_ok = client.get(path, headers={"Authorization": "Bearer test-secret-key"})
            assert r_ok.status_code == 200, f"{path} failed with valid key"

    cleaned = redact("Bearer super_secret_token_12345 failed on https://user:pass@proxy.local:8080")
    assert "super_secret_token_12345" not in cleaned
    assert "pass" not in cleaned


def test_s7_admin_status_html_under_30kb(client):
    r = client.get("/admin/status")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")
    assert len(r.content) < 30 * 1024
    assert b"Lyrica Admin Status" in r.content


def test_s8_export_and_import_roundtrip(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "provider_state.json").write_text('{"lrclib":{"state":{"state":"healthy"}}}', encoding="utf-8")
    (data_dir / "provider_index.sqlite").write_bytes(b"SQLite format 3\x00dummy")
    monkeypatch.setattr("src.config.LYRICA_DATA_DIR", str(data_dir))
    monkeypatch.chdir(tmp_path)

    archive = tmp_path / "backup.tar.gz"
    assert cli_main(["export", "--out", str(archive)]) == 0
    assert archive.is_file()

    # Wipe and restore into a fresh dir
    clean_dir = tmp_path / "data2"
    monkeypatch.setattr("src.config.LYRICA_DATA_DIR", str(clean_dir))
    assert cli_main(["import", str(archive)]) == 0
    assert (clean_dir / "provider_state.json").is_file()
    assert (clean_dir / "provider_index.sqlite").is_file()


def test_s10_prometheus_metrics(client, monkeypatch):
    monkeypatch.setenv("LYRICA_METRICS", "true")
    monkeypatch.setenv("LYRICA_METRICS_PUBLIC", "false")
    with patch("src.lyrics_core.ADMIN_KEY", "test-secret-key"):
        assert client.get("/metrics").status_code in (401, 403)
        r = client.get("/metrics", headers={"Authorization": "Bearer test-secret-key"})
        assert r.status_code == 200
        assert "lyrica_l1_bytes" in r.text
        assert "lyrica_provider_state" in r.text
