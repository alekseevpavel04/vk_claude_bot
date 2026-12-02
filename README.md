# vk_claude_bot

> **In English.** A personal AI assistant for VK (VKontakte) direct messages with pluggable agent backends: **Google Antigravity** (default, Gemini 4 Neon High) and **Claude Code**. You text the bot from your phone, the selected backend processes the message on your VPS, and the reply comes back in the same chat.
>
> - **Backends:** switch between `AGENT_BACKEND=antigravity` (`agy` CLI, `gemini-4-neon-high`) and `AGENT_BACKEND=claude` (`claude-agent-sdk`) with one line in `.env` — both runtimes live in the same Docker image.
> - **Capabilities:** conversation memory per chat, web search and page reading, a headless Chromium browser for screenshots and page actions, sending images and files back to the chat, reading attached photos, PDFs, `.docx`, forwarded messages and wall reposts, wine ratings from Vivino, Wildberries item lookup.
> - **Architecture:** VK Bots Long Poll → Python bot in Docker on a VPS → `bot/runner.py` (Antigravity `agy` stream-json + local Streamable HTTP MCP, or Claude Agent SDK) → `messages.send`.
> - **Security model:** only user IDs from an allowlist (`ALLOWED_USER_IDS`) are served. Both backends enforce an explicit tool whitelist and a `PreToolUse` guard hook (`bot/agy_guard.py` / `bot/claude_runner.py`). There are no shell or file-write tools (`Bash`/`run_command`, `Write`/`write_file`, `Edit`/`edit_file` are disallowed). The container has capped memory, CPU and PIDs, dropped capabilities and `no-new-privileges`. All outgoing requests by agent-chosen URLs, including redirects and browser subresources, are checked against private and internal addresses (SSRF blocking).
>
> The rest of this README is in Russian.

Личный ассистент ВКонтакте на VPS с поддержкой двух подписок: **Antigravity** (по умолчанию Gemini 4 Neon High, `gemini-4-neon-high`) и **Claude Code**. Пишешь боту с телефона, сообщение уходит на сервер, там его обрабатывает выбранный бэкенд, ответ возвращается в тот же диалог. Переключение между Antigravity и Claude занимает одну строку в `.env`.

Что умеет:

- отвечать на вопросы, помня контекст разговора;
- искать в интернете и читать страницы;
- **смотреть на сайт глазами**: открыть его настоящим Chromium, снять экран, нажать нужную кнопку или вкладку и разглядеть снимок;
- **присылать в переписку картинки и файлы**: «пришли фото вот отсюда»;
- **проверять вино по Vivino**: с фотографии бутылки или целой полки — рейтинг каждого, одним запросом на все сразу;
- смотреть присланные фото, PDF (включая рендер страниц картинкой) и документы Word (`.docx`);
- разбирать пересланные сообщения, ответы на чужие реплики и репосты записей со стены вместе с их текстом, картинками и ссылками;
- показывать, чем занят, пока думает («печатает» + редактируемая заметка о ходе работы).

Чего не увидит: картинку стикера (ВК отдаёт ботам только факт отправки) и голосовые без расшифровки от ВК. Своего распознавания речи нет — оно не влезает в ресурсы сервера.

Чего **не** умеет намеренно: выполнять команды на сервере, писать и править системные файлы. В обоих бэкендах действует явный белый список инструментов и `PreToolUse` хук-охранник.

## Как это выглядит

Реальная переписка с ботом, перенесена из ВКонтакте без правок; длинные ответы сокращены.

![Поиск со ссылками, память контекста, скриншот сайта в чат](docs/screenshots/demo.png)

## Как это устроено

```
телефон → ВКонтакте → Bots Long Poll → бот (контейнер на VPS)
                                        ├── проверка: id отправителя в белом списке
                                        ├── вложения → workspace/media/<peer_id>/
                                        ├── bot/runner.py:
                                        │     ├── antigravity: agy stream-json + локальный HTTP MCP + agy_guard.py
                                        │     └── claude: claude-agent-sdk query(resume=...) + PreToolUse hook
                                        └── ответ → messages.send (кусками по 4000)
```

**Long Poll, а не Callback API**: бот сам ходит за событиями исходящими запросами, поэтому серверу не нужен белый IP, домен и HTTPS-сертификат. Бот одинаково работает и на VPS, и на обычном компьютере.

**Универсальный инференс**: в Docker-образе сразу стоят оба CLI (`agy` и `claude`). Выбор активного бэкенда задаётся в `.env` (`AGENT_BACKEND=antigravity` или `AGENT_BACKEND=claude`). В `workspace/state.json` рядом с `session_id` хранится имя бэкенда, поэтому при смене подписки старые и новые сессии не конфликтуют.

**Свои инструменты общие для обоих бэкендов** (`bot/agent_tools.py`):
- для Claude они подключаются через внутрипроцессный `create_sdk_mcp_server`;
- для Antigravity бот на время хода поднимает локальный Streamable HTTP MCP-сервер (`bot/mcp_http.py`) строго на `127.0.0.1` с одноразовым Bearer-токеном и добавляет легкий `web_fetch` с проверкой редиректов. Ключ ВК в подпроцесс `agy` не передаётся, лишний Python-процесс не создаётся.

**Контекст** живёт на диске (в сессиях `agy` или транскриптах Claude), а `workspace/state.json` хранит связку «peer_id → (session_id, backend)», чтобы разговор пережил перезапуск. Просроченные разговоры убираются автоматически (`SESSION_TTL_HOURS`).

## Смотреть, присылать, искать вино

Инструменты поверх штатных (`bot/agent_tools.py`) — обычные функции в коде бота, а не доступ к системе:

- **Глаза**: `page_screenshot` и `page_read` открывают страницу системным Chromium по DevTools Protocol (без Playwright) и умеют нажимать элементы, вводить поиск и прокручивать (`actions`).
- **Руки**: `send_photo`, `send_file` и `save_image` присылают картинки и файлы прямо в диалог (с конвертацией `webp -> jpg` через Pillow). Отправить можно только файл из `workspace/media` или по проверенному внешнему URL. Для этого ключу сообщества нужны права **«Фотографии»** и **«Документы»**.
- **Документы**: `pdf_page` рендерит страницу PDF картинкой через `poppler-utils`, а `.docx` разбирается `bot/documents.py` без LibreOffice.
- **Маркетплейсы**: Wildberries, Ozon и Авито блокируют IP дата-центра. Карточки Wildberries достаются через служебный API `card.wb.ru` (`bot/wildberries.py`); на Ozon и Авито бот честно отвечает «сайт не пустил». При необходимости в `.env` есть `HTTPS_PROXY` и `BROWSER_PROXY`.
- **Вино**: `wine_search` ищет на Vivino сразу пачку названий латиницей за один вызов и возвращает кандидатов с рейтингом и числом оценок.

## Изоляция от остального сервера

Бот живёт в одном Docker-контейнере со своим Node, Python, `agy` и `claude`. На хосте не появляется ни глобальных пакетов, ни правок системных конфигов.

Все данные лежат в двух папках рядом с проектом:
- `workspace/` — состояние (`state.json`), присланные файлы (`media/`), отчёты `/bug` (`reports/`), метка выключения (`.killed`) и рантаймовый конфиг `workspace/.agents/`;
- `claude-home/` — домашняя папка агентов (`/home/bot` внутри контейнера: `.gemini`, `.local/share/keyrings`, `.claude`). Разделена с `workspace/` намеренно, чтобы транскрипты и токены никогда не попадали в песочницу чтения.

### Потолки ресурсов

Подобраны по замерам на VPS с 1 vCPU и 955 МБ RAM, где рядом работает приоритетный сервис:

| Ограничение | Значение | Зачем |
| --- | --- | --- |
| `mem_limit` | 640 МБ | При превышении ядро убивает процесс внутри контейнера, не трогая соседей на хосте. |
| `memswap_limit` | 1280 МБ | 640 МБ swap на пиковые всплески (например, Chromium). |
| `cpus` | 0.8 | Пятая часть ядра всегда остаётся системе. |
| `cpu_shares` | 512 | При споре за процессор соседние сервисы получают его первыми. |
| `pids_limit` | 256 | Защита таблицы процессов от зацикливания. |
| `oom_score_adj` | 800 | При общей нехватке памяти хоста ядро выбирает бота первым. |

### Что убирается само

| Что | Когда | Чем |
| --- | --- | --- |
| Скачанные вложения | старше `MEDIA_TTL_DAYS` и свыше `MEDIA_MAX_TOTAL_MB` | раз в час и при старте |
| Просроченные разговоры и их транскрипты | старше `SESSION_TTL_HOURS` | раз в час и при старте (активные не трогаются) |
| Отчёты `/bug` и журнал ошибок | свыше 5 МБ / 100 файлов / 1 МБ на лог | `bot/reports.py` |
| Висячие образы и кэш сборок Docker | при каждом деплое | `deploy.sh` (лимит кэша 1 ГБ) |
| Логи контейнера | постоянно | ротация 10 МБ × 3 |

## Шаг 1. Сообщество ВКонтакте

1. Создай сообщество (`vk.com/groups` → «Создать сообщество»).
2. **Управление → Сообщения** → включить «Сообщения сообщества».
3. Там же **Настройки для бота** → включить «Возможности ботов».
4. **Управление → Работа с API → Ключи доступа** → создать ключ со **всеми четырьмя** правами: «Управление сообществом», «Сообщения сообщества», «Фотографии», «Документы». Это `VK_TOKEN`.
5. **Работа с API → Long Poll API** → «Включён», версия API `5.199`.
6. Вкладка **Типы событий** → включить «Входящее сообщение» (`message_new`).

## Шаг 2. Настройка `.env` и выбор подписки

```bash
cp .env.example .env
cp deploy/deploy.env.example deploy/deploy.env
```

Заполни `VK_TOKEN`, `VK_GROUP_ID`, `ALLOWED_USER_IDS` в `.env` и адрес сервера `VPS_HOST` в `deploy/deploy.env`. Оба файла в `.gitignore`.

### Вариант А. Antigravity (по умолчанию, Gemini 4 Neon High)

В `.env`:

```env
AGENT_BACKEND=antigravity
AGY_MODEL=gemini-4-neon-high
```

- **Локально**: установи `agy` (`irm https://antigravity.google/cli/install.ps1 | iex` на Windows или `curl -fsSL https://antigravity.google/cli/install.sh | bash` на Linux/macOS) и войди один раз командой `agy`.
- **На сервере (VPS)**: после `install` / `update` выполни одноразовый вход по личной подписке:

```bash
./deploy/deploy.sh agy-login
```

Скрипт запустит `agy` внутри контейнера в SSH-режиме, покажет ссылку для Google OAuth, ты откроешь её в браузере на своём компьютере и вставишь полученный код обратно в терминал. Токен сохранится в `gnome-keyring` внутри примонтированного `claude-home/` и переживёт перезапуски контейнера.

### Вариант Б. Claude Code

На машине с браузером выполни `claude setup-token` и пропиши в `.env`:

```env
AGENT_BACKEND=claude
CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-...
# CLAUDE_MODEL=claude-sonnet-5-5
```

Переключение между вариантами А и Б — поменять `AGENT_BACKEND` в `.env` и выполнить `./deploy/deploy.sh update`.

## Шаг 3. Проверка и установка на VPS

Локальная проверка до деплоя:

```bash
python -m scripts.check_setup
```

Установка на VPS (на Windows запускать из **Git Bash**):

```bash
./deploy/deploy.sh install
./deploy/deploy.sh agy-login   # если используется AGENT_BACKEND=antigravity
./deploy/deploy.sh check       # проверка VK, браузера, квот и ответа модели в контейнере
```

Управление сервером:

| Команда | Что делает |
| --- | --- |
| `./deploy/deploy.sh update` | залить свежий код и пересобрать контейнер |
| `./deploy/deploy.sh agy-login` | одноразовый OAuth-вход Antigravity в контейнере |
| `./deploy/deploy.sh check` | прогнать `check_setup` внутри контейнера |
| `./deploy/deploy.sh logs` | живой лог |
| `./deploy/deploy.sh status` | состояние контейнера |
| `./deploy/deploy.sh stop` / `start` / `restart` | управление сервисом (`start` снимает метку `/stop`) |
| `./deploy/deploy.sh bugs` | последние отчёты `/bug` и журнал ошибок инструментов |
| `./deploy/deploy.sh shell` | шелл внутри контейнера |
| `./deploy/deploy.sh uninstall` | снести бота с сервера |

## Команды в чате

| Команда | Что делает |
| --- | --- |
| `/help` | Справка |
| `/stop` | Прервать текущий ответ; если бот свободен — выключить на сервере (с подтверждением) |
| `/cancel` | Только прервать ответ, никогда не выключает |
| `/new` | Забыть контекст этого разговора |
| `/limits` | Остаток квоты подписки и время до обнуления |
| `/status` | Чем занят, длина очереди, возраст контекста |
| `/clear` | Полная очистка всех разговоров и скачанных файлов |
| `/bug текст` | Сохранить отчёт о сбое с технической записью последнего хода |

### Про лимиты подписки (`/limits`)

- **На Antigravity** бот вызывает `agy usage --json` без траты токенов и показывает точный процент расхода/остатка и время до сброса по 5-часовому и недельному окнам.
- **На Claude** API отдаёт точный процент только ближе к потолку (~90%), до этого показывается состояние и время до обновления окна.

## Основные настройки `.env`

Все параметры описаны в `.env.example`:

- `AGENT_BACKEND` (`antigravity` | `claude`) — активный бэкенд инференса.
- `AGY_MODEL` (`gemini-4-neon-high`) — модель Antigravity из `agy models`.
- `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_MODEL` — настройки для бэкенда `claude`.
- `ALLOWED_USER_IDS` — белый список числовых ID ВКонтакте через запятую.
- `SESSION_TTL_HOURS` (168), `MEDIA_TTL_DAYS` (7), `MEDIA_MAX_TOTAL_MB` (512), `MAX_ATTACHMENT_MB` (20) — лимиты хранения.
- `MESSAGE_MERGE_SECONDS` (5) — окно склейки нескольких подряд идущих сообщений в один вопрос.
- `SHOW_TOOL_PROGRESS` (true) — редактируемая заметка о шагах агента.
- `MAX_TURNS` (40), `AUTOCOMPACT_PERCENT` (20) — потолки шагов и автосжатия (Claude).
- `CHROMIUM_PATH`, `HTTPS_PROXY`, `BROWSER_PROXY` — путь к браузеру и опциональный прокси.

## Структура проекта

```
bot/
  config.py         чтение .env и выбор бэкенда (antigravity / claude)
  http.py           общая aiohttp-сессия с certifi
  vk.py             клиент VK API и цикл Long Poll
  media.py          вложения, пересланные, посты со стены, уборка
  formatting.py     markdown → плоский текст, нарезка по 4000 символов
  sessions.py       peer_id → (session_id, backend), TTL и очистка
  netcheck.py       проверка адресов и защита от SSRF
  browser.py        Chromium по DevTools Protocol: текст, снимки, actions
  images.py         webp → jpg и сжатие под требования ВК
  documents.py      разбор .docx и рендер страниц PDF (poppler)
  reports.py        отчёты /bug и журнал ошибок инструментов
  vivino.py         поиск рейтингов вин на Vivino
  wildberries.py    карточка товара через API card.wb.ru
  agent_tools.py    общие инструменты и адаптер для Claude SDK
  mcp_http.py       локальный Streamable HTTP MCP-сервер (127.0.0.1) для agy
  runner.py         единый фасад инференса, квот и уборки сессий
  agy_runner.py     бэкенд Antigravity CLI (stream-json, usage, conversations)
  agy_guard.py      PreToolUse хук-охранник для рантайма Antigravity
  claude_runner.py  бэкенд Claude Agent SDK, системный промпт, хук-охранник
  main.py           диспетчер, очередь на собеседника, команды
scripts/
  check_setup.py    проверка конфигурации и живого ответа активного бэкенда
  entrypoint.sh     старт D-Bus + gnome-keyring в контейнере
  agy_login.sh      интерактивный OAuth-вход `agy` в контейнере
  harness/          скрипты проверки состояния репозитория (`state_check.py`)
deploy/
  deploy.sh         установка и управление на VPS по SSH
AGENTS.md, CLAUDE.md, STATE.md, docs/, kb/  общие правила и база знаний проекта
```

## Безопасность

- `.env` и `deploy/deploy.env` в `.gitignore`, на сервере `.env` кладётся с правами `600`.
- В контейнере процесс работает не от root (`uid 10001`), с `cap_drop: [ALL]` и `no-new-privileges`.
- У агента нет `Bash`/`run_command`, `Write`/`write_file`, `Edit`/`edit_file`.
- Оба бэкенда проверяют каждый вызов через `PreToolUse` хук (`bot/agy_guard.py` и `bot/claude_runner.py`):
  - чтение файлов (`read_file`/`Read`) и `pdf_page` разрешены строго внутри `workspace/media`;
  - домашняя папка агентов (`claude-home` -> `/home/bot`) вынесена за пределы `workspace`;
  - все внешние URL (включая каждый шаг редиректа и все подзапросы Chromium) проходят `bot/netcheck.py` против приватных адресов (`127.0.0.1`, `169.254.169.254`, `172.17.0.1` и т.д.);
  - `send_photo` и `send_file` проверяют локальные пути через `_resolve_local` строго внутри `workspace/media`;
  - любой инструмент вне белого списка отклоняется хуком;
  - в Antigravity дополнительно выставлены inline `--settings` с `permissions.deny` на `command(*)`, `write_file(*)`, `execute_url(*)`.
- Секреты бота (`VK_TOKEN`, `ALLOWED_USER_IDS`, `VK_GROUP_ID`, `CLAUDE_CODE_OAUTH_TOKEN`) вычищаются из окружения подпроцессов агента.
- Бот отвечает только в личных сообщениях пользователям из `ALLOWED_USER_IDS` и отсекает повторы Long Poll.
- Подробная модель угроз (включая осознанный риск подмены инструкций через внешние сайты) описана в `kb/architecture-and-security.md`.

## Локальный запуск и разработка

```bash
python -m venv .venv
.venv/Scripts/pip.exe install -r requirements.txt   # Linux/macOS: .venv/bin/pip
python -m scripts.check_setup
python -m bot.main
```

Не держи бота запущенным одновременно локально и на VPS — два Long Poll на одну группу делят события между собой.

Репозиторий организован универсально под Antigravity и Claude Code: единые правила в `AGENTS.md` (подключаются в `CLAUDE.md` через `@AGENTS.md`), общие навыки в `.agents/skills/` (ссылка `.claude/skills`), общие хуки в `.claude/hooks/` через адаптер `.agents/hooks.json`, проверка актуальности входа в `scripts/harness/state_check.py`.
