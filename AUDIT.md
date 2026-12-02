# Аудит vk_claude_bot

Проект `D:/MyCraft/projects/vk_claude_bot`, 40 файлов вне служебных папок. Скрипт только читает.

## 1. Файлы правил

| Файл | Байт | Порог | Находка |
|---|---|---|---|
| AGENTS.md | нет | | |
| CLAUDE.md | 50571 | 3072 | больше 24000, Antigravity обрежет молча |
| GEMINI.md | нет | | |
| CLAUDE.local.md | нет | | |
| .cursorrules | нет | | |

Стиль речи в общих правилах: нет. Глобальный файл Claude `~/.claude/CLAUDE.md` есть (7843 байт), Antigravity его не читает.

## 2. Вход «где мы»

Нет `STATE.md`: новое окно не знает, где остановились.

## 3. Хуки и запреты Claude Code

1) `.claude/settings.json` нет.
1) `.claude/settings.local.json` нет.

## 4. Antigravity

1) `.agents/hooks.json` нет: в Antigravity ни один хук проекта не работает.
2) Субагенты `.agents/agents/`: нет.

## 5. Навыки

1) `.agents/skills` нет.
1) `.claude/skills` нет.
1) `.gemini/skills` нет.

## 6. MCP и автопамять

1) `.mcp.json` нет.
2) Автопамять Claude вне репо `C:/Users/PC/.claude/projects/D--MyCraft-projects-vk-claude-bot/memory`: 2 файлов, 1370 байт. Antigravity ее не видит.

## 7. Зашитые пути и мертвые ссылки

1) Абсолютных путей этой машины в правилах, хуках, навыках и скриптах: 0 строк в 0 файлах. В остальных файлах (журналы, заметки) еще 1, их агент не исполняет.
2) Ссылок из правил и навыков на несуществующие файлы: 0.

## 8. Git

1) `.env` в .gitignore есть.
1) `runs/` в .gitignore нет.
1) `.claude/skills` в .gitignore нет.
2) Незакоммиченных путей 0.
3) pre-commit нет.

## 9. Ручной разбор (что скрипт не видит)

1) Перегруженный `CLAUDE.md` (50 571 байт, 537 строк). Превышает лимит обрезки Antigravity (24 000 байт) больше чем вдвое. В одном файле смешаны обязательные правила и инварианты (строки 9-41, 490-518), справочник структуры и проверок (строки 42-92), подробные разборы прошлых инцидентов (строки 93-433) и модель угроз (строки 434-489). Инварианты и краткие правила переезжают в `AGENTS.md` (до 12-14 КБ) и `docs/RULES.md` (до 12 КБ), принятые решения в `docs/DECISIONS.md`, длинные разборы и модель угроз в `kb/`.
2) Привязка правил и кода только к Claude. `CLAUDE.md` (строка 3), `README.md` (строки 1-14, 182-193, 266-300), `Dockerfile` (строки 1-33), `bot/claude_runner.py`, `bot/main.py` (строки 19, 251, 271, 576, 815, 846) и `scripts/check_setup.py` (строки 160-206) завязаны на `claude-agent-sdk` и `claude` CLI без абстракции бэкенда.
3) Автопамять Claude вне репозитория (`C:/Users/PC/.claude/projects/D--MyCraft-projects-vk-claude-bot/memory`, 2 файла, 1370 байт). В `ozon-ru-proxy-declined.md` (строки 11-15) записано принятое решение от 2026-10-12 не проксировать Ozon/Авито/WB через нестабильный РФ-сервер по PAC. Antigravity эту папку не читает. Решение нужно перенести в `docs/DECISIONS.md` и строкой с причиной в `docs/RULES.md`, после чего выставить `autoMemoryEnabled: false`.
4) Стиль речи, приватность и правило про субагентов. В `CLAUDE.md` проекта указан только язык (строки 6-7), а стиль общения, формат отчетов, роль ИИ и правило про `D:\VScode_projects\assets` живут в `~/.claude/CLAUDE.md` (7843 байта), который Antigravity не читает. Главное переносится в `AGENTS.md`, туда же добавляется новое правило владельца про использование субагентов и параллельных процессов, когда они ускоряют работу.
5) Разделение `.agents/` для разработки и для рантайма бота. Когда бот на сервере начнет запускать `agy` в папке `workspace/`, его рантаймовый конфиг `.agents/` (ограниченный агент `vk-bot`, `hooks.json`, `mcp_config.json`) должен генерироваться внутри `workspace/.agents/` (вне git), чтобы не смешиваться с девелоперскими хуками проекта в корневом `.agents/`.
6) Глобальная установка `harness-kit`. Ссылки навыка `~/.claude/skills/harness-kit` и `~/.gemini/config/skills/harness-kit` и `~/.claude/settings.json` уже настроены (`ok`). В `~/.gemini/antigravity-cli/settings.json` не выставлен `enableTerminalSandbox: false` (применяется при закрытом Antigravity). Самопроверка `D:/VScode_projects/harness-kit/tests/run.mjs` зеленая (209 проверок, `ALL OK`).
7) Модель и авторизация Antigravity для сервера. В `agy models` подтвержден точный идентификатор `gemini-4-neon-high` (`Gemini 4 Neon (High)`). Python SDK `google-antigravity` работает только через `GEMINI_API_KEY` или Vertex AI (личную подписку OAuth не поддерживает). Личную подписку поддерживает `agy` CLI (`--input-format stream-json --output-format stream-json --model gemini-4-neon-high`), квоты без траты токенов отдает `agy usage --json`, уборку сессий делает `agy conversations clean`. В headless-контейнере Linux для хранения OAuth-токена `agy` нужен D-Bus Secret Service (`dbus` + разблокированный `gnome-keyring` или `pass-secret-service`), иначе токен не сохраняется между запусками.

## 10. План перестройки (на согласование)

Каждый шаг в репозитории отдельным коммитом, откат через `git` и `.harness-backup/`.

### Часть А. Универсальная организация проекта (harness-kit)

1) Скрипты и вход (`install.mjs --only scripts,entry --apply`). Поставить `scripts/harness/`, `STATE.md`, `docs/RULES.md`, `docs/DECISIONS.md`, дополнить `.gitignore` (`runs/`, `.claude/skills`, `.harness-backup/`). Проверка `python scripts/harness/state_check.py`.
2) Правила и перенос автопамяти. Собрать `AGENTS.md` (до 12-14 КБ) со стилем речи, правилом про субагентов, инвариантами VPS и схемой проекта. Перенести решения и разборы из старого `CLAUDE.md` и автопамяти Claude (`ozon-ru-proxy-declined.md`) в `docs/DECISIONS.md`, `docs/RULES.md` и `kb/`. Заменить `CLAUDE.md` на `@AGENTS.md` и хвост только про Claude. Проверка `python scripts/harness/state_check.py --sizes`.
3) Навыки, хуки и отключение автопамяти (`install.mjs --only skills,hooks,memory --apply`). Создать `.agents/skills/` и ссылку `.claude/skills`, поставить `agy_adapter.mjs`, `guard.mjs`, `session_start.mjs`, `prompt_log.mjs`, `.claude/settings.json` (с `autoMemoryEnabled: false`), `.agents/hooks.json`, `.agents/harness.json`, `.git/hooks/pre-commit`. Проверка пробами `agy_adapter.mjs pre` на опасных и обычных командах.

### Часть Б. Универсальный инференс бота (Claude + Antigravity `gemini-4-neon-high`)

4) Абстракция бэкенда и общие инструменты. Разделить `bot/agent_tools.py` на чистую логику инструментов + адаптеры (MCP для Claude SDK и локальный Streamable HTTP MCP на `127.0.0.1` с одноразовым Bearer-токеном для `agy`, плюс легкий `web_fetch` с проверкой `netcheck` для `agy`). Вынести общий интерфейс `bot/runner.py`, сохранив `bot/claude_runner.py` рабочим без регрессий. Проверка локальными тестами инструментов и `netcheck`.
5) Раннер Antigravity (`bot/agy_runner.py` + `bot/agy_guard.py`). Запуск `agy --input-format stream-json --output-format stream-json --model gemini-4-neon-high --agent vk-bot`, генерация изолированного `workspace/.agents/` (агент, `mcp_config.json`, `hooks.json` с `agy_guard.py`, который держит те же границы чтения `workspace/media`, SSRF `netcheck` и белый список инструментов), разбор `agy usage --json` для `/limits`, очистка через `agy conversations clean`, `AGY_CLI_DISABLE_AUTO_UPDATE=true`, очистка секретов из env. В `bot/config.py`, `bot/sessions.py`, `bot/main.py`, `scripts/check_setup.py` добавить `AGENT_BACKEND` (`antigravity` / `claude`) и `AGY_MODEL` (`gemini-4-neon-high`). Проверка локальными тестами и живым ходом `agy` локально.
6) Контейнер и деплой (`Dockerfile`, `docker-compose.yml`, `deploy/deploy.sh`, `.env.example`). Добавить установку `agy` CLI и легковесного keyring-бэкенда (`dbus` + `gnome-keyring`) в образ рядом с существующим Claude Code (чтобы оба бэкенда жили в одном образе и переключались одной строкой в `.env`). Добавить команду `./deploy/deploy.sh agy-login` для одноразового OAuth-входа в контейнер. Сохранить все потолки ресурсов (`mem_limit: 640m`, `oom_score_adj: 800`, VPN `xray` не трогаем).
7) Документация (`README.md`, `STATE.md`, `docs/DECISIONS.md`). Полностью обновить `README.md` под универсальную платформу (работа с Claude и с Antigravity/Gemini 4 Neon High, настройка обоих вариантов, `/limits`, безопасность, деплой).
8) Деплой и живая проверка на VPS. Задеплоить образ, пройти OAuth-вход `agy` в контейнере, проверить живым запросом (ответ `gemini-4-neon-high`, чтение фото, MCP-инструмент, хук-охранник на запрещенный путь/SSRF, `/limits`, замер пиковой памяти контейнера при ходе и при снимке Chromium).

### Решения, которые нужны от владельца перед стартом

1) Подтвердить план по частям А и Б целиком.
2) Способ авторизации Antigravity на сервере. Рекомендую вариант 1 (личная подписка через OAuth `agy` с одноразовым входом `./deploy/deploy.sh agy-login` и сохранением в `agent-home` контейнера через `gnome-keyring`), альтернатива 2 (ключ `GEMINI_API_KEY` с оплатой по токенам через Google AI Studio).
3) Имя папки на сервере и контейнера. Рекомендую оставить `/opt/vk_claude_bot` и имя контейнера `vk-claude-bot` как есть (чтобы не ломать текущую установку и не трогать хост), переименовав только внутри документации описание на универсальное.
4) После завершения перестройки обновить пользовательский `~/.gemini/antigravity-cli/settings.json` (`enableTerminalSandbox: false`, `--no-survey`, при желании строка статуса) при закрытом Antigravity, и удалить старую автопамять Claude (`~/.claude/projects/.../memory`) после сверки переноса.
