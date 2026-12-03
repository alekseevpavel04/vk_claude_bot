"""PreToolUse хук-охранник для рантайма Antigravity (`agy`).

Запускается CLI перед каждым вызовом инструмента через `workspace/.agents/hooks.json`.
Читает JSON события со stdin и печатает решение в stdout (`auto_approve` или `deny`).

Границы те же, что в `bot/claude_runner.py`:
1) Белый список инструментов (только `read_file`, `search_web` и 8 инструментов
   нашего MCP-сервера `bot`). Никаких `run_command`, `write_file`, `edit_file`,
   субагентов и расписаний.
2) `read_file` и `pdf_page` разрешены строго внутри `workspace/media`.
3) Все URL проверяются через `bot/netcheck.py` (защита от SSRF).
4) Любая ошибка разбора или неизвестный инструмент дают отказ (fail-closed).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

# При запуске файла напрямую Python кладет папку `bot/` в sys.path[0], из-за чего
# `bot/http.py` перекрывает стандартный модуль `http`. Убираем папку скрипта и
# оставляем корень проекта.
_SCRIPT_DIR = Path(__file__).resolve().parent
_ROOT = _SCRIPT_DIR.parent
sys.path = [p for p in sys.path if Path(p or ".").resolve() != _SCRIPT_DIR]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bot.netcheck import url_problem  # noqa: E402

# Хук держим на чистом stdlib (без импорта agent_tools/aiohttp), чтобы он
# запускался мгновенно, ел минимум памяти и не зависел от пакетов venv.
SERVER_NAME = "bot"
MEDIA_SUBDIR = "media"
_ALLOWED_BOT_TOOLS = frozenset(
    {
        "wine_search",
        "page_read",
        "page_screenshot",
        "save_image",
        "send_photo",
        "send_file",
        "pdf_page",
        "web_fetch",
    }
)
_URL_BOT_TOOLS = frozenset({"page_read", "page_screenshot", "save_image", "web_fetch"})
_SEND_BOT_TOOLS = frozenset({"send_photo", "send_file"})


def _inside(target: Path, root: Path) -> bool:
    return target == root or root in target.parents


def _resolve(raw: str, cwd: Path) -> Path:
    path = Path(raw)
    return path.resolve() if path.is_absolute() else (cwd / path).resolve()


def _extract_bot_tool(tool_name: str, args: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """Возвращает (короткое имя инструмента бота, его аргументы) или (None, {})."""
    eager_prefix = f"mcp_{SERVER_NAME}_"
    if tool_name.startswith(eager_prefix):
        short = tool_name[len(eager_prefix) :]
        if short in _ALLOWED_BOT_TOOLS:
            return short, args
        return None, {}

    if tool_name == "call_mcp_tool":
        server = str(args.get("ServerName") or args.get("server_name") or "")
        short = str(args.get("ToolName") or args.get("tool_name") or "")
        inner = args.get("Arguments") or args.get("arguments") or {}
        if server == SERVER_NAME and short in _ALLOWED_BOT_TOOLS:
            return short, inner if isinstance(inner, dict) else {}
        return None, {}

    return None, {}


async def evaluate(payload: dict[str, Any], workspace: Path) -> dict[str, Any]:
    cwd = workspace.resolve()
    read_root = (cwd / MEDIA_SUBDIR).resolve()

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "Некорректный формат вызова инструмента."}

    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args")
    if not isinstance(args, dict):
        args = {}

    if tool_name == "read_file":
        raw = args.get("Path") or args.get("path") or args.get("file_path")
        if not isinstance(raw, str) or not raw.strip():
            return {"decision": "deny", "reason": "Не указан путь к файлу."}
        try:
            target = _resolve(raw.strip(), cwd)
        except (OSError, ValueError):
            return {"decision": "deny", "reason": "Некорректный путь."}
        if not _inside(target, read_root):
            return {
                "decision": "deny",
                "reason": "Читать можно только файлы, присланные в этой переписке.",
            }
        return {"decision": "auto_approve"}

    if tool_name == "search_web":
        return {"decision": "auto_approve"}

    bot_tool, bot_args = _extract_bot_tool(tool_name, args)
    if bot_tool is not None:
        if bot_tool in _URL_BOT_TOOLS:
            url = bot_args.get("url")
            problem = await url_problem(url if isinstance(url, str) else "")
            if problem:
                return {"decision": "deny", "reason": problem}
            return {"decision": "auto_approve"}

        if bot_tool == "pdf_page":
            raw = bot_args.get("path")
            try:
                target = _resolve(raw.strip(), cwd) if isinstance(raw, str) and raw.strip() else None
            except (OSError, ValueError):
                target = None
            if target is None or not _inside(target, read_root):
                return {
                    "decision": "deny",
                    "reason": "Рисовать можно только PDF, присланные в этой переписке.",
                }
            return {"decision": "auto_approve"}

        if bot_tool in _SEND_BOT_TOOLS:
            source = bot_args.get("source")
            if not isinstance(source, str) or not source.strip():
                return {"decision": "deny", "reason": "Не указан источник для отправки."}
            src = source.strip()
            if src.lower().startswith(("http://", "https://")):
                problem = await url_problem(src)
                if problem:
                    return {"decision": "deny", "reason": problem}
            else:
                try:
                    target = _resolve(src, cwd)
                except (OSError, ValueError):
                    return {"decision": "deny", "reason": "Некорректный путь к файлу."}
                if not _inside(target, read_root):
                    return {
                        "decision": "deny",
                        "reason": "Отправлять можно только файлы из папки вложений.",
                    }
            return {"decision": "auto_approve"}

        # wine_search и прочие явно разрешенные инструменты без URL и локальных путей.
        return {"decision": "auto_approve"}

    return {"decision": "deny", "reason": "Такого инструмента у тебя нет."}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parsed = parser.parse_args()

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        result = asyncio.run(evaluate(payload, Path(parsed.workspace)))
    except Exception:  # noqa: BLE001 — fail closed при любом сбое
        result = {"decision": "deny", "reason": "Ошибка проверки безопасности инструмента."}

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
