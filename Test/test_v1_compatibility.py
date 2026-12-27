import pytest
from fastapi.testclient import TestClient

from src.asgi import app
from src.cache import clear_cache
from src.sources import ALL_FETCHERS


@pytest.fixture
def client(monkeypatch):
    async def fetch(artist, song, timestamps=False, **kwargs):
        if song == "Missing":
            return None
        result = {"source": "lrclib", "artist": artist, "title": song,
                  "lyrics": "hello there\nwide world", "hasTimestamps": bool(timestamps)}
        if timestamps:
            result["timed_lyrics"] = [{"text": "hello there", "start_time": 1000, "end_time": 2000},
                                      {"text": "wide world", "start_time": 2000, "end_time": 3000}]
        return result

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fetch)
    clear_cache()
    yield TestClient(app)
    clear_cache()


def test_plain_request_keeps_v1_shape(client):
    body = client.get("/lyrics/?artist=a&song=Hello").json()
    assert body["status"] == "success"
    assert body["data"]["lyrics"] == "hello there\nwide world"
    assert "timed_lyrics" not in body["data"]


def test_timestamps_request_keeps_v1_shape(client):
    body = client.get("/lyrics/?artist=a&song=Hello&timestamps=true").json()
    assert body["data"]["timed_lyrics"][0]["start_time"] == 1000


def test_not_found_and_bad_request(client):
    missing = client.get("/lyrics/?artist=a&song=Missing")
    assert missing.status_code == 200 and missing.json()["status"] == "error"
    assert client.get("/lyrics/").status_code == 400


def test_cross_origin_allowed_by_default(client):
    response = client.get("/lyrics/?artist=a&song=Hello", headers={"Origin": "https://x.example"})
    assert response.headers["access-control-allow-origin"] == "*"
