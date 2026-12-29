"""Scoped HTTP client for providers (pooled clients, proxy policy, auth injection).

Implements ``src.providers.contract.Http``. Providers never construct their own
``httpx.AsyncClient``, never read proxy/token env vars, and only receive auth
headers when the target host matches ``CredentialSpec.allowed_hosts``.
"""

from __future__ import annotations

import asyncio
import os
import weakref
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.infra.proxy import acquire_proxy, mask_proxy_url, report_proxy_outcome
from src.providers.contract import (
    CredentialSpec,
    ProviderAuthError,
    ProviderConnectError,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
)

_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]]" = (
    weakref.WeakKeyDictionary()
)


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "***")
    return out


def _resolve_credential_value(spec: CredentialSpec) -> str | None:
    for var in spec.env_vars:
        val = os.getenv(var, "").strip()
        if val:
            return val
    return None


def resolve_credentials(specs: tuple[CredentialSpec, ...]) -> tuple[bool, list[str]]:
    """Return ``(all_required_present, missing_required_names)``."""
    missing = [
        spec.name
        for spec in specs
        if spec.required and not _resolve_credential_value(spec)
    ]
    return (not missing), missing


def _get_pooled_client(proxy_url: str | None) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    bucket = _CLIENTS.setdefault(loop, {})
    key = proxy_url or ""
    cli = bucket.get(key)
    if cli is None or cli.is_closed:
        limits = httpx.Limits(max_connections=40, max_keepalive_connections=16)
        timeout = httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=5.0)
        cli = httpx.AsyncClient(
            limits=limits,
            timeout=timeout,
            follow_redirects=False,  # manual hop check prevents cross-origin auth leaks
            proxy=proxy_url or None,
        )
        bucket[key] = cli
    return cli


def _host_allowed(url: str, allowed_hosts: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    return any(host == h.lower() or host.endswith("." + h.lower()) for h in allowed_hosts)


def _parse_retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


class ScopedHttp:
    """Per-provider ``Http`` implementation owned by the manager."""

    def __init__(
        self,
        provider_name: str,
        *,
        credentials: tuple[CredentialSpec, ...] = (),
        default_timeout_s: float = 15.0,
        proxy_default: bool = False,
        proxy_url: str | None = None,
    ) -> None:
        self.provider_name = provider_name
        self._credentials = credentials
        self._default_timeout_s = default_timeout_s
        self._proxy_url = (
            proxy_url
            if proxy_url is not None
            else acquire_proxy(provider_name, proxy_default=proxy_default)
        )
        self._secrets: list[str] = []
        self._resolved_creds: list[tuple[CredentialSpec, str]] = []
        for spec in credentials:
            val = _resolve_credential_value(spec)
            if val:
                self._secrets.append(val)
                self._resolved_creds.append((spec, val))

    def _build_headers(self, url: str, user_headers: dict[str, str] | None) -> dict[str, str]:
        merged = dict(user_headers or {})
        existing_lower = {k.lower() for k in merged}
        for spec, val in self._resolved_creds:
            if not _host_allowed(url, spec.allowed_hosts):
                continue
            if spec.header.lower() in existing_lower:
                continue
            merged[spec.header] = f"{spec.scheme} {val}".strip() if spec.scheme else val
        return merged

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        data: Any | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
        max_redirects: int = 5,
    ) -> httpx.Response:
        client = _get_pooled_client(self._proxy_url)
        current_url = url
        current_params = params
        req_timeout = timeout if timeout is not None else self._default_timeout_s
        secrets_tuple = tuple(self._secrets)

        try:
            for _ in range(max_redirects + 1):
                req_headers = self._build_headers(current_url, headers)
                resp = await client.request(
                    method,
                    current_url,
                    params=current_params,
                    json=json,
                    data=data,
                    headers=req_headers,
                    timeout=req_timeout,
                )
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current_url = str(resp.url.join(loc))
                    current_params = None
                    continue

                if resp.status_code == 404 and allow_404:
                    report_proxy_outcome(self._proxy_url, ok=True)
                    return resp
                if resp.status_code in (401, 403):
                    raise ProviderAuthError(resp.status_code, f"{self.provider_name}: HTTP {resp.status_code}")
                if resp.status_code == 429:
                    raise ProviderRateLimited(
                        _parse_retry_after(resp), f"{self.provider_name}: HTTP 429"
                    )
                if resp.status_code >= 400:
                    raise ProviderHTTPError(resp.status_code, f"{self.provider_name}: HTTP {resp.status_code}")
                report_proxy_outcome(self._proxy_url, ok=True)
                return resp
            raise ProviderHTTPError(310, f"{self.provider_name}: too many redirects")
        except (ProviderAuthError, ProviderRateLimited, ProviderHTTPError):
            raise
        except httpx.TimeoutException as exc:
            report_proxy_outcome(self._proxy_url, ok=False)
            msg = _redact(str(exc), secrets_tuple)
            if self._proxy_url:
                msg = msg.replace(self._proxy_url, mask_proxy_url(self._proxy_url))
            raise ProviderTimeout(msg or "timeout") from exc
        except httpx.ConnectError as exc:
            report_proxy_outcome(self._proxy_url, ok=False)
            msg = _redact(str(exc), secrets_tuple)
            if self._proxy_url:
                msg = msg.replace(self._proxy_url, mask_proxy_url(self._proxy_url))
            raise ProviderConnectError(msg or "connect error") from exc
        except httpx.HTTPError as exc:
            report_proxy_outcome(self._proxy_url, ok=False)
            msg = _redact(str(exc), secrets_tuple)
            if self._proxy_url:
                msg = msg.replace(self._proxy_url, mask_proxy_url(self._proxy_url))
            raise ProviderHTTPError(0, msg or "http error") from exc

    async def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        return await self._request(
            "GET", url, params=params, headers=headers, timeout=timeout, allow_404=allow_404
        )

    async def post(
        self,
        url: str,
        *,
        json: Any | None = None,
        data: Any | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        return await self._request(
            "POST",
            url,
            json=json,
            data=data,
            headers=headers,
            timeout=timeout,
            allow_404=allow_404,
        )
