"""Tiny async client for the Mealmind backend JSON API (backend/src/web/api.py)."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from .const import REQUEST_TIMEOUT


class MealmindError(Exception):
    """Backend unreachable or returned an error."""


class MealmindClient:
    """Talks to the Mealmind web backend on the LAN. No auth: the backend has none."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, user: str | None = None) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._user = user or None

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with self._session.request(
                method, f"{self._base}/api{path}",
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT), **kwargs,
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except ValueError as err:
                    raise MealmindError(f"invalid JSON from backend (HTTP {resp.status})") from err
                if resp.status >= 400:
                    message = data.get("error") if isinstance(data, dict) else None
                    raise MealmindError(message or f"HTTP {resp.status}")
                if not isinstance(data, dict):
                    raise MealmindError("unexpected response from backend")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise MealmindError(f"cannot reach Mealmind at {self._base}: {err}") from err

    def _user_params(self, user: str | None = None) -> dict[str, str]:
        user = user or self._user
        return {"user": user} if user else {}

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health")

    async def tonight(self) -> dict[str, Any]:
        return await self._request("GET", "/suggestion/tonight", params=self._user_params())

    async def reroll(self) -> dict[str, Any]:
        return await self._request("POST", "/suggestion/tonight/reroll", params=self._user_params())

    async def rate(self, recipe_id: int, rating: int, user: str | None = None,
                   comment: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"rating": rating}
        if user or self._user:
            body["user"] = user or self._user
        if comment:
            body["comment"] = comment
        return await self._request("POST", f"/recipes/{recipe_id}/rate", json=body)
