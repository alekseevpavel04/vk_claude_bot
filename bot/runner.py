"""Единый интерфейс инференса бота поверх бэкендов Antigravity и Claude.

Диспетчер в `bot/main.py` и проверка в `scripts/check_setup.py` работают через
этот модуль и не зависят от конкретного CLI/SDK. Выбор бэкенда задается в `.env`
переменной `AGENT_BACKEND` (`antigravity` или `claude`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import agent_tools

BACKEND_ANTIGRAVITY = "antigravity"
BACKEND_CLAUDE = "claude"
VALID_BACKENDS = frozenset({BACKEND_ANTIGRAVITY, BACKEND_CLAUDE})


@dataclass
class QuotaInfo:
    """Единое представление окна квоты для обоих бэкендов."""

    rate_limit_type: str | None = None
    status: str = "allowed"
    utilization: float | None = None
    resets_at: float | None = None


@dataclass
class TurnResult:
    text: str
    session_id: str | None
    is_error: bool
    cost_usd: float | None
    # Состояние лимитов подписки, если бэкенд его сообщил.
    rate_limits: dict[str, Any] = field(default_factory=dict)
    # Присланные файлы, которые агент так и не открыл.
    unread_files: list[Path] = field(default_factory=list)
    # Для отчета /bug: вызовы инструментов по порядку и их ошибки.
    steps: list[str] = field(default_factory=list)
    tool_errors: list[tuple[str, str]] = field(default_factory=list)


def _backend_module(backend: str):
    if backend == BACKEND_ANTIGRAVITY:
        from . import agy_runner

        return agy_runner
    if backend == BACKEND_CLAUDE:
        from . import claude_runner

        return claude_runner
    raise ValueError(f"Неизвестный бэкенд агента: {backend!r}")


async def run_turn(
    *,
    backend: str,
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
    return await _backend_module(backend).run_turn(
        prompt=prompt,
        cwd=cwd,
        resume=resume,
        model=model,
        max_turns=max_turns,
        on_tool=on_tool,
        tools_context=tools_context,
        expect_files=expect_files,
        compact_percent=compact_percent,
    )


async def forget_sessions(
    cwd: Path, session_ids: list[str] | None = None, *, backend: str
) -> int:
    return await _backend_module(backend).forget_sessions(cwd, session_ids)


async def forget_stale_sessions(
    cwd: Path,
    max_age_hours: int,
    keep: set[str] | frozenset[str] | None = None,
    *,
    backend: str,
) -> int:
    return await _backend_module(backend).forget_stale_sessions(cwd, max_age_hours, keep)


async def probe_rate_limits(
    *, cwd: Path, model: str | None, backend: str
) -> dict[str, Any]:
    return await _backend_module(backend).probe_rate_limits(cwd=cwd, model=model)


def threshold_alerts(
    marks: dict[str, int], limits: dict[str, Any], *, backend: str
) -> tuple[list[str], dict[str, int]]:
    return _backend_module(backend).threshold_alerts(marks, limits)


def describe_limits(limits: dict[str, Any], *, backend: str) -> str:
    return _backend_module(backend).describe_limits(limits)
