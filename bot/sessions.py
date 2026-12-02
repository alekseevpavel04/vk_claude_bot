"""Хранилище id сессий агента — по одной на собеседника.

Сам транскрипт диалога пишет выбранный бэкенд (Claude SDK или Antigravity CLI);
здесь лежит привязка «peer_id ВК -> (session_id, backend)», чтобы контекст
переживал рестарт сервиса и сессии разных бэкендов не смешивались.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class SessionInfo:
    session_id: str
    updated_at: str
    turns: int = 0
    backend: str = "claude"

    def age_hours(self) -> float:
        """Сколько часов прошло с последнего хода. inf, если время не разобрать."""
        try:
            stamp = datetime.fromisoformat(self.updated_at)
        except ValueError:
            return float("inf")
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp).total_seconds() / 3600


class SessionStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict[str, SessionInfo] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Не удалось прочитать %s (%s), начинаю с чистого состояния", self._path, exc)
            return
        for peer, item in raw.items():
            if isinstance(item, dict) and item.get("session_id"):
                self._data[peer] = SessionInfo(
                    session_id=item["session_id"],
                    updated_at=item.get("updated_at", ""),
                    turns=int(item.get("turns", 0)),
                    backend=str(item.get("backend") or "claude"),
                )

    def _save(self) -> None:
        payload = {
            peer: {
                "session_id": info.session_id,
                "updated_at": info.updated_at,
                "turns": info.turns,
                "backend": info.backend,
            }
            for peer, info in self._data.items()
        }
        # Пишем через временный файл, чтобы падение посреди записи не оставило
        # обрезанный JSON.
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def get(self, peer_id: int) -> SessionInfo | None:
        return self._data.get(str(peer_id))

    def remember(self, peer_id: int, session_id: str, backend: str = "claude") -> None:
        key = str(peer_id)
        previous = self._data.get(key)
        same = previous is not None and previous.session_id == session_id and previous.backend == backend
        turns = previous.turns + 1 if same else 1
        self._data[key] = SessionInfo(
            session_id=session_id,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            turns=turns,
            backend=backend,
        )
        self._save()

    def reset(self, peer_id: int) -> bool:
        removed = self._data.pop(str(peer_id), None) is not None
        if removed:
            self._save()
        return removed

    def session_ids(self, backend: str | None = None) -> list[str]:
        return [
            info.session_id
            for info in self._data.values()
            if backend is None or info.backend == backend
        ]

    def clear_all(self) -> list[str]:
        """Забывает все разговоры. Возвращает id забытых сессий."""
        removed = self.session_ids()
        self._data.clear()
        self._save()
        return removed

    def prune(self, ttl_hours: int) -> list[str]:
        """Выбрасывает разговоры, в которых давно не писали."""
        if ttl_hours <= 0:
            return []
        stale = {
            peer: info for peer, info in self._data.items() if info.age_hours() > ttl_hours
        }
        for peer in stale:
            del self._data[peer]
        if stale:
            self._save()
            log.info("Просрочено разговоров: %s", len(stale))
        return [info.session_id for info in stale.values()]
