"""Wave 1 Group C tests: Deployment, Config, and Docs."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


# ── Issue 29: No curl healthcheck override in compose files ──────────────────


@pytest.mark.parametrize("compose_file", ["docker-compose.yml", "docker-compose.minimal.yml"])
def test_compose_no_curl_healthcheck_override(compose_file: str) -> None:
    data = yaml.safe_load(_read(compose_file))
    lyrica = data["services"]["lyrica"]
    hc = lyrica.get("healthcheck")
    if hc is not None:
        test_cmd = hc.get("test", [])
        joined = " ".join(test_cmd) if isinstance(test_cmd, list) else str(test_cmd)
        assert "curl" not in joined.lower(), f"{compose_file} must not override healthcheck with curl"


def test_dockerfile_uses_python_stdlib_healthcheck() -> None:
    content = _read("Dockerfile")
    assert "HEALTHCHECK" in content
    assert "urllib.request" in content
    # Ensure curl is not invoked as the healthcheck command (ignoring comments)
    hc_lines = [
        line
        for line in content.splitlines()
        if not line.lstrip().startswith("#") and ("HEALTHCHECK" in line or "urllib.request" in line)
    ]
    assert all("curl" not in line.lower() for line in hc_lines)


# ── Issue 30: Dockerfile copies no secrets & compose documents .lyrica.config ─


def test_dockerfile_copies_only_runtime_code_no_secrets() -> None:
    content = _read("Dockerfile")
    copy_lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip().startswith("COPY ") and "--from=" not in line
    ]
    assert copy_lines, "Expected COPY instructions in Dockerfile"
    for line in copy_lines:
        assert ".env" not in line, f"Dockerfile must not copy .env: {line}"
        assert ".lyrica.config" not in line, f"Dockerfile must not copy .lyrica.config: {line}"
        assert "admin_key" not in line, f"Dockerfile must not copy admin_key: {line}"
        # Reject broad `COPY . .`
        parts = [p for p in line.split() if not p.startswith("--")]
        assert not (len(parts) >= 3 and parts[1] == "."), f"Dockerfile must not do broad COPY . .: {line}"


def test_compose_documents_optional_lyrica_config_mount() -> None:
    content = _read("docker-compose.yml")
    assert ".lyrica.config" in content, "docker-compose.yml should document optional .lyrica.config mount"
    assert ":ro" in content, "Optional .lyrica.config mount should be read-only (:ro)"
    # Must NOT unconditionally mount a host .lyrica.config that may not exist
    data = yaml.safe_load(content)
    volumes = data["services"]["lyrica"].get("volumes") or []
    for vol in volumes:
        assert ".lyrica.config" not in str(vol), (
            "Do not unconditionally bind-mount .lyrica.config (breaks `docker compose up` if absent)"
        )


# ── Issue 32: Apple Music user token aliases & .env.example docs ─────────────


def test_config_accepts_both_apple_music_user_token_and_music_user_token(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.config as cfg

    # Only MUSIC_USER_TOKEN set
    monkeypatch.delenv("APPLE_MUSIC_USER_TOKEN", raising=False)
    monkeypatch.setenv("MUSIC_USER_TOKEN", "mut-only-token")
    importlib.reload(cfg)
    assert cfg.APPLE_MUSIC_USER_TOKEN == "mut-only-token"
    assert cfg.MUSIC_USER_TOKEN == "mut-only-token"

    # Only APPLE_MUSIC_USER_TOKEN set
    monkeypatch.setenv("APPLE_MUSIC_USER_TOKEN", "amut-only-token")
    monkeypatch.delenv("MUSIC_USER_TOKEN", raising=False)
    importlib.reload(cfg)
    assert cfg.APPLE_MUSIC_USER_TOKEN == "amut-only-token"
    assert cfg.MUSIC_USER_TOKEN == "amut-only-token"

    # Both set -> APPLE_MUSIC_USER_TOKEN takes precedence
    monkeypatch.setenv("APPLE_MUSIC_USER_TOKEN", "amut-preferred")
    monkeypatch.setenv("MUSIC_USER_TOKEN", "mut-fallback")
    importlib.reload(cfg)
    assert cfg.APPLE_MUSIC_USER_TOKEN == "amut-preferred"
    assert cfg.MUSIC_USER_TOKEN == "amut-preferred"


@pytest.mark.parametrize(
    "var_name",
    [
        "APPLE_MUSIC_USER_TOKEN",
        "MUSIC_USER_TOKEN",
        "TRUSTED_PROXIES",
        "LYRICA_PROVIDER_<NAME>_RPM",
        "LYRICA_PROVIDER_<NAME>_TIMEOUT",
        "BETTER_LYRICS_API_KEY",
    ],
)
def test_env_example_documents_required_vars(var_name: str) -> None:
    content = _read(".env.example")
    assert var_name in content, f".env.example must document {var_name}"


# ── Issue 13: UPGRADING.md ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "needle",
    [
        "7860",
        "/lyrics/",
        "/v2/lyrics",
        "netease",
        "megalobiz",
        "musixmatch",
        "/suggestion",
        "/api/jiosaavn",
        "?key=",
        "?proxy=",
        "TRUSTED_PROXIES",
        "CORS_ORIGINS",
        "LYRICA_CORS_ORIGINS",
        "LYRICA_RATELIMIT_LIMIT",
        "LYRICA_PROFILE=low",
        "512",
        "BETTER_LYRICS_API_KEY",
        "Redis",
    ],
)
def test_upgrading_md_covers_v1_to_v2_changes(needle: str) -> None:
    path = REPO_ROOT / "UPGRADING.md"
    assert path.is_file(), "UPGRADING.md must exist"
    content = path.read_text(encoding="utf-8")
    assert needle in content, f"UPGRADING.md must mention {needle!r}"
