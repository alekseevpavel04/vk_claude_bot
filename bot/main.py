"""Точка входа: слушает Long Poll ВК и гоняет сообщения через выбранного агента."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import signal
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp

from . import agent_tools, formatting, runner
from .config import MESSAGE_LIMIT, Config, ConfigError, load_config
from .http import make_session
from .media import MediaStore, MessagePart
from .reports import LogTail, ReportStore, TurnTrace, clip
from .sessions import SessionStore
from .vk import VkClient, iter_events

log = logging.getLogger("vk_claude_bot")

# Как часто обновлять индикатор «печатает» (ВК гасит его примерно через 10 с).
TYPING_INTERVAL = 5.0
# Не чаще одной правки заметки о ходе работы в эти секунды и не больше строк
# в ней за ход. Заметка одна на весь ход, поэтому строк можно больше, чем было
# отдельных сообщений: чат от них не разъезжается.
PROGRESS_MIN_INTERVAL = 3.0
PROGRESS_MAX_PER_TURN = 20

HELP_TEXT = """\
Просто напиши вопрос — отвечу. Можно кидать фото и документы, я их посмотрю.
Умею искать в интернете, если вопрос про свежие данные.

Ещё умею:
— открывать сайты настоящим браузером и смотреть на них глазами, если текстом
  страница не даётся или важно, как оно выглядит;
— присылать картинки и файлы прямо сюда: «пришли фото вот отсюда»;
— смотреть рейтинги вин на Vivino. Кидай фото бутылки или целой полки: скажу,
  у чего какая оценка. Хочешь проверить все — так и напиши.

Команды:
/stop — прервать ответ; если я свободен, выключить меня (спрошу подтверждение)
/cancel — только прервать ответ, никогда не выключает
/new — забыть контекст этого разговора и начать заново
/limits — сколько потрачено лимитов подписки и когда обнулятся
/status — чем занят прямо сейчас
/clear — полная очистка: все разговоры и все файлы
/bug что не так — что-то сломалось: сохраню отчёт вместе с технической
  записью последнего ответа, чтобы потом починить
/help — это сообщение

Предупрежу сам, когда расход подойдёт к лимиту. Посмотреть остаток и время
обновления квоты можно командой /limits.\
"""

# Сколько секунд действует подтверждение /stop.
STOP_CONFIRM_WINDOW = 120

# peer_id беседы начинается с этого числа; всё, что меньше — личная переписка.
CHAT_PEER_BASE = 2_000_000_000

# Сколько id обработанных сообщений помнить ради защиты от повторов.
SEEN_MESSAGES_LIMIT = 500

# Догон пропущенного: сколько последних сообщений переписки смотреть и какой
# давности вопрос ещё имеет смысл поднимать. Вопрос, заданный до перерыва в
# несколько часов, человек скорее задаст заново, чем ждёт ответа на него.
CATCH_UP_HISTORY = 20
CATCH_UP_MAX_AGE = 3600

# Сколько вопросов может ждать своей очереди у одного собеседника.
QUEUE_LIMIT = 5

# Потолок на один ход. Без него зависший агент держал бы собеседника вечно:
# бот молчит, очередь стоит, и понять это можно только по /status.
TURN_TIMEOUT = 900

# Потолок на скачивание всех вложений одного сообщения.
MEDIA_TIMEOUT = 180

# Потолок ожидания продолжения (само окно — MESSAGE_MERGE_SECONDS в .env):
# поток сообщений не должен откладывать ответ бесконечно.
COALESCE_MAX = 15.0

# Задержка между частями длинного ответа — против флуд-контроля ВК.
CHUNK_PAUSE = 0.35

STOP_CONFIRM_REPLY = """\
Точно выключить? Я остановлюсь целиком и сам обратно не поднимусь — ни после
перезапуска контейнера, ни после перезагрузки сервера.

Отправь /stop ещё раз в течение двух минут, если да.\
"""

STOP_REPLY = """\
Выключаюсь. Включить обратно: ./deploy/deploy.sh start\
"""

CLEAR_INTRO = "Чищу всё: разговоры и файлы…"

# Команда — это слэш и одно слово. Всё остальное («/usr/bin/env — что это?»)
# отправляется Claude как обычный вопрос.
_COMMAND = re.compile(r"^/([^\W\d_][\w-]*)$", re.UNICODE)


@dataclass
class Job:
    # Всё сообщение целиком: внутри могут быть пересланные и ответ, а их нужно
    # разбирать наравне с самим текстом.
    message: dict[str, Any]
    message_id: int


class PeerWorker:
    """Обрабатывает сообщения одного собеседника строго по одному за раз."""

    def __init__(self, peer_id: int, bot: "Bot") -> None:
        self.peer_id = peer_id
        self._bot = bot
        self._queue: asyncio.Queue[Job] = asyncio.Queue()
        self._loop_task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self.busy_since: float | None = None

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._run(), name=f"peer-{self.peer_id}")

    def submit(self, job: Job) -> bool:
        """Ставит вопрос в очередь. False — очередь переполнена."""
        if self._queue.qsize() >= QUEUE_LIMIT:
            return False
        self._queue.put_nowait(job)
        return True

    @property
    def queued(self) -> int:
        return self._queue.qsize()

    @property
    def busy(self) -> bool:
        return self._turn_task is not None and not self._turn_task.done()

    def cancel_current(self) -> bool:
        if self.busy and self._turn_task is not None:
            self._turn_task.cancel()
            return True
        return False

    async def close(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task

    async def _run(self) -> None:
        while True:
            jobs = [await self._queue.get()]
            # «Печатает» включаем сразу, ещё на паузе: иначе после отправки
            # сообщения несколько секунд не происходит вообще ничего.
            typing = asyncio.create_task(self._bot.keep_typing(self.peer_id))
            try:
                await self._gather(jobs)
                self._turn_task = asyncio.create_task(self._handle(jobs))
                self.busy_since = time.monotonic()
                try:
                    await self._turn_task
                except asyncio.CancelledError:
                    # Отменён именно ход (командой /stop), а не весь воркер.
                    if self._loop_task is not None and self._loop_task.cancelling():
                        raise
                    await self._say(self.peer_id, "Остановил. Что дальше?")
                except Exception as exc:  # noqa: BLE001 — воркер переживает любой сбой
                    log.exception("Ошибка при обработке сообщения от %s", self.peer_id)
                    await self._say(self.peer_id, f"Что-то сломалось: {exc}")
            finally:
                typing.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await typing
                self._turn_task = None
                self.busy_since = None
                for _ in jobs:
                    self._queue.task_done()

    async def _gather(self, jobs: list[Job]) -> None:
        """Добирает сообщения, пришедшие сразу следом, чтобы ответить разом.

        Переслав что-то с телефона, человек тут же дописывает комментарий — ВК
        шлёт это двумя сообщениями подряд, и без паузы бот отвечал бы на репост
        и на комментарий порознь, не связав их. Отсчёт идёт от последнего
        сообщения, поэтому вопрос, набранный в три захода, тоже соберётся в один.
        """
        window = self._bot.config.merge_window_seconds
        if window <= 0:
            return
        deadline = time.monotonic() + COALESCE_MAX
        while True:
            left = min(window, deadline - time.monotonic())
            if left <= 0:
                break
            try:
                jobs.append(await asyncio.wait_for(self._queue.get(), timeout=left))
            except asyncio.TimeoutError:
                break
        if len(jobs) > 1:
            log.info("Сообщений собрано в один вопрос: %s", len(jobs))

    async def _say(self, peer_id: int, text: str) -> None:
        """Отправка, которая не может убить воркер.

        Сообщения об ошибке шлются из блока except: если сама отправка упадёт
        (сеть, флуд-контроль, запрет писать этому человеку), исключение вылетит
        из цикла и воркер молча умрёт — дальше этот собеседник не дождётся
        вообще ничего.
        """
        try:
            await self._bot.reply(peer_id, text)
        except Exception:  # noqa: BLE001
            log.exception("Не удалось отправить сообщение в %s", peer_id)

    async def _handle(self, jobs: list[Job]) -> None:
        bot = self._bot
        progress = _ProgressReporter(bot, self.peer_id)

        # Скачивание — тоже под таймаутом, и отдельно от хода: оно идёт до него,
        # а сервер, отдающий файл по байту в минуту, держал бы соединение живым
        # сколько угодно (sock_read так и не сработает).
        try:
            messages = await asyncio.wait_for(self._collect(jobs), timeout=MEDIA_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("Вложения от %s не скачались за %s с", self.peer_id, MEDIA_TIMEOUT)
            await self._say(self.peer_id, "Не смог скачать вложения — ВК не отдаёт файлы.")
            return
        backend = bot.config.agent_backend
        read_tool = "read_file" if backend == runner.BACKEND_ANTIGRAVITY else "Read"
        prompt = _build_prompt(messages, read_tool=read_tool)
        files = _attached_files(messages)

        stored = bot.sessions.get(self.peer_id)
        if stored is not None and stored.backend != backend:
            log.info(
                "Смена бэкенда для %s (%s -> %s) — начинаю новый разговор",
                self.peer_id,
                stored.backend,
                backend,
            )
            bot.sessions.reset(self.peer_id)
            stored = None
        elif stored is not None and stored.age_hours() > bot.config.session_ttl_hours:
            log.info(
                "Разговор с %s не обновлялся %.0f ч — начинаю с чистого листа",
                self.peer_id,
                stored.age_hours(),
            )
            await runner.forget_sessions(bot.config.workspace, [stored.session_id], backend=backend)
            bot.sessions.reset(self.peer_id)
            stored = None

        # Свои инструменты агента знают, с кем идёт разговор: «пришли фото»
        # обязано уйти тому, кто спросил, а не тому, кто спросил последним.
        tools_context = agent_tools.ToolContext(
            peer_id=self.peer_id,
            vk=bot.vk,
            http=bot.vk.session,
            media_dir=bot.config.media_dir,
            max_bytes=bot.config.max_attachment_bytes,
            enforce_cap=bot.media.enforce_total_cap,
        )

        trace = TurnTrace(started=time.time(), prompt=prompt, outcome="не завершён: прерван или ещё идёт")
        bot.last_turn[self.peer_id] = trace

        try:
            result = await asyncio.wait_for(
                runner.run_turn(
                    backend=backend,
                    prompt=prompt,
                    cwd=bot.config.workspace,
                    resume=stored.session_id if stored else None,
                    model=bot.config.active_model,
                    max_turns=bot.config.max_turns,
                    on_tool=progress.report if bot.config.show_tool_progress else None,
                    tools_context=tools_context,
                    expect_files=files,
                    compact_percent=bot.config.autocompact_percent,
                ),
                timeout=TURN_TIMEOUT,
            )
        except asyncio.TimeoutError:
            log.warning("Ход для %s не уложился в %s с — прерываю", self.peer_id, TURN_TIMEOUT)
            trace.outcome = f"прерван по таймауту {TURN_TIMEOUT} с"
            bot.record_errors(self.peer_id, [("ход", trace.outcome)])
            await progress.finish()
            await self._say(
                self.peer_id,
                f"Не уложился в {TURN_TIMEOUT // 60} минут и прервался. "
                "Попробуй сузить вопрос или начать заново: /new",
            )
            return

        if result.session_id:
            bot.sessions.remember(self.peer_id, result.session_id, backend=backend)
        alerts = bot.remember_limits(result.rate_limits)

        trace.steps = list(result.steps)
        errors = list(result.tool_errors)
        retry = await self._insist_on_files(result, tools_context, progress)
        if retry is not None:
            trace.steps += ["-- повтор: агент не открыл присланные файлы --", *retry.steps]
            errors += retry.tool_errors
            result = retry
            if result.session_id:
                bot.sessions.remember(self.peer_id, result.session_id, backend=backend)
            alerts += bot.remember_limits(result.rate_limits)

        trace.answer = result.text
        trace.outcome = "с ошибкой" if result.is_error else "завершён"
        if result.unread_files:
            trace.outcome += ", не открыты: " + ", ".join(p.name for p in result.unread_files)
        if result.is_error:
            errors.append(("ход", result.text))
        bot.record_errors(self.peer_id, errors)

        # Ответ — всегда новое сообщение, следом за заметкой о ходе работы.
        await progress.finish()
        await bot.reply(self.peer_id, result.text)
        for alert in alerts:
            await bot.reply(self.peer_id, alert)
        if result.cost_usd:
            log.info("Ход для %s стоил $%.4f", self.peer_id, result.cost_usd)

    async def _insist_on_files(
        self,
        result: runner.TurnResult,
        tools_context: agent_tools.ToolContext,
        progress: "_ProgressReporter",
    ) -> runner.TurnResult | None:
        """Второй заход, если агент ответил, не открыв часть присланных файлов.

        Ответ по одной фотографии из четырёх ничем не отличается от обычного:
        он связный, уверенный и по существу — заметить подмену может только
        человек, который знает, что было на остальных трёх. Поэтому проверяет
        не промпт, а код: `run_turn` считает вызовы чтения по присланным путям, и
        если что-то осталось неоткрытым, ход переигрывается один раз. Один, а
        не до победного: упрямый отказ смотреть файл не должен жечь лимиты.
        """
        bot = self._bot
        if not result.unread_files or result.is_error or not result.session_id:
            return None

        backend = bot.config.agent_backend
        read_tool = "read_file" if backend == runner.BACKEND_ANTIGRAVITY else "Read"
        names = ", ".join(path.name for path in result.unread_files)
        log.warning("Прошу агента досмотреть файлы для %s: %s", self.peer_id, names)
        await progress.report("🔁 Досматриваю остальные файлы")

        paths = "\n".join(str(path) for path in result.unread_files)
        prompt = (
            "Стоп. Ты ответил, не открыв присланные файлы — вот они:\n"
            f"{paths}\n"
            f"Открой инструментом {read_tool} каждый, отдельным вызовом, и ответь на исходный "
            "вопрос заново, целиком, с учётом всего, что на них. Про саму заминку "
            "человеку не рассказывай: он её не видел, ему нужен ответ."
        )
        try:
            retry = await asyncio.wait_for(
                runner.run_turn(
                    backend=backend,
                    prompt=prompt,
                    cwd=bot.config.workspace,
                    resume=result.session_id,
                    model=bot.config.active_model,
                    max_turns=bot.config.max_turns,
                    on_tool=progress.report if bot.config.show_tool_progress else None,
                    tools_context=tools_context,
                    expect_files=list(result.unread_files),
                    compact_percent=bot.config.autocompact_percent,
                ),
                timeout=TURN_TIMEOUT,
            )
        except asyncio.TimeoutError:
            log.warning("Второй заход за файлами для %s не уложился в срок", self.peer_id)
            return None
        if retry.is_error:
            log.warning("Второй заход за файлами для %s не удался", self.peer_id)
            return None
        return retry

    async def _collect(self, jobs: list[Job]) -> list[list[MessagePart]]:
        """Разбирает все собранные сообщения, деля один бюджет на вложения."""
        await self._refresh(jobs)
        budget = self._bot.media.new_budget()
        return [
            await self._bot.media.collect_parts(
                self.peer_id, job.message_id, job.message, budget=budget
            )
            for job in jobs
        ]

    async def _refresh(self, jobs: list[Job]) -> None:
        """Перечитывает сообщения через API перед разбором вложений.

        Событие Long Poll приходит в момент создания сообщения, а вложения ВК
        досоединяет к нему следом: из четырёх приложенных фотографий в событии
        лежала одна, и бот честно смотрел ровно её. Никакая формулировка в
        промпте это не чинит — остальных трёх он просто не видел. `getById`
        отдаёт сообщение таким, какое оно сейчас, со всеми вложениями.

        Свои поля события при этом сохраняются: то, чего в ответе API не
        оказалось (например, `reply_message`), берётся из исходного события.
        """
        ids = [job.message_id for job in jobs if job.message_id]
        if not ids:
            return
        try:
            fresh = await self._bot.vk.get_messages(ids)
        except Exception as exc:  # noqa: BLE001 — не смогли перечитать, идём с тем, что есть
            log.warning("Не удалось перечитать сообщения %s: %s", ids, exc)
            return

        by_id = {int(item.get("id", 0)): item for item in fresh}
        for job in jobs:
            actual = by_id.get(job.message_id)
            if not actual:
                continue
            before = len(job.message.get("attachments") or [])
            after = len(actual.get("attachments") or [])
            job.message = {**job.message, **actual}
            if before != after:
                log.info(
                    "Сообщение %s: в событии вложений %s, в API %s",
                    job.message_id,
                    before,
                    after,
                )


class _ProgressReporter:
    """Показывает ход работы одним сообщением, дописывая в него строки.

    Раньше каждый шаг уезжал отдельным сообщением, и один вопрос превращался в
    десяток уведомлений подряд — ответ терялся среди них. Теперь все шаги живут
    в одном сообщении, которое правится на месте, а ответ приходит следующим за
    ним: его видно.
    """

    def __init__(self, bot: "Bot", peer_id: int) -> None:
        self._bot = bot
        self._peer_id = peer_id
        self._lines: list[str] = []
        self._message_id: int | None = None
        # Сколько строк уже показано: по нему видно, нужна ли правка вообще.
        self._shown = 0
        self._last_at = 0.0

    async def report(self, note: str) -> None:
        if len(self._lines) >= PROGRESS_MAX_PER_TURN:
            return
        self._lines.append(note)
        # Слишком частые правки — тот же флуд, только в API. Строка при этом не
        # теряется: она уедет со следующей правкой или при finish().
        if time.monotonic() - self._last_at < PROGRESS_MIN_INTERVAL:
            return
        await self._flush()

    async def finish(self) -> None:
        """Дописывает шаги, не успевшие показаться до ответа."""
        await self._flush()

    def _render(self) -> str:
        """Строки одним сообщением; старые отбрасываются, если не влезают."""
        lines = list(self._lines)
        while len(lines) > 1 and sum(len(one) + 1 for one in lines) > MESSAGE_LIMIT:
            lines.pop(0)
        text = "\n".join(lines)
        if len(lines) < len(self._lines):
            text = "…\n" + text
        return text[:MESSAGE_LIMIT]

    async def _flush(self) -> None:
        if self._shown == len(self._lines):
            return
        self._last_at = time.monotonic()
        self._shown = len(self._lines)
        text = self._render()
        try:
            if self._message_id is None:
                self._message_id = await self._bot.vk.send_message(self._peer_id, text)
            else:
                await self._bot.vk.edit_message(self._peer_id, self._message_id, text)
        except Exception as exc:  # noqa: BLE001 — заметка о ходе не стоит сорванного ответа
            log.warning("Не удалось показать ход работы в %s: %s", self._peer_id, exc)


class Bot:
    def __init__(
        self,
        config: Config,
        vk: VkClient,
        media: MediaStore,
        sessions: SessionStore,
        shutdown: asyncio.Event | None = None,
        reports: ReportStore | None = None,
    ) -> None:
        self.config = config
        self.vk = vk
        self.media = media
        self.sessions = sessions
        self.reports = reports
        # Последний ход по собеседникам — его прикладывает к отчёту /bug.
        self.last_turn: dict[int, TurnTrace] = {}
        self.shutdown = shutdown or asyncio.Event()
        # True, если выключение запрошено командой /stop, а не сигналом ОС.
        self.killed = False
        self._workers: dict[int, PeerWorker] = {}
        # Когда был первый /stop, по собеседникам: второй в течение окна
        # подтверждает выключение. Именно по собеседникам — иначе «да» одного
        # человека засчиталось бы как ответ на вопрос, заданный другому.
        self._stop_asked_at: dict[int, float] = {}
        # Команды, которые уже выполняются: второй такой же запускать нельзя.
        self._running: set[str] = set()
        self._limits: dict[str, Any] = {}
        self._limits_at = 0.0
        # Самый высокий порог расхода, о котором уже предупреждали, по видам лимита.
        self._limit_marks: dict[str, int] = {}
        # Долгие команды не должны блокировать приём событий Long Poll.
        self._tasks: set[asyncio.Task[None]] = set()
        # id уже обработанных сообщений: Long Poll при переподключении может
        # повторить события, а дважды отвеченный вопрос — двойной расход подписки.
        self._seen: OrderedDict[int, None] = OrderedDict()

    def _is_duplicate(self, message_id: int) -> bool:
        if message_id <= 0:
            return False
        if message_id in self._seen:
            return True
        self._seen[message_id] = None
        while len(self._seen) > SEEN_MESSAGES_LIMIT:
            self._seen.popitem(last=False)
        return False

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)

    def _spawn_once(self, key: str, coro: Any) -> bool:
        """Как _spawn, но одновременно выполняется только одна такая команда.

        /limits поднимает рядом ещё один процесс Claude; два сразу — это пик
        под гигабайт на сервере, где столько всего памяти и рядом живёт чужой
        сервис. Второй запрос лучше отклонить, чем устроить общий OOM.
        """
        if key in self._running:
            coro.close()  # иначе Python отругается на невыполненную корутину
            return False
        self._running.add(key)

        async def guarded() -> None:
            try:
                await coro
            finally:
                self._running.discard(key)

        self._spawn(guarded())
        return True

    def _task_finished(self, task: asyncio.Task[None]) -> None:
        """Иначе исключение фоновой задачи пропадает совсем: Python сообщит о
        нём только при сборке мусора, и то в поток ошибок без контекста."""
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            log.error("Фоновая задача упала", exc_info=error)

    def remember_limits(self, limits: dict[str, Any]) -> list[str]:
        """Запоминает состояние лимитов и отдаёт предупреждения о новых порогах."""
        if not limits:
            return []
        self._limits = limits
        self._limits_at = time.monotonic()
        alerts, self._limit_marks = runner.threshold_alerts(
            self._limit_marks, limits, backend=self.config.agent_backend
        )
        return alerts

    # --- отправка --------------------------------------------------------

    async def reply(self, peer_id: int, text: str) -> None:
        chunks = formatting.prepare(text)
        for index, chunk in enumerate(chunks):
            # Пауза между частями: ВК срабатывает флуд-контролем на очередь
            # сообщений подряд и может отбить длинный ответ целиком.
            if index:
                await asyncio.sleep(CHUNK_PAUSE)
            await self.vk.send_message(peer_id, chunk)

    async def keep_typing(self, peer_id: int) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.vk.set_activity(peer_id)
            await asyncio.sleep(TYPING_INTERVAL)

    # --- приём -----------------------------------------------------------

    async def dispatch(self, update: dict[str, Any]) -> None:
        if update.get("type") != "message_new":
            return

        message = (update.get("object") or {}).get("message") or {}
        from_id = message.get("from_id")
        peer_id = message.get("peer_id")
        if not isinstance(from_id, int) or not isinstance(peer_id, int):
            return
        if from_id <= 0:
            # Сообщение от самого сообщества — эхо собственных ответов.
            return
        if peer_id >= CHAT_PEER_BASE:
            # Беседа. Бот личный: в общем чате он отвечал бы на каждую реплику
            # любого, кто попал в белый список, и жёг бы подписку.
            log.info("Игнорирую сообщение из беседы %s", peer_id)
            return
        if from_id not in self.config.allowed_user_ids:
            log.info("Игнорирую сообщение от %s (нет в ALLOWED_USER_IDS)", from_id)
            return

        message_id = int(message.get("id", 0))
        if self._is_duplicate(message_id):
            log.info("Повтор сообщения %s — пропускаю", message_id)
            return

        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            handled = await self._command(peer_id, text)
            if handled:
                return

        has_content = bool(
            text
            or message.get("attachments")
            or message.get("fwd_messages")
            or message.get("reply_message")
        )
        if not has_content:
            return
        # Обычный вопрос между двумя /stop снимает запрос подтверждения: иначе
        # «стоп» спустя минуту разговора неожиданно выключил бы бота.
        self._stop_asked_at.pop(peer_id, None)
        job = Job(message=message, message_id=message_id)

        worker = self._worker(peer_id)
        if not worker.submit(job):
            await self.reply(
                peer_id,
                f"Больше {QUEUE_LIMIT} вопросов в очередь не приму — сначала разберусь "
                "с этими. Прервать текущий: /cancel",
            )
            return
        # Сообщаем об ожидании только на первом отложенном вопросе: иначе на
        # каждое следующее сообщение прилетал бы одинаковый ответ.
        if worker.busy and worker.queued == 1:
            await self.reply(peer_id, "Занят предыдущим вопросом — отвечу на этот следом.")

    async def catch_up(self) -> None:
        """Дочитывает вопросы, пришедшие мимо Long Poll.

        Зовётся при старте и когда ВК сообщил, что события потеряны. Берёт
        входящие после последнего ответа бота в каждой разрешённой переписке
        и отдаёт их в dispatch как обычные события. Уже разобранное отсеет
        _is_duplicate, так что лишний вызов безопасен.
        """
        now = time.time()
        for peer_id in sorted(self.config.allowed_user_ids):
            try:
                history = await self.vk.get_history(peer_id, CATCH_UP_HISTORY)
            except Exception as exc:  # noqa: BLE001 — догон не повод ронять приём
                log.warning("Не удалось дочитать переписку %s: %s", peer_id, exc)
                continue
            missed: list[dict[str, Any]] = []
            for message in history:  # от новых к старым
                if message.get("out") or now - int(message.get("date", 0)) > CATCH_UP_MAX_AGE:
                    break
                missed.append(message)
            fresh = [m for m in missed if int(m.get("id", 0)) not in self._seen]
            if not fresh:
                continue
            log.warning("Дочитываю пропущенные сообщения от %s: %s", peer_id, len(fresh))
            for message in reversed(fresh):
                await self.dispatch({"type": "message_new", "object": {"message": message}})

    def record_errors(self, peer_id: int, errors: list[tuple[str, str]]) -> None:
        if self.reports is not None and errors:
            self.reports.record_errors(peer_id, errors)

    async def _bug(self, peer_id: int, text: str) -> None:
        if self.reports is None:
            await self.reply(peer_id, "Отчёты здесь не настроены.")
            return
        refusal = self.reports.bug_refusal(peer_id)
        if refusal:
            await self.reply(peer_id, refusal)
            return
        parts = text.split(maxsplit=1)
        comment = clip(parts[1], 4000) if len(parts) > 1 else ""
        path = await asyncio.to_thread(
            self.reports.save_bug, peer_id, comment, self.last_turn.get(peer_id)
        )
        if path is None:
            await self.reply(peer_id, "Не получилось сохранить отчёт, подробности в логе.")
        elif comment:
            await self.reply(peer_id, "Записал, вместе с технической записью последнего ответа.")
        else:
            await self.reply(
                peer_id,
                "Записал техническую запись последнего ответа. В следующий раз допиши после "
                "/bug, что не так: так быстрее разобраться.",
            )

    def _worker(self, peer_id: int) -> PeerWorker:
        worker = self._workers.get(peer_id)
        if worker is None:
            worker = PeerWorker(peer_id, self)
            worker.start()
            self._workers[peer_id] = worker
        return worker

    async def _command(self, peer_id: int, text: str) -> bool:
        match = _COMMAND.match(text.split(maxsplit=1)[0])
        if match is None:
            # Сообщение начинается со слэша, но командой не является: путь
            # /usr/bin/env, дробь, адрес. Такое должно уйти Claude как вопрос,
            # а не получить в ответ «не знаю команду».
            return False
        command = match.group(1).lower()

        # Любая команда, кроме повторного /stop, снимает запрос подтверждения.
        if command != "stop":
            self._stop_asked_at.pop(peer_id, None)

        if command in {"help", "start", "помощь"}:
            await self.reply(peer_id, HELP_TEXT)
            return True

        if command in {"new", "reset", "новый"}:
            worker = self._workers.get(peer_id)
            if worker is not None:
                worker.cancel_current()
            stored = self.sessions.get(peer_id)
            had = self.sessions.reset(peer_id)
            if stored is not None:
                # Забыть разговор и оставить его транскрипт на диске — верный
                # способ незаметно засорить сервер.
                self._spawn(
                    runner.forget_sessions(
                        self.config.workspace, [stored.session_id], backend=stored.backend
                    )
                )
            await self.reply(
                peer_id,
                "Контекст сброшен, начинаем заново." if had else "Контекста и так не было. Спрашивай.",
            )
            return True

        if command in {"bug", "баг"}:
            await self._bug(peer_id, text)
            return True

        if command in {"cancel", "отмена"}:
            worker = self._workers.get(peer_id)
            if worker is not None and worker.cancel_current():
                return True  # сообщение отправит сам воркер, поймав CancelledError
            await self.reply(peer_id, "Сейчас нечего прерывать.")
            return True

        if command in {"stop", "стоп"}:
            # Пока идёт ответ, «стоп» логичнее читать как «прекрати это»;
            # выключение имеет смысл только когда бот и так свободен.
            worker = self._workers.get(peer_id)
            if worker is not None and worker.cancel_current():
                return True  # сообщение отправит сам воркер, поймав CancelledError
            await self._stop(peer_id)
            return True

        if command in {"clear", "очистить"}:
            if not self._spawn_once("clear", self._clear(peer_id)):
                await self.reply(peer_id, "Уже чищу, подожди немного.")
            return True

        if command in {"limits", "лимиты"}:
            if not self._spawn_once("limits", self._limits_report(peer_id)):
                await self.reply(peer_id, "Уже узнаю лимиты, ответ будет через минуту.")
            return True

        if command in {"status", "статус"}:
            await self.reply(peer_id, self._status(peer_id))
            return True

        await self.reply(peer_id, f"Не знаю команду /{command}. Что умею — /help")
        return True

    async def _stop(self, peer_id: int) -> None:
        now = time.monotonic()
        asked_at = self._stop_asked_at.get(peer_id)
        confirmed = asked_at is not None and now - asked_at <= STOP_CONFIRM_WINDOW
        if not confirmed:
            self._stop_asked_at[peer_id] = now
            await self.reply(peer_id, STOP_CONFIRM_REPLY)
            return

        log.warning("Получена подтверждённая команда /stop — выключаюсь")
        with contextlib.suppress(Exception):
            await self.reply(peer_id, STOP_REPLY)
        self.killed = True
        self.shutdown.set()

    async def _clear(self, peer_id: int) -> None:
        await self.reply(peer_id, CLEAR_INTRO)

        for worker in self._workers.values():
            worker.cancel_current()

        forgotten = len(self.sessions.clear_all())
        # None — снести вообще все транскрипты в рабочей папке, включая те,
        # про которые state.json уже не помнит.
        transcripts = await runner.forget_sessions(
            self.config.workspace, None, backend=self.config.agent_backend
        )
        files = await asyncio.to_thread(self.media.purge_all)

        await self.reply(
            peer_id,
            "Готово, начинаем с нуля.\n"
            f"— разговоров забыто: {forgotten}\n"
            f"— транскриптов удалено: {transcripts}\n"
            f"— файлов удалено: {files}",
        )

    async def _limits_report(self, peer_id: int) -> None:
        fresh = self._limits and time.monotonic() - self._limits_at < 120
        backend = self.config.agent_backend

        if not fresh and any(worker.busy for worker in self._workers.values()):
            # Узнать лимиты можно только запуском подпроцесса агента, а второй
            # процесс рядом с работающим на сервере с гигабайтом памяти — риск OOM.
            if self._limits:
                await self.reply(
                    peer_id,
                    runner.describe_limits(self._limits, backend=backend)
                    + "\n\nЭто данные с прошлого ответа — сейчас я занят вопросом.",
                )
            else:
                await self.reply(peer_id, "Сейчас занят вопросом, спроси лимиты после ответа.")
            return

        if not fresh:
            with contextlib.suppress(Exception):
                await self.vk.set_activity(peer_id)
            try:
                limits = await runner.probe_rate_limits(
                    cwd=self.config.workspace, model=self.config.active_model, backend=backend
                )
            except Exception as exc:  # noqa: BLE001
                await self.reply(peer_id, f"Не смог узнать лимиты: {exc}")
                return
            self.remember_limits(limits)

        await self.reply(peer_id, runner.describe_limits(self._limits, backend=backend))

    def _status(self, peer_id: int) -> str:
        worker = self._workers.get(peer_id)
        stored = self.sessions.get(peer_id)
        lines = []
        if worker is not None and worker.busy and worker.busy_since is not None:
            lines.append(f"Работаю над вопросом уже {int(time.monotonic() - worker.busy_since)} с.")
        else:
            lines.append("Свободен, жду вопрос.")
        if worker is not None and worker.queued:
            lines.append(f"В очереди ещё сообщений: {worker.queued}.")
        if stored:
            age = stored.age_hours()
            line = f"Контекст: {stored.turns} ход(ов), последний {age:.0f} ч назад."
            if self.config.session_ttl_hours > 0:
                left = max(0.0, self.config.session_ttl_hours - age)
                line += f" Сам обнулится через {left / 24:.0f} дн."
            else:
                line += " Сам не обнуляется."
            lines.append(line)
        else:
            lines.append("Контекст пустой.")
        return "\n".join(lines)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        for worker in self._workers.values():
            await worker.close()


def _attached_files(messages: list[list[MessagePart]]) -> list[Path]:
    """Скачанные вложения всех собранных сообщений — в порядке промпта."""
    return [
        item.path
        for parts in messages
        for part in parts
        for item in part.attachments
        if item.path is not None
    ]


def _build_prompt(messages: list[list[MessagePart]], *, read_tool: str = "Read") -> str:
    """Один вопрос из всех собранных сообщений.

    Сообщений может быть несколько: переслав что-то с телефона, человек тут же
    дописывает комментарий, и ВК шлёт это отдельными сообщениями. Для агента это
    один вопрос, поэтому свой текст всех сообщений идёт подряд, а пересланное и
    записи со стены — блоками под ним.
    """
    own: list[str] = []
    blocks: list[str] = []
    files: list[str] = []
    notes: list[str] = []

    for parts in messages:
        for index, part in enumerate(parts):
            if index == 0:
                if part.text:
                    own.append(part.text)
            elif part.text or part.attachments:
                header = part.label or "Вложенное сообщение"
                blocks.append(f"{header}:\n{part.text}" if part.text else f"{header}: без текста")

            source = f" (из: {part.label.lower()})" if part.label else ""
            for item in part.attachments:
                if item.path is not None:
                    files.append(f"- {item.path}{source}")
                elif item.note:
                    notes.append(f"- {item.kind}: {item.note}{source}")

    out = ["\n".join(own) if own else "(сообщение без текста)"]
    out.extend(blocks)
    if files:
        # Число прописью в самом сообщении, а не просто список путей. Список
        # модель просматривает и берёт из него первый файл; счётчик, с которым
        # можно сверить число сделанных чтений, она отрабатывает. Это ровно та
        # ошибка, на которую жаловался человек: четыре фото приложено, ответ по
        # первому.
        if len(files) == 1:
            head = f"Приложенный файл (прочитай его инструментом {read_tool}):"
        else:
            head = (
                f"Приложено файлов: {len(files)}. Прочитай инструментом {read_tool} КАЖДЫЙ — "
                f"отдельным вызовом на каждый, все {len(files)} — и только потом отвечай. "
                "Ответ по части файлов неверен, даже если по ним всё понятно."
            )
        out.append(head + "\n" + "\n".join(files))
    if notes:
        out.append("Прочие вложения:\n" + "\n".join(notes))

    return "\n\n".join(out)


async def run() -> None:
    config = load_config()

    if config.kill_flag.exists():
        log.warning(
            "Бот выключен стоп-фразой (%s). Чтобы включить: ./deploy/deploy.sh start",
            config.kill_flag,
        )
        return

    log.info(
        "Запуск: группа %s, бэкенд %s (%s), разрешено пользователей: %s, рабочая папка %s",
        config.vk_group_id,
        config.agent_backend,
        config.active_model or "по умолчанию",
        len(config.allowed_user_ids),
        config.workspace,
    )

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=60)
    async with make_session(timeout) as http:
        vk = VkClient(http, config.vk_token, config.vk_group_id)
        media = MediaStore(
            http,
            config.media_dir,
            config.max_attachment_bytes,
            config.media_ttl_days,
            config.max_media_total_bytes,
        )
        sessions = SessionStore(config.state_file)

        stop = asyncio.Event()
        _install_signal_handlers(stop)
        tail = LogTail()
        logging.getLogger().addHandler(tail)
        reports = ReportStore(config.workspace / "reports", tail)
        bot = Bot(config, vk, media, sessions, shutdown=stop, reports=reports)

        media.purge_once()
        await _prune_sessions(bot)
        purge_task = asyncio.create_task(media.purge_loop(), name="media-purge")
        prune_task = asyncio.create_task(_prune_loop(bot), name="session-prune")

        poller = asyncio.create_task(_poll(bot, vk), name="longpoll")
        await stop.wait()

        log.info("Останавливаюсь...")
        for task in (poller, purge_task, prune_task):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await bot.close()

        if bot.killed:
            config.kill_flag.write_text(
                f"Выключен стоп-фразой {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n",
                encoding="utf-8",
            )
            log.warning("Записан %s — при следующем запуске бот сразу выйдет", config.kill_flag)


async def _prune_sessions(bot: Bot) -> None:
    """Выбрасывает разговоры, в которых давно молчат, вместе с транскриптами."""
    backend = bot.config.agent_backend
    stale = bot.sessions.prune(bot.config.session_ttl_hours)
    if stale:
        await runner.forget_sessions(bot.config.workspace, stale, backend=backend)
    # Плюс всё, что осталось на диске само по себе: транскрипты от /new,
    # от проверок настройки и от прежних запусков бота. Активные разговоры
    # передаём отдельно — их не трогаем, каким бы ни был возраст файла.
    await runner.forget_stale_sessions(
        bot.config.workspace,
        bot.config.session_ttl_hours,
        keep=set(bot.sessions.session_ids(backend=backend)),
        backend=backend,
    )


async def _prune_loop(bot: Bot, interval_seconds: int = 3600) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await _prune_sessions(bot)
        except Exception as exc:  # noqa: BLE001
            log.warning("Уборка разговоров не удалась: %s", exc)


async def _poll(bot: Bot, vk: VkClient) -> None:
    # Что пришло, пока бот перезапускался, Long Poll уже не отдаст.
    await bot.catch_up()
    async for update in iter_events(vk, on_gap=bot.catch_up):
        try:
            await bot.dispatch(update)
        except Exception:  # noqa: BLE001 — одно кривое событие не должно ронять цикл
            log.exception("Не смог обработать событие %s", update.get("type"))


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows: add_signal_handler не поддерживается, KeyboardInterrupt хватит.
            pass


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        asyncio.run(run())
    except ConfigError as exc:
        log.error("%s", exc)
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        log.info("Остановлено с клавиатуры")


if __name__ == "__main__":
    main()
