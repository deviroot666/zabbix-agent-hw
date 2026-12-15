"""Zabbix JSON-RPC API client (read-only).

- Token goes in the "Authorization: Bearer" header (Zabbix 8.0 API docs).
- Only methods in ALLOWED_METHODS can be called. The Zabbix role allow list
  enforces the same rule on the server side; this is a second guard.
- Every request has a timeout and a response size cap.
"""
from __future__ import annotations

import httpx

ALLOWED_METHODS = frozenset(
    {"problem.get", "trigger.get", "host.get", "item.get", "history.get"}
)

DEFAULT_TIMEOUT_S = 10.0
CONNECT_TIMEOUT_S = 3.0
MAX_RESPONSE_BYTES = 2_000_000


class ZabbixError(Exception):
    """Raised for any API failure. The message never contains the token."""


class ZabbixClient:
    def __init__(
        self,
        url: str,
        token: str,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not url:
            raise ZabbixError("ZABBIX_URL is not set")
        if not token:
            raise ZabbixError("ZABBIX_API_TOKEN is not set")
        self._url = url
        self._token = token
        self._timeout = httpx.Timeout(timeout_s, connect=CONNECT_TIMEOUT_S)
        self._transport = transport  # tests inject a mock transport
        self._next_id = 1

    async def call(self, method: str, params: dict) -> object:
        if method not in ALLOWED_METHODS:
            raise ZabbixError(f"method not allowed: {method}")
        body = {"jsonrpc": "2.0", "method": method, "params": params, "id": self._next_id}
        self._next_id += 1
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json-rpc",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                resp = await client.post(self._url, json=body, headers=headers)
        except httpx.TimeoutException:
            raise ZabbixError(f"{method}: timeout ({self._timeout.read}s)") from None
        except httpx.HTTPError as e:
            raise ZabbixError(f"{method}: connection error ({type(e).__name__})") from None

        if resp.status_code != 200:
            raise ZabbixError(f"{method}: HTTP {resp.status_code}")
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise ZabbixError(f"{method}: response too large ({len(resp.content)} bytes)")
        try:
            data = resp.json()
        except ValueError:
            raise ZabbixError(f"{method}: invalid JSON response") from None
        if "error" in data:
            err = data["error"]
            raise ZabbixError(
                f"{method}: API error {err.get('code')}: {err.get('message')} {err.get('data', '')}".strip()
            )
        if "result" not in data:
            raise ZabbixError(f"{method}: no result in response")
        return data["result"]
