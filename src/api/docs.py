"""Shared OpenAPI / Swagger helpers.

Keeps ``/docs`` usable: every route is grouped under a tag, gets a unique
operation id, and admin routes show an *Authorize* button so the admin key can
be entered once in Swagger UI.
"""

from __future__ import annotations

from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer

TAGS_METADATA = [
    {"name": "Lyrics", "description": "Fetch lyrics (plain, line, word or syllable synced)."},
    {"name": "Metadata", "description": "Song metadata without lyrics."},
    {"name": "Catalog", "description": "Trending charts and analytics."},
    {"name": "Meta", "description": "Health, capabilities, and public cache count."},
    {"name": "Admin", "description": "Admin-only (Authorization: Bearer): diagnostics, cache, proxies, and reload."},
]


def unique_operation_id(route: APIRoute) -> str:
    """``<tag>_<function name>`` - unique as long as handler names are."""
    tag = (route.tags[0] if route.tags else "api")
    return f"{str(tag).lower()}_{route.name}"


_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="AdminBearer",
    description="Admin key as a Bearer token.",
)


async def _declare_admin_auth(_bearer_cred=Depends(_bearer)) -> None:
    """Registers the AdminBearer security scheme in OpenAPI."""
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
