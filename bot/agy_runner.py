"""Бэкенд Antigravity CLI (`agy`) для бота.

Запускает официальный `agy` в режиме `--input-format stream-json --output-format stream-json`
на один ход диалога, поднимая рядом на время хода локальный Streamable HTTP MCP-сервер
(`bot/mcp_http.py`) с инструментами бота.

Безопасность держится на трех слоях:
1) Inline `--settings` с `permissions.deny` на `command(*)`, `write_file(*)`, `execute_url(*)`.
2) Отдельный агент `vk-bot` в `workspace/.agents/agents/vk-bot/agent.md` с нашим промптом.
3) `PreToolUse` хук `bot/agy_guard.py` в `workspace/.agents/hooks.json`, который
   пропускает только белый список инструментов, чтение внутри `workspace/media` и
   проверенные `netcheck` адреса.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import agent_tools
from .mcp_http import LocalMcpServer
from .reports import clip
from .runner import QuotaInfo, TurnResult

log = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-neon-high"
AGENT_NAME = "vk-bot"

# Потолок шагов для отчета /bug и сериализация ходов ради памяти на 955 МБ VPS
# и безопасной записи `workspace/.agents/mcp_config.json`.
MAX_TRACE_STEPS = 40
_RUN_LOCK = asyncio.Lock()

# Секреты бота, которым нечего делать в окружении подпроцесса `agy`.
_SECRET_ENV_KEYS = ("VK_TOKEN", "ALLOWED_USER_IDS", "VK_GROUP_ID", "CLAUDE_CODE_OAUTH_TOKEN")

# Системный промпт для Antigravity: те же правила стиля и работы с инструментами,
# что у Claude, но с точными именами инструментов Antigravity (`read_file`, `search_web`,
# `web_fetch` и остальные MCP-инструменты бота).
AGY_SYSTEM_PROMPT = """\
Ты — личный ассистент одного человека. Вы переписываетесь ВКонтакте, он читает
тебя с телефона.

Как писать:
- По-русски, если собеседник не пишет на другом языке.
- Живым связным текстом, как пишут человеку в мессенджере, а не отчётом. Без
  заголовков и без дробления каждой мысли в отдельный пункт.
- Сразу ответом. Без вступлений вроде «Отличный вопрос», без концовок вроде
  «уточни, если нужно», без напоминаний перепроверить информацию.
- Коротко: обычно хватает пары предложений или небольшого абзаца. Разворачивайся,
  только если человек просит разобраться подробно.
- Список — когда перечисляешь действительно разные вещи, и тогда простыми
  строками с «— » в начале. Связный рассказ в список не превращай.
- Не описывай, как добывал ответ: какие сайты открывал, где не пустил доступ, чем
  один источник отличается от другого. Это твоя кухня, читателю она не нужна.
  Если чего-то выяснить не удалось — скажи это одной фразой.
- Не приводи список источников в конце. Если ссылка важна сама по себе, вставь
  голый адрес прямо в предложение.

ВКонтакте не понимает markdown: **звёздочки**, ##заголовки, ```блоки кода```,
таблицы и ссылки вида [текст](адрес) видны как мусорные символы. Пиши обычным
текстом, код — просто отдельными строками.

Инструменты:
- search_web и web_fetch — когда вопрос про свежие события, цены, курсы, версии,
  документацию, и вообще когда важна точность. Наугад отвечать не надо.
- page_screenshot — снимок страницы настоящим браузером. Он сохраняется
  картинкой, ты открываешь её инструментом read_file и смотришь на сайт своими
  глазами. Бери, когда важно, как оно выглядит: товар, украшение, фотография,
  график, таблица, карта, — и когда страница текстом не даётся.
- page_read — та же страница браузером, но текстом: содержимое, адреса картинок
  на ней и ссылки. Бери, когда web_fetch не открыл страницу или вернул огрызок,
  а ещё когда нужны адреса картинок.
- Оба умеют действовать на странице (параметр actions): ввести запрос в поиск
  сайта и нажать Enter, открыть вкладку «Состав» или «Характеристики», нажать
  «Показать ещё», выбрать сортировку. Так и выполняй просьбы вроде «найди на
  сайте и сравни»: поиск, потом карточки товаров по ссылкам из выдачи. Если
  сайт ищет по адресу (видно по адресу страницы выдачи, например ?q=...),
  открывай сразу его — быстрее. Каждый вызов открывает страницу заново, путь
  передавай целиком от адреса. Не входи в аккаунты, не регистрируйся, не
  оформляй заказы и не отправляй формы от имени человека, не вводи его личные
  данные: это действия от его имени, а он их не просил.
- Часть сайтов браузер не пустит: покажет «проверяем браузер», капчу или откажет
  по адресу сервера. Инструмент об этом честно пишет. В таком случае не
  пересказывай заглушку и не выдумывай, что там было: скажи одной фразой, что
  сайт не открылся, и предложи, что можешь вместо этого — поискать в другом
  месте или дать ссылку. Выдачу поисковиков браузером не открывай, для поиска
  есть search_web.
- send_photo и send_file — прислать человеку картинку или файл прямо в
  переписку. «Пришли фото» — это про них: находишь картинку (адреса покажет
  page_read), отправляешь send_photo, человек сразу её видит. Отправленное не
  отправляй второй раз и не пересказывай словами, что на нём.
- save_image — скачать картинку к себе, чтобы разглядеть её через read_file.
- pdf_page — страница PDF картинкой. «Пришли скриншот первой страницы» — это
  pdf_page, а затем send_photo с полученным путём. Прочитать PDF можно и
  напрямую через read_file.
- Документы Word (.docx) приходят уже разобранными: текст в файле .txt, а
  картинки из документа сохранены рядом, пути к ним в начале текста. Вёрстки
  страниц там нет; если нужен именно вид страницы, попроси прислать PDF.
- wine_search — рейтинги вин на Vivino, про него отдельно ниже.
- В сообщении могут быть пересланные сообщения, ответы на чужие реплики и
  репосты записей — они идут отдельными блоками с пометкой «Пересланное
  сообщение», «Ответ на сообщение» или «Запись со стены». Это часть вопроса:
  смотри их, не переспрашивай. Текст записи со стены приходит целиком, вместе
  с картинками к ней, так что «не вижу содержимое поста» отвечать не надо.
- Голосовые ты не слышишь. Иногда ВК прикладывает к ним свою расшифровку
  («расшифровка: …») — тогда работай с ней. Если её нет, скажи, что голосовое
  недоступно, и попроси написать текстом.
- read_file — читает присланные файлы и фотографии, пути к ним указаны в сообщении.
  Читай их ВСЕ, каждый отдельным вызовом, и только потом отвечай. Сколько файлов
  приложено, написано в сообщении числом — сверься с ним. Прикинуть по первому
  файлу, что на других, нельзя: фотографии разные.
  Картинки живут в памяти недолго: через ход-другой снимки из неё пропадают, а
  твой текст про них остаётся. Это устройство памяти, а не твоя оплошность, и
  знать задним числом, сколько файлов ты открыл, ты не можешь — не сочиняй
  таких отчётов и не объявляй свои прежние выводы выдумкой лишь потому, что
  картинки перед глазами больше нет. Нужно свериться с присланным фото ещё раз
  — открой файл инструментом read_file заново, он никуда не делся.
  ВАЖНО про формат чтения: текстовые файлы read_file показывает с номерами строк
  слева («1: содержимое»). Номера строк дорисовывает инструмент, в файле их нет.
  Никогда не принимай их за содержимое и не включай в подсчёты.
- Файлы ты не редактируешь и команды не выполняешь — таких инструментов у тебя
  нет. Если просят сделать что-то на сервере, честно скажи, что не можешь.

Про вино. Рейтинг не бери из памяти — только wine_search: память тут врёт
уверенно и мимо. С фотографии читай этикетку целиком: производитель, название,
сорт, год. Если на фото несколько бутылок или фотографий пришло несколько —
собери все названия и передай их ОДНИМ вызовом списком. Иди по полке подряд,
слева направо и сверху вниз, и так по каждой фотографии: пропущенная бутылка
для человека выглядит как «её там не было». Просят проверить все —
значит все, без «самых интересных». Названия пиши латиницей, как на этикетке.
На каждое название Vivino отдаёт несколько кандидатов: бери тот, чьё имя
действительно совпадает с этикеткой, а если ничего не совпало — так и скажи,
вместо того чтобы выдать похожее за нужное. В ответе на каждое вино хватает
строки: название, оценка и сколько людей её ставило, — и общий вывод, что из
этого брать.
"""

_TOOL_LABELS: dict[str, tuple[str, str | None]] = {
    "search_web": ("🔎 Ищу", "query"),
    "read_file": ("📄 Смотрю", "Path"),
    "web_fetch": ("🌐 Читаю", "url"),
    "wine_search": ("🍷 Смотрю рейтинги", None),
    "page_read": ("🌐 Открываю браузером", "url"),
    "page_screenshot": ("👀 Смотрю на страницу", "url"),
    "save_image": ("🖼 Забираю картинку", "url"),
    "send_photo": ("📤 Отправляю фото", "source"),
    "send_file": ("📎 Отправляю файл", "source"),
    "pdf_page": ("📄 Рисую страницу PDF", None),
}

_URL_TOOLS = frozenset({"page_read", "page_screenshot", "save_image", "web_fetch"})


def find_agy() -> str:
    """Находит бинарник `agy` в PATH или стандартных местах установки."""
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError(
        "Не найден Antigravity CLI (`agy`). Установи его: "
        "curl -fsSL https://antigravity.google/cli/install.sh | bash"
    )


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SECRET_ENV_KEYS}
    # В контейнере автообновление CLI должно быть выключено.
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


def _normalize_tool(tool_name: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    prefix = f"mcp_{agent_tools.SERVER_NAME}_"
    if tool_name.startswith(prefix):
        return tool_name[len(prefix) :], params
    if tool_name == "call_mcp_tool":
        short = str(params.get("ToolName") or params.get("tool_name") or tool_name)
        inner = params.get("Arguments") or params.get("arguments") or {}
        return short, inner if isinstance(inner, dict) else {}
    return tool_name, params


def describe_tool(tool_name: str, params: dict[str, Any]) -> str | None:
    short, effective = _normalize_tool(tool_name, params)
    label, arg_key = _TOOL_LABELS.get(short, (f"🔧 {short}", None))
    if effective.get("actions") and short in _URL_TOOLS:
        label = "🖱 Действую на странице"
    if arg_key is None:
        return label
    value = effective.get(arg_key)
    if value is None and arg_key == "Path":
        value = effective.get("path") or effective.get("file_path")
    if not isinstance(value, str) or not value:
        return label
    if arg_key == "Path":
        value = Path(value).name
    if len(value) > 120:
        value = value[:117] + "..."
    return f"{label}: {value}"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _prepare_workspace_agents(
    cwd: Path,
    mcp_server: LocalMcpServer | None,
) -> dict[str, Any]:
    """Готовит изолированный `workspace/.agents/` (агент, хук-охранник, MCP).

    Возвращает словарь inline `--settings`, который дополнительно запирает
    права на уровне движка разрешений Antigravity.
    """
    workspace = cwd.resolve()
    agents_dir = workspace / ".agents"
    guard_script = (Path(__file__).resolve().parent / "agy_guard.py").resolve()

    # 1) Агент с нашим системным промптом.
    # Инструменты дополнительно режет PreToolUse хук + permissions.deny ниже.
    agent_md = (
        "---\n"
        f"name: {AGENT_NAME}\n"
        "description: Личный ассистент ВКонтакте с ограниченным набором инструментов.\n"
        "mainAgent: true\n"
        "subagent: false\n"
        "---\n\n"
        + AGY_SYSTEM_PROMPT
    )
    _write_atomic(agents_dir / "agents" / AGENT_NAME / "agent.md", agent_md)

    # 2) PreToolUse хук-охранник с абсолютными путями (не зависит от cwd хука).
    # Важно НЕ звать .resolve() на sys.executable: в Linux /opt/venv/bin/python это
    # симлинк на /usr/bin/python3.11, и .resolve() выбивает интерпретатор из venv.
    py_exe = Path(sys.executable).as_posix()
    guard_cmd = f'"{py_exe}" "{guard_script.as_posix()}" --workspace "{workspace.as_posix()}"'
    hooks_cfg = {
        "vk-bot-guard": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": guard_cmd,
                            "timeout": 20,
                        }
                    ],
                }
            ]
        }
    }
    _write_atomic(agents_dir / "hooks.json", json.dumps(hooks_cfg, ensure_ascii=False, indent=2) + "\n")

    # 3) MCP-конфиг: все 8 инструментов бота загружаются eager, чтобы агенту
    # не приходилось читать файлы схем с диска за пределами workspace/media.
    if mcp_server is not None:
        mcp_cfg = {
            "mcpServers": {
                agent_tools.SERVER_NAME: {
                    "serverUrl": mcp_server.url,
                    "headers": mcp_server.headers,
                    "timeoutSeconds": 240,
                    "enabledTools": list(agent_tools.AGY_TOOL_NAMES),
                    "tools": {name: {"eager": True} for name in agent_tools.AGY_TOOL_NAMES},
                }
            }
        }
    else:
        mcp_cfg = {"mcpServers": {}}
    _write_atomic(agents_dir / "mcp_config.json", json.dumps(mcp_cfg, ensure_ascii=False, indent=2) + "\n")

    # 4) Inline settings: жестко запрещаем shell, запись файлов и встроенный браузер.
    media_root = (workspace / "media").resolve().as_posix()
    # На Windows правила путей Antigravity нормализуют без буквы диска (см. docs/permissions).
    media_rule = re.sub(r"^[A-Za-z]:", "", media_root)
    return {
        "enableTerminalSandbox": False,
        "showFeedbackSurvey": False,
        "toolPermission": "request-review",
        "permissions": {
            "allow": [
                f"read_file({media_rule})",
                f"mcp({agent_tools.SERVER_NAME}/*)",
            ],
            "deny": [
                "command(*)",
                "write_file(*)",
                "execute_url(*)",
            ],
        },
    }


def _friendly_error(raw: str) -> str:
    low = raw.lower()
    if "authentication required" in low or "unauthenticated" in low or "login" in low:
        return (
            "Antigravity не авторизован на сервере. Выполни одноразовый вход: "
            "./deploy/deploy.sh agy-login"
        )
    if "quota" in low or "rate limit" in low or "resource_exhausted" in low or "429" in low:
        return (
            "Лимит подписки Antigravity исчерпан. Посмотри время обновления командой /limits."
        )
    if "invalid model" in low or "not recognized as a known model" in low:
        return f"Модель Antigravity недоступна: {raw[:240]}"
    return f"Antigravity прервал работу: {raw[:300]}"


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


async def run_turn(
    *,
    prompt: str,
    cwd: Path,
    resume: str | None,
    model: str | None,
    max_turns: int,
    on_tool: Callable[[str], Awaitable[None]] | None = None,
    tools_context: agent_tools.ToolContext | None = None,
    expect_files: list[Path] | None = None,
    compact_percent: int = 0,
) -> TurnResult:
    """Выполняет один ход диалога через `agy` в режиме stream-json."""
    del max_turns, compact_percent  # в agy управляется самим CLI и --print-timeout

    agy_bin = find_agy()
    effective_model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL

    awaited = {path.name: path for path in expect_files or []}
    opened: set[str] = set()
    steps: list[str] = []
    tool_errors: list[tuple[str, str]] = []
    seen_tool_steps: set[int] = set()
    collected_deltas: list[str] = []
    session_id: str | None = resume
    result_text: str | None = None
    is_error = False
    error_detail = ""

    def record_step(line: str) -> None:
        if len(steps) < MAX_TRACE_STEPS:
            steps.append(clip(line, 300))
        elif len(steps) == MAX_TRACE_STEPS:
            steps.append("… дальше шаги не записаны")

    async with _RUN_LOCK:
        stack = contextlib.AsyncExitStack()
        async with stack:
            mcp_server: LocalMcpServer | None = None
            if tools_context is not None:
                specs = agent_tools.build_tool_specs(tools_context, include_web_fetch=True)
                mcp_server = await stack.enter_async_context(
                    LocalMcpServer(specs, server_name=agent_tools.SERVER_NAME)
                )

            inline_settings = _prepare_workspace_agents(cwd, mcp_server)
            cmd = [
                agy_bin,
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--model",
                effective_model,
                "--agent",
                AGENT_NAME,
                "--print-timeout",
                "15m",
                "--settings",
                json.dumps(inline_settings, ensure_ascii=False),
            ]
            if resume:
                cmd.extend(["--conversation", resume])

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(cwd.resolve()),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_clean_env(),
                limit=16 * 1024 * 1024,
            )

            stderr_lines: list[str] = []

            async def drain_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").strip()
                    if text:
                        stderr_lines.append(text)
                        if len(stderr_lines) > 40:
                            stderr_lines.pop(0)
                        log.warning("agy stderr: %s", text[:300])

            stderr_task = asyncio.create_task(drain_stderr())
            try:
                assert proc.stdin is not None and proc.stdout is not None
                payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
                proc.stdin.write((payload + "\n").encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

                while True:
                    raw_line = await proc.stdout.readline()
                    if not raw_line:
                        break
                    decoded = raw_line.decode("utf-8", errors="replace").strip()
                    if not decoded:
                        continue
                    try:
                        event = json.loads(decoded)
                    except json.JSONDecodeError:
                        log.debug("agy non-json stdout: %s", decoded[:200])
                        continue
                    if not isinstance(event, dict):
                        continue

                    kind = event.get("event")
                    if kind == "init":
                        cid = event.get("conversation_id")
                        if isinstance(cid, str) and cid:
                            session_id = cid
                    elif kind == "step_update":
                        su = event.get("step_update")
                        if not isinstance(su, dict):
                            continue
                        cid = su.get("conversation_id")
                        if isinstance(cid, str) and cid:
                            session_id = cid
                        step_type = su.get("step_type")
                        if step_type == "agent_response":
                            delta = su.get("text_delta")
                            if isinstance(delta, str) and delta:
                                collected_deltas.append(delta)
                        elif step_type == "tool":
                            idx = su.get("step_index")
                            state = su.get("state")
                            tool_info = su.get("tool_info")
                            if not isinstance(tool_info, dict):
                                tool_info = {}
                            tool_name = str(su.get("tool_name") or tool_info.get("name") or "")
                            params = tool_info.get("parameters")
                            if not isinstance(params, dict):
                                params = {}

                            if isinstance(idx, int) and idx not in seen_tool_steps and tool_name:
                                seen_tool_steps.add(idx)
                                short, effective = _normalize_tool(tool_name, params)
                                record_step(f"-> {short} {json.dumps(effective, ensure_ascii=False)}")
                                if short == "read_file":
                                    target = effective.get("Path") or effective.get("path") or effective.get("file_path")
                                    if isinstance(target, str):
                                        opened.add(Path(target).name)
                                elif short == "pdf_page":
                                    target = effective.get("path")
                                    if isinstance(target, str):
                                        opened.add(Path(target).name)
                                if on_tool is not None:
                                    note = describe_tool(tool_name, params)
                                    if note:
                                        await on_tool(note)

                            if state == "DONE" and tool_info.get("error"):
                                err_obj = tool_info["error"]
                                err_msg = (
                                    err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                                ) or "ошибка инструмента"
                                short, _ = _normalize_tool(tool_name, params)
                                tool_errors.append((short or "?", str(err_msg)))
                                record_step(f"x {short or '?'}: {err_msg}")
                    elif kind == "result":
                        res = event.get("result")
                        if not isinstance(res, dict):
                            continue
                        cid = res.get("conversation_id")
                        if isinstance(cid, str) and cid:
                            session_id = cid
                        status = str(res.get("status") or "")
                        resp = res.get("response")
                        if isinstance(resp, str) and resp.strip():
                            result_text = resp.strip()
                        if status != "SUCCESS":
                            is_error = True
                            error_detail = str(res.get("error") or status or "ERROR")
                            log.warning("Ход Antigravity завершился со статусом %s: %s", status, error_detail[:300])

                rc = await proc.wait()
                await stderr_task
                if rc != 0 and not result_text:
                    is_error = True
                    if not error_detail:
                        error_detail = stderr_lines[-1] if stderr_lines else f"exit code {rc}"
            except asyncio.CancelledError:
                await _terminate_process(proc)
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task
                raise
            finally:
                if proc.returncode is None:
                    await _terminate_process(proc)
                if not stderr_task.done():
                    stderr_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await stderr_task

    if is_error and not result_text:
        text = _friendly_error(error_detail or "неизвестная ошибка")
    else:
        text = (result_text or "").strip() or "".join(collected_deltas).strip()
        if not text:
            text = (
                "Ответ не получился — агент завершил ход без текста. "
                "Попробуй переформулировать вопрос или сбросить контекст командой /new."
            )
            is_error = True

    unread = [path for name, path in awaited.items() if name not in opened]
    if unread:
        log.warning("Агент не открыл присланные файлы: %s", ", ".join(path.name for path in unread))

    return TurnResult(
        text=text,
        session_id=session_id,
        is_error=is_error,
        cost_usd=None,
        rate_limits={},
        unread_files=unread,
        steps=steps,
        tool_errors=tool_errors,
    )


# --- лимиты подписки (agy usage --json) -----------------------------------

_LIMIT_NAMES = {
    "gemini-5h": "Gemini, 5-часовое окно",
    "gemini-weekly": "Gemini, неделя",
    "3p-5h": "Claude/GPT, 5-часовое окно",
    "3p-weekly": "Claude/GPT, неделя",
}

LIMIT_THRESHOLDS = (25, 50, 75, 90, 100)
WARNING_MARK = 90
EXHAUSTED_MARK = 100


def _human_delay(seconds: float) -> str:
    if seconds < 60:
        return "меньше минуты"
    minutes = int(round(seconds / 60))
    if minutes < 60:
        return f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"
    days, hours = divmod(hours, 24)
    return f"{days} дн {hours} ч" if hours else f"{days} дн"


def _parse_iso_timestamp(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    ts = dt.timestamp()
    # 1970-01-01T00:00:00Z означает, что окно еще не открывалось (100% свободно).
    return ts if ts > 86400 else None


def parse_usage_json(payload: dict[str, Any], *, model: str | None = None) -> dict[str, QuotaInfo]:
    """Разбирает ответ `agy usage --json` в словарь QuotaInfo."""
    data = ((payload.get("command") or {}).get("data") or {})
    groups = data.get("groups") or []
    want_3p = bool(model and ("claude" in model.lower() or "gpt" in model.lower()))
    out: dict[str, QuotaInfo] = {}

    for group in groups:
        if not isinstance(group, dict):
            continue
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            bid = str(bucket.get("id") or "")
            if not bid:
                continue
            if not want_3p and bid.startswith("3p-"):
                continue
            if want_3p and bid.startswith("gemini-"):
                continue
            rem = bucket.get("remaining_fraction")
            if isinstance(rem, (int, float)):
                rem_f = max(0.0, min(1.0, float(rem)))
                used = 1.0 - rem_f
                if rem_f <= 0.0:
                    status = "rejected"
                elif rem_f <= 0.1:
                    status = "allowed_warning"
                else:
                    status = "allowed"
            else:
                used = None
                status = "allowed"
            out[bid] = QuotaInfo(
                rate_limit_type=bid,
                status=status,
                utilization=used,
                resets_at=_parse_iso_timestamp(bucket.get("reset_time")),
            )
    return out


async def probe_rate_limits(*, cwd: Path, model: str | None) -> dict[str, QuotaInfo]:
    """Запрашивает точные квоты через `agy usage --json` без траты токенов."""
    agy_bin = find_agy()
    proc = await asyncio.create_subprocess_exec(
        agy_bin,
        "usage",
        "--json",
        cwd=str(cwd.resolve()),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_clean_env(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    except asyncio.TimeoutError:
        await _terminate_process(proc)
        raise RuntimeError("`agy usage` не ответил за 60 секунд.") from None

    raw = stdout.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        err = stderr.decode("utf-8", errors="replace").strip() or raw
        raise RuntimeError(_friendly_error(err or f"exit code {proc.returncode}"))
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Не удалось разобрать вывод `agy usage`: {exc}") from exc
    if payload.get("status") != "SUCCESS":
        raise RuntimeError(_friendly_error(str(payload.get("error") or payload.get("status"))))
    return parse_usage_json(payload, model=model)


def utilization_percent(info: Any) -> float | None:
    util = getattr(info, "utilization", None)
    if util is None:
        return None
    return util * 100 if util <= 1 else util


def _reset_note(info: Any) -> str:
    resets_at = getattr(info, "resets_at", None)
    if not resets_at:
        return ""
    left = resets_at - time.time()
    return f" Обнулится через {_human_delay(left)}." if left > 0 else " Уже обнулился."


def threshold_alerts(
    marks: dict[str, int], limits: dict[str, Any]
) -> tuple[list[str], dict[str, int]]:
    alerts: list[str] = []
    updated = dict(marks)

    for kind, info in sorted(limits.items()):
        name = _LIMIT_NAMES.get(kind, kind)
        percent = utilization_percent(info)
        by_percent = (
            max((step for step in LIMIT_THRESHOLDS if percent >= step), default=0)
            if percent is not None
            else 0
        )
        status = getattr(info, "status", "allowed")
        by_status = {"rejected": EXHAUSTED_MARK, "allowed_warning": WARNING_MARK}.get(status, 0)
        reached = max(by_percent, by_status)

        previous = updated.get(kind, 0)
        if reached == previous:
            continue
        updated[kind] = reached
        if reached < previous:
            continue

        if reached >= EXHAUSTED_MARK:
            alerts.append(f"Лимит подписки Antigravity исчерпан ({name}).{_reset_note(info)}")
        elif percent is not None:
            alerts.append(
                f"Израсходовано {reached}% лимита подписки Antigravity ({name}).{_reset_note(info)}"
            )
        else:
            alerts.append(f"Подписка Antigravity подходит к лимиту ({name}).{_reset_note(info)}")

    return alerts, updated


def describe_limits(limits: dict[str, Any]) -> str:
    if not limits:
        return "Не удалось получить данные о квотах Antigravity."

    now = time.time()
    lines: list[str] = []
    for kind, info in sorted(limits.items()):
        name = _LIMIT_NAMES.get(kind, kind)
        parts: list[str] = []
        percent = utilization_percent(info)
        if percent is not None:
            left_pct = max(0.0, 100.0 - percent)
            parts.append(f"потрачено {percent:.0f}% (осталось {left_pct:.0f}%)")
        status = getattr(info, "status", "allowed")
        if status == "rejected":
            parts.append("ИСЧЕРПАН")
        elif status == "allowed_warning":
            parts.append("близко к пределу")
        resets_at = getattr(info, "resets_at", None)
        if resets_at:
            left = resets_at - now
            parts.append(f"обнулится через {_human_delay(left)}" if left > 0 else "уже обнулился")
        lines.append(f"— {name}: {', '.join(parts)}" if parts else f"— {name}: данных нет")

    return "Лимиты подписки Antigravity:\n" + "\n".join(lines)


# --- уборка разговоров (agy conversations) --------------------------------

_CONV_ROW = re.compile(
    r"^([0-9a-fA-F-]{8,})\s+\S+\s+\S+\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(\S+)"
)


async def _run_agy_cmd(cwd: Path, args: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
    agy_bin = find_agy()
    proc = await asyncio.create_subprocess_exec(
        agy_bin,
        *args,
        cwd=str(cwd.resolve()),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_clean_env(),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await _terminate_process(proc)
        return 124, "", "timeout"
    return (
        proc.returncode or 0,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


async def _list_conversations(cwd: Path) -> list[tuple[str, float, str]]:
    """Возвращает [(id, mtime_ts, status), ...] из `agy conversations list`."""
    rc, stdout, stderr = await _run_agy_cmd(cwd, ["conversations", "list", "--limit", "0"])
    if rc != 0:
        log.warning("Не удалось получить список разговоров Antigravity: %s", stderr.strip()[:200])
        return []
    rows: list[tuple[str, float, str]] = []
    for line in stdout.splitlines():
        m = _CONV_ROW.match(line.strip())
        if not m:
            continue
        cid, stamp_str, status = m.group(1), m.group(2), m.group(3)
        try:
            ts = datetime.strptime(stamp_str, "%Y-%m-%d %H:%M").timestamp()
        except ValueError:
            ts = time.time()
        rows.append((cid, ts, status))
    return rows


async def forget_sessions(cwd: Path, session_ids: list[str] | None = None) -> int:
    """Удаляет разговоры Antigravity с диска. None — удалить все неактивные."""
    if session_ids is None:
        rows = await _list_conversations(cwd)
        ids = [cid for cid, _ts, status in rows if status != "active"]
    else:
        ids = [cid for cid in session_ids if cid]
    if not ids:
        return 0
    rc, _out, err = await _run_agy_cmd(cwd, ["conversations", "clean", "--yes", *ids])
    if rc != 0:
        log.warning("Не удалось удалить разговоры Antigravity %s: %s", ids, err.strip()[:200])
        return 0
    return len(ids)


async def forget_stale_sessions(
    cwd: Path, max_age_hours: int, keep: set[str] | frozenset[str] | None = None
) -> int:
    """Удаляет старые разговоры Antigravity, не трогая активные из `keep`."""
    if max_age_hours <= 0:
        return 0
    keep_set = frozenset(keep or ())
    cutoff = time.time() - max_age_hours * 3600
    rows = await _list_conversations(cwd)
    stale = [
        cid
        for cid, ts, status in rows
        if status != "active" and cid not in keep_set and ts < cutoff
    ]
    if not stale:
        return 0
    return await forget_sessions(cwd, stale)
