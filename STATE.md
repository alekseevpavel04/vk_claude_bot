# Состояние
Обновлено: 2026-12-02 22:30
Активная задача: нет

## Сейчас
1) Завершена кодовая часть полного переезда `vk_claude_bot` на универсальную платформу (шаги 1-7).
2) Репозиторий перестроен по `harness-kit` (`AGENTS.md`, `CLAUDE.md`, `docs/RULES.md`, `docs/DECISIONS.md`, `kb/architecture-and-security.md`, хуки и адаптер в `.agents/hooks.json`).
3) Бот переведен на двойной инференс (`bot/runner.py`, `bot/agy_runner.py`, `bot/agy_guard.py`, `bot/mcp_http.py`, `bot/claude_runner.py`), обновлены `Dockerfile`, `docker-compose.yml`, `deploy/deploy.sh`, `.env.example`, `README.md`.

## Дальше
1) Закрыть Antigravity и применить `node D:/VScode_projects/harness-kit/bin/global.mjs --apply` (выключить песочницу Windows, чтобы работали `git commit`, SSH и локальные async-тесты).
2) Закоммитить шаги 4-7 отдельными коммитами, добавить в `.env` строки `AGENT_BACKEND=antigravity` и `AGY_MODEL=gemini-4-neon-high`.
3) Шаг 8. Задеплоить на VPS (`./deploy/deploy.sh update`), пройти одноразовый вход (`./deploy/deploy.sh agy-login`), прогнать `./deploy/deploy.sh check` и живые проверки в контейнере (модель `gemini-4-neon-high`, фото, MCP, хук-охранник, `/limits`, замер RAM).

## Ждем
1) Перезапуска Antigravity без песочницы Windows (или выполнения коммитов и деплоя из Git Bash) и одноразового OAuth-входа `agy` на сервере от Павла.

## Задачи
| Задача | Статус | Вход |
|---|---|---|
| Универсальная платформа и инференс Antigravity | шаги 1-7 готовы, ждет шаг 8 (деплой и проверка на VPS) | AUDIT.md |

## Не записано
пусто
