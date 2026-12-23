# Copyright 2026 MSPbots.ai
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Async client for the Rootly REST API (v1, JSON:API)."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

from ._json import error_envelope
from .config import API_BASE_URL, JSON_API

logger = logging.getLogger("rootly_mcp.api")

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_MAX_RETRIES = 2
_MAX_BACKOFF_SECONDS = 20.0
# Whole-call budget including retries; the gateway times a tool call out at 120s.
_CALL_BUDGET_SECONDS = 100.0

# One connection pool for the process. It never holds credentials: the
# Authorization header is built per request from the caller's own token, so
# sharing the pool across tenants is safe.
_shared_http_client: httpx.AsyncClient | None = None


class _RejectAllCookies(DefaultCookiePolicy):
    """Never store or send a cookie: the HTTP client is shared by every tenant."""

    def set_ok(self, cookie, request) -> bool:  # noqa: ANN001 - stdlib signature
        return False

    def return_ok(self, cookie, request) -> bool:  # noqa: ANN001 - stdlib signature
        return False


def _no_cookies() -> CookieJar:
    # A plain CookieJar: httpx uses it as is (an httpx.Cookies would be copied into a default jar).
    return CookieJar(policy=_RejectAllCookies())


def _get_shared_http_client() -> httpx.AsyncClient:
    global _shared_http_client
    if _shared_http_client is None:
        _shared_http_client = httpx.AsyncClient(cookies=_no_cookies(), timeout=_TIMEOUT)
    return _shared_http_client


# status_code -> (error code, retryable). 0 means no HTTP response at all
# (connection error or timeout).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def classify_status(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    if status_code >= 400:
        return "invalid_argument", False
    return "upstream_error", True


UNKNOWN_OUTCOME = (
    "Result unknown: the change may already have been carried out. "
    "Check in Rootly first; do not run it again before that."
)
NOT_CARRIED_OUT = (
    "Not carried out: Rootly is rate limiting (HTTP 429). Nothing was changed. Wait a moment, then it can be sent again."
)


class RootlyError(Exception):
    """An error from Rootly. ``write`` marks a request that changes data: its failures are worded by what is known
    about the change (refused, not carried out, or unknown) and are never marked retryable, except a 429.
    ``unknown`` marks a write whose HTTP status looks fine but whose answer confirms nothing."""

    def __init__(self, status_code: int, message: str, *, write: bool = False, unknown: bool = False):
        self.status_code = status_code
        self.message = message
        self.write = write
        self.unknown = unknown
        super().__init__(f"Rootly API error {status_code}: {message}")

    def to_envelope(self) -> str:
        if self.write:
            if self.status_code == 429:
                return error_envelope("rate_limited", NOT_CARRIED_OUT, True)
            refused = 400 <= self.status_code < 500 and self.status_code != 408 and not self.unknown
            if not refused:
                return error_envelope("upstream_error", UNKNOWN_OUTCOME, False)
            code, _ = classify_status(self.status_code)
            return error_envelope(code, self.message, False)
        code, retryable = classify_status(self.status_code)
        return error_envelope(code, self.message, retryable)


@dataclass(frozen=True)
class RootlyCredentials:
    api_token: str

    def __repr__(self) -> str:  # never leak the token into logs or tracebacks
        return "RootlyCredentials(api_token=<redacted>)"


class RootlyClient:
    """Thin wrapper over the Rootly API for one caller's token."""

    def __init__(self, credentials: RootlyCredentials, http_client: httpx.AsyncClient | None = None):
        self._credentials = credentials
        self._http = http_client
        self.base_url = API_BASE_URL
        self.sent_write = False

    def _client(self) -> httpx.AsyncClient:
        return self._http or _get_shared_http_client()

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: Any = None,
        extra_headers: dict[str, str] | None = None,
        write: bool | None = None,
    ) -> Any:
        write = method.upper() != "GET" if write is None else write
        self.sent_write = self.sent_write or write
        url = f"{self.base_url}/{path.strip('/')}"
        query = {k: _param_value(v) for k, v in (params or {}).items() if v is not None}
        headers = {"Authorization": f"Bearer {self._credentials.api_token}", "Accept": JSON_API}
        for k, v in (extra_headers or {}).items():  # spec-declared headers (e.g. Idempotency-Key); never auth/content headers
            if k.lower() not in ("authorization", "accept", "content-type", "content-length", "host"):
                headers[k] = v
        content = None
        if body is not None:
            headers["Content-Type"] = JSON_API
            content = json.dumps(body).encode("utf-8")
        started = time.monotonic()
        attempt = 0
        while True:
            t0 = time.monotonic()
            resp: httpx.Response | None = None
            error: RootlyError | None = None
            try:
                resp = await self._client().request(method, url, params=query, content=content, headers=headers)
                status = resp.status_code
            except httpx.TimeoutException:
                status, error = 0, RootlyError(0, f"Timed out calling Rootly ({method} {path})", write=write)
            except httpx.RequestError as e:
                status = 0
                error = RootlyError(0, f"Network error calling Rootly ({method} {path}): {type(e).__name__}", write=write)

            logger.info(
                "rootly_api method=%s path=%s status=%s ms=%d attempt=%d",
                method, path, status, (time.monotonic() - t0) * 1000, attempt,
            )

            # 429 is refused before processing, so any method may retry it; other
            # failures are retried only for reads, so a write never runs twice.
            retryable = status == 429 or (not write and (status == 0 or status >= 500))
            if retryable and attempt < _MAX_RETRIES:
                delay = _retry_delay(resp, attempt)
                if time.monotonic() - started + delay < _CALL_BUDGET_SECONDS:
                    attempt += 1
                    await asyncio.sleep(delay)
                    continue
            if error is not None:
                raise error
            assert resp is not None
            if resp.status_code >= 400:
                raise RootlyError(resp.status_code, _error_message(resp, path), write=write)
            if 300 <= resp.status_code < 400:  # redirects are never followed
                raise RootlyError(resp.status_code, f"Rootly answered with a redirect (HTTP {resp.status_code}) for {path}", write=write, unknown=True)
            data = _parse_body(resp)
            if write and resp.status_code != 204 and (data is None or (isinstance(data, dict) and set(data) == {"raw_response"})):
                # a change answered with no usable body confirms nothing
                raise RootlyError(resp.status_code, f"Rootly answered HTTP {resp.status_code} without a JSON body for {path}", write=True, unknown=True)
            return data


class SpecClient:
    """Adapter the spec-generated tools (tools/generated.py) call: ``request(method, path, params=, json_body=)``.

    Paths in the generated table are the spec's (``/v1/...``); RootlyClient already
    carries the ``/v1`` base, so it is stripped here. Credentials stay in RootlyClient.
    """

    def __init__(self, client: "RootlyClient"):
        self._client = client

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,  # spec-declared headers only; content type stays JSON:API
        side_effect: bool = False,
    ) -> Any:
        if path.startswith("/v1/"):
            path = path[3:]
        return await self._client.request(method, path, params=params, body=json_body, extra_headers=headers, write=True if side_effect else None)


def _param_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _retry_delay(resp: httpx.Response | None, attempt: int) -> float:
    if resp is not None:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, min(float(retry_after), _MAX_BACKOFF_SECONDS))
            except ValueError:
                pass
    return min(float(2**attempt), _MAX_BACKOFF_SECONDS)


def _parse_body(resp: httpx.Response) -> Any:
    if not resp.content or not resp.content.strip():
        return None
    try:
        return resp.json()
    except ValueError:
        return {"raw_response": resp.text[:2000]}


def _error_message(resp: httpx.Response, path: str) -> str:
    """JSON:API errors: {"errors": [{"title", "detail", "source": {"pointer"}}]}."""
    fallback = f"Rootly returned HTTP {resp.status_code} for {path}"
    try:
        payload = resp.json()
    except ValueError:
        text = resp.text.strip()
        return f"{fallback}: {text[:300]}" if text else fallback
    parts: list[str] = []
    if isinstance(payload, dict):
        for item in payload.get("errors") or []:
            if not isinstance(item, dict):
                continue
            text = item.get("detail") or item.get("title") or ""
            pointer = (item.get("source") or {}).get("pointer") if isinstance(item.get("source"), dict) else None
            if pointer:
                text = f"{pointer.rsplit('/', 1)[-1]}: {text}"
            if text:
                parts.append(str(text))
        if not parts and isinstance(payload.get("error"), str):
            parts.append(payload["error"])
    return f"{fallback}: {' | '.join(parts)[:500]}" if parts else fallback
