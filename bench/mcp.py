"""Minimal Streamable-HTTP MCP client over httpx (no extra mcp package needed)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

import httpx


@dataclass
class McpServerConfig:
    name: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)


def parse_mcp_payload(response: httpx.Response) -> dict[str, Any]:
    """Decode either application/json or text/event-stream (SSE) MCP JSON-RPC responses."""
    ctype = (response.headers.get("content-type") or "").lower()
    text = response.text.strip()
    if "text/event-stream" in ctype or text.startswith("event:") or text.startswith("data:"):
        last_obj: Optional[dict[str, Any]] = None
        for line in response.text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    last_obj = parsed
        if last_obj is not None:
            return last_obj
        raise ValueError(f"Empty SSE response from MCP server: {text[:200]}")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from MCP server, got {type(data).__name__}")
    return data


class McpClient:
    """Streamable-HTTP client for one Harbor MCP server."""

    def __init__(self, spec: McpServerConfig, client: Optional[httpx.AsyncClient] = None):
        self.spec = spec
        self._own_client = client is None
        self._client = client or httpx.AsyncClient(timeout=60.0)
        self._session_id: Optional[str] = None
        self._next_id = 0

    async def close(self) -> None:
        if self._own_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **self.spec.headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _rpc(self, method: str, params: Optional[dict[str, Any]] = None, *, notify: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notify:
            self._next_id += 1
            payload["id"] = self._next_id

        response = await self._client.post(self.spec.url, json=payload, headers=self._headers())
        response.raise_for_status()
        sid = response.headers.get("mcp-session-id") or response.headers.get("Mcp-Session-Id")
        if sid:
            self._session_id = sid
        if notify or response.status_code == 202 or not response.text.strip():
            return {}
        data = parse_mcp_payload(response)
        if "error" in data and data["error"]:
            raise RuntimeError(f"MCP error from {self.spec.name}: {data['error']}")
        return data.get("result") or {}

    async def initialize(self) -> None:
        await self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "lucid-harbor", "version": "0.1.0"},
            },
        )
        await self._rpc("notifications/initialized", {}, notify=True)

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._rpc("tools/list", {})
        return list(result.get("tools") or [])

    async def call_tool(self, name: str, arguments: Mapping[str, Any]) -> Any:
        result = await self._rpc("tools/call", {"name": name, "arguments": dict(arguments)})
        content = result.get("content")
        if isinstance(content, list):
            parts = [str(item.get("text")) for item in content if isinstance(item, Mapping) and "text" in item]
            if parts:
                return "\n".join(parts)
        return result


class McpPool:
    """Connects to all configured MCP servers and exposes OpenAI tool schemas."""

    def __init__(self, specs: list[McpServerConfig], client: Optional[httpx.AsyncClient] = None):
        self._clients = {s.name: McpClient(s, client=client) for s in specs}
        self._tool_map: dict[str, tuple[str, str]] = {}  # openai_name -> (server, tool)
        self._schemas: list[dict[str, Any]] = []

    async def connect_all(self) -> list[dict[str, Any]]:
        self._tool_map.clear()
        self._schemas.clear()
        for server_name, client in self._clients.items():
            await client.initialize()
            for tool in await client.list_tools():
                raw_name = str(tool["name"])
                full_name = f"{server_name}__{raw_name}"
                self._tool_map[full_name] = (server_name, raw_name)
                schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
                self._schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": full_name,
                            "description": f"[{server_name}] {tool.get('description') or raw_name}",
                            "parameters": schema,
                        },
                    }
                )
        return list(self._schemas)

    def has_tool(self, full_name: str) -> bool:
        return full_name in self._tool_map

    async def call_tool(self, full_name: str, arguments: Mapping[str, Any]) -> Any:
        server_name, raw_name = self._tool_map[full_name]
        return await self._clients[server_name].call_tool(raw_name, arguments)

    async def close(self) -> None:
        for client in self._clients.values():
            await client.close()
