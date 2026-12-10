"""The relay's connection to the Twin: MCP with the relay key, plus the open /health route."""
from contextlib import AsyncExitStack
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class TwinError(Exception):
    """The Twin answered, but with an error (wrong key, tool refused)."""


class TwinReader:
    """One open MCP session. Enter and leave it in the same task (the MCP client requires that).

        async with TwinReader(url, relay_key) as twin:
            batch = await twin.readings()
    """

    def __init__(self, url: str, key: str, timeout: float = 10.0):
        self.url, self._key, self._timeout = url.rstrip("/"), key, timeout
        self._stack: AsyncExitStack | None = None

    async def __aenter__(self) -> "TwinReader":
        self._stack = AsyncExitStack()
        try:
            self._http = await self._stack.enter_async_context(
                httpx2.AsyncClient(headers={"Authorization": f"Bearer {self._key}"}, timeout=self._timeout))
            self._client = await self._stack.enter_async_context(Client(streamable_http_client(self.url + "/mcp", http_client=self._http)))
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc) -> None:
        if self._stack is not None:
            await self._stack.aclose()

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run one MCP tool and return its structured result. A tool error becomes TwinError."""
        result = await self._client.call_tool(tool, args)
        if result.is_error:
            raise TwinError(result.content[0].text if result.content else f"{tool} failed")
        return result.structured_content

    async def readings(self) -> dict[str, Any]:
        """The latest readings of every sensor this caller may see (`get_readings`): run_id, tick, tick_seconds, readings."""
        return await self.call("get_readings", {})

    async def health(self) -> dict[str, Any]:
        response = await self._http.get(self.url + "/health")
        response.raise_for_status()
        return response.json()
