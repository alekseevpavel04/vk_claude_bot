# Состояние
Обновлено: 2026-12-03 09:30
Активная задача: нет

## Сейчас
1) Полный переезд `vk_claude_bot` на универсальную платформу (Claude Code + Antigravity) и перевод сервера на `gemini-4-neon-high` завершены и проверены на живом VPS.
2) Контейнер `vk-claude-bot` работает на свежем образе (`AGENT_BACKEND=antigravity`, `AGY_MODEL=gemini-4-neon-high`, `agy 1.5.22`, `claude 2.1.294`, `dbus` + `gnome-keyring`), Long Poll активен, OAuth-токен пережил пересоздание и `docker compose restart`.
3) Живые замеры на VPS. Ход с `read_file` + MCP `web_fetch` дал пик 457.8 МБ RAM (+ 24.9 МБ swap), ход со снимком Chromium `page_screenshot` + `read_file` дал пик 640.0 МБ RAM (+ 37.8 МБ swap), `oom_kill: 0`. Прямая проба `agy_guard.py` в контейнере 7 из 7.
4) Деплой и проверки идут каскадом через `SSH_JUMP` в `deploy/deploy.env` (записано в `docs/RULES.md` и `AGENTS.md`).

## Дальше
1) При желании владельца запушить коммиты в `origin/main` (по отдельному «да»).
2) При желании владельца удалить старую папку автопамяти Claude (`C:/Users/PC/.claude/projects/D--MyCraft-projects-vk-claude-bot/memory`), ее содержимое уже перенесено в `docs/DECISIONS.md` и `docs/RULES.md`.

## Ждем
1) Подтверждение владельца на `git push origin main` и удаление старой папки автопамяти Claude, если нужно.

## Задачи
| Задача | Статус | Вход |
|---|---|---|
| Переезд на универсальную платформу и Antigravity `gemini-4-neon-high` | завершена | docs/DECISIONS.md |

## Не записано
пусто
