# Состояние
Обновлено: 2026-12-02 21:44
Активная задача: нет

## Сейчас
1) Полный переезд `vk_claude_bot` на универсальную платформу (harness-kit для Claude Code + Antigravity и двойной инференс на сервере с `gemini-4-neon-high` по умолчанию).
2) Шаги 1-2 выполнены (скрипты, единые правила `AGENTS.md`, перенос памяти в `docs/DECISIONS.md`, `docs/RULES.md`, `kb/architecture-and-security.md`).

## Дальше
1) Шаг 3. Навыки, хуки и `pre-commit` (`install.mjs --only skills,hooks,memory --apply`).
2) Шаги 4-5. Общие инструменты, `bot/runner.py`, `bot/agy_runner.py` и `bot/agy_guard.py`.
3) Шаги 6-8. Dockerfile с обоими CLI, `deploy.sh agy-login`, обновление `README.md`, деплой и живая проверка на VPS.

## Ждем
1) После деплоя одноразовый OAuth-вход `agy` на сервере через `./deploy/deploy.sh agy-login` от Павла.

## Задачи
| Задача | Статус | Вход |
|---|---|---|
| Универсальная платформа и инференс Antigravity | в работе | AUDIT.md |

## Не записано
пусто
