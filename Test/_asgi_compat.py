"""ASGI test-client shim with a Flask-compatible surface.

The existing suite was written against Flask's ``app.test_client()`` and
``response.get_json()``. During the FastAPI migration this adapter keeps those
calls working on top of ``starlette.testclient.TestClient`` so the tests keep
their coverage without a wholesale rewrite.

Import from tests as::

    from _asgi_compat import create_app
    client = create_app().test_client()
"""

from __future__ import annotations

from starlette.testclient import TestClient


class _Response:
    """httpx.Response with the two Flask attributes the tests use."""

    def __init__(self, response):
        self._r = response
        self.status_code = response.status_code
        self.headers = response.headers
        self.data = response.content
        self.text = response.text

    def get_json(self, *args, **kwargs):
        try:
            return self._r.json()
        except Exception:
            return None

    def json(self):
        return self._r.json()


class _Client:
    def __init__(self, app_wrapper):
        self.application = app_wrapper
        self._c = TestClient(app_wrapper._app)

    def test_client(self):
        return _Client(self.application)

    def _wrap(self, r):
        return _Response(r)

    def get(self, url, **kw):
        return self._wrap(self._c.get(url, **kw))

    def post(self, url, **kw):
        return self._wrap(self._c.post(url, **kw))

    def put(self, url, **kw):
        return self._wrap(self._c.put(url, **kw))

    def delete(self, url, **kw):
        return self._wrap(self._c.delete(url, **kw))

    def patch(self, url, **kw):
        return self._wrap(self._c.patch(url, **kw))

    def options(self, url, **kw):
        return self._wrap(self._c.options(url, **kw))

    def head(self, url, **kw):
        return self._wrap(self._c.head(url, **kw))

    def open(self, *args, **kwargs):
        return self._wrap(self._c.request(*args, **kwargs))


class _App:
    """Minimal stand-in for the Flask app object (``.config`` + ``.test_client``)."""

    def __init__(self):
        from src.asgi import create_app as _make

        self._app = _make()
        self.config: dict = {}
        self.application = self

    def test_client(self):
        return _Client(self)


def create_app():  # noqa: D401 - drop-in replacement
    return _App()


app = create_app()
