"""Shared OpenAPI / Swagger helpers.

Keeps ``/docs`` usable: every route is grouped under a tag, gets a unique
operation id, and admin routes show an *Authorize* button so the admin key can
be entered once in Swagger UI.
"""

from __future__ import annotations

from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.security import APIKeyHeader, HTTPBearer

TAGS_METADATA = [
    {"name": "Lyrics", "description": "Fetch lyrics (plain, line, word or syllable synced)."},
    {"name": "Metadata", "description": "Song metadata without lyrics."},
    {"name": "Catalog", "description": "Trending charts, analytics, and search suggestions."},
    {"name": "Meta", "description": "Capabilities, health and cache statistics."},
    {"name": "Admin", "description": "Admin-only: cache clearing, proxy pool and config. Use **Authorize**."},
]


def unique_operation_id(route: APIRoute) -> str:
    """``<tag>_<function name>`` - unique as long as handler names are."""
    tag = (route.tags[0] if route.tags else "api")
    return f"{str(tag).lower()}_{route.name}"


_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="AdminBearer",
    description="Admin key as a Bearer token (preferred).",
)
_key_header = APIKeyHeader(
    name="X-ADMIN-KEY",
    auto_error=False,
    scheme_name="AdminKeyHeader",
    description="Legacy admin key header.",
)


async def _declare_admin_auth(_bearer_cred=Depends(_bearer), _key=Depends(_key_header)) -> None:
    """Registers the admin security schemes in OpenAPI. Does not authorise:
    each handler still checks the key itself, exactly as before."""
    return None


ADMIN_AUTH = [Depends(_declare_admin_auth)]

# A JSON body that handlers read leniently (``{"proxy": "..."}`` or ``?proxy=``).
PROXY_BODY_DOC = {
    "requestBody": {
        "required": False,
        "description": "Alternatively pass `proxy` as a query parameter.",
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"proxy": {"type": "string", "example": "http://user:pass@host:8080"}},
                }
            }
        },
    }
}
