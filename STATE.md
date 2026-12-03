# Состояние
Обновлено: 2026-12-03 09:33
Активная задача: нет

## Сейчас
1) Полный переезд `vk_claude_bot` на универсальную платформу (Claude Code + Antigravity) и перевод сервера на `gemini-4-neon-high` завершены, проверены на живом VPS и отправлены в `origin/main`.
2) Контейнер `vk-claude-bot` работает на свежем образе (`AGENT_BACKEND=antigravity`, `AGY_MODEL=gemini-4-neon-high`, `agy 1.5.22`, `claude 2.1.294`, `dbus` + `gnome-keyring`), Long Poll активен, OAuth-токен пережил пересоздание и `docker compose restart`.
3) Живые замеры на VPS. Ход с `read_file` + MCP `web_fetch` дал пик 457.8 МБ RAM (+ 24.9 МБ swap), ход со снимком Chromium `page_screenshot` + `read_file` дал пик 640.0 МБ RAM (+ 37.8 МБ swap), `oom_kill: 0`. Прямая проба `agy_guard.py` в контейнере 7 из 7.
4) Деплой и проверки идут каскадом через `SSH_JUMP` в `deploy/deploy.env` (записано в `docs/RULES.md` и `AGENTS.md`).

## Дальше
1) Штатная работа бота на VPS; переключение на Claude при необходимости одной строкой `AGENT_BACKEND=claude` в `.env` + `./deploy/deploy.sh update`.

## Ждем
1) Новых задач от владельца.

## Задачи
| Задача | Статус | Вход |
|---|---|---|
| Переезд на универсальную платформу и Antigravity `gemini-4-neon-high` | завершена | docs/DECISIONS.md |

## Не записано
пусто
