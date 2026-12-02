"""Локальный Streamable HTTP MCP-сервер поверх aiohttp для бэкенда Antigravity.

Работает в том же asyncio-цикле, что и бот, строго на 127.0.0.1 на свободном
порту ОС и требует одноразовый Bearer-токен на каждый запрос. Благодаря этому
процесс `agy` получает доступ к тем же 7+ инструментам бота (с тем же peer_id,
VK-клиентом и общей HTTP-сессией), но сам VK_TOKEN в подпроцесс не попадает и
лишний Python-процесс на 955 МБ VPS не поднимается.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
from typing import Any

from aiohttp import web

from .agent_tools import ToolSpec

log = logging.getLogger(__name__)

_DEFAULT_PROTOCOL_VERSION = "2025-03-26"


class LocalMcpServer:
    """Асинхронный контекст-менеджер для временного MCP-сервера на один ход."""

    def __init__(self, specs: list[ToolSpec], *, server_name: str = "bot") -> None:
        self._specs = {spec.name: spec for spec in specs}
        self._server_name = server_name
        self._token = secrets.token_urlsafe(24)
        self._session_id = secrets.token_hex(16)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def __aenter__(self) -> "LocalMcpServer":
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.router.add_post("/mcp", self._handle_post)
        app.router.add_get("/mcp", self._handle_get)
        app.router.add_delete("/mcp", self._handle_delete)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host="127.0.0.1", port=0)
        await self._site.start()
        sockets = self._site._server.sockets if self._site._server else ()
        if not sockets:
            await self.__aexit__(None, None, None)
            raise RuntimeError("Не удалось открыть локальный порт для MCP-сервера.")
        self.port = int(sockets[0].getsockname()[1])
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    def _authorized(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        expected = f"Bearer {self._token}"
        return hmac.compare_digest(header, expected)

    async def _handle_get(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401, text="Unauthorized")
        # Серверные SSE-уведомления нам не нужны, клиент использует POST JSON-RPC.
        return web.Response(status=405, text="Method Not Allowed")

    async def _handle_delete(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401, text="Unauthorized")
        return web.Response(status=204)

    async def _handle_post(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401, text="Unauthorized")
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return self._json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )

        if isinstance(body, list):
            responses = []
            for item in body:
                reply = await self._dispatch_one(item)
                if reply is not None:
                    responses.append(reply)
            if not responses:
                return web.Response(status=202, headers={"Mcp-Session-Id": self._session_id})
            return self._json_response(responses)

        reply = await self._dispatch_one(body)
        if reply is None:
            return web.Response(status=202, headers={"Mcp-Session-Id": self._session_id})
        return self._json_response(reply)

    def _json_response(self, payload: Any, *, status: int = 200) -> web.Response:
        return web.Response(
            status=status,
            text=json.dumps(payload, ensure_ascii=False),
            content_type="application/json",
            headers={"Mcp-Session-Id": self._session_id},
        )

    async def _dispatch_one(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # Уведомления JSON-RPC без id ответа не требуют.
        if req_id is None:
            return None

        if method == "initialize":
            version = str(params.get("protocolVersion") or _DEFAULT_PROTOCOL_VERSION)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self._server_name, "version": "1.0.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            tools = [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "inputSchema": spec.input_schema,
                }
                for spec in self._specs.values()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            spec = self._specs.get(name)
            if spec is None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {name}"},
                }
            try:
                raw = await spec.handler(args if isinstance(args, dict) else {})
            except Exception as exc:  # noqa: BLE001
                log.exception("Ошибка MCP-инструмента %s", name)
                raw = {
                    "content": [{"type": "text", "text": f"Ошибка инструмента {name}: {exc}"}],
                    "is_error": True,
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": raw.get("content") or [],
                    "isError": bool(raw.get("is_error", False)),
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
