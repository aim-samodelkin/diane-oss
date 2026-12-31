"""Процесс worker: склейка сообщений в эпизоды и разбор эпизодов моделью.

    python -m diane.worker                         # цикл: tick раз в WORKER_INTERVAL
    python -m diane.worker build                   # одна склейка, печать счётчиков
    python -m diane.worker estimate                # оценка стоимости очереди (числа)
    python -m diane.worker analyze --budget USD    # разовый разбор с потолком трат
    python -m diane.worker stats                   # эпизоды, пункты, траты (числа)
    python -m diane.worker items --limit N         # открытые пункты С ТЕКСТАМИ, для владельца
    python -m diane.worker report                  # итог дня сейчас (окно сдвигается)
    python -m diane.worker people-stats            # пересчёт статистики людей (числа)
    python -m diane.worker weekly                  # недельная сводка сейчас
    python -m diane.worker memory --budget USD     # карточки людей и групп сейчас

Кроме склейки и разбора, тик возвращает отложенные пункты (срок «Отложить» вышел),
в REPORT_TIME отправляет итог дня владельцу через бота, раз в день (STATS_TIME) пересчитывает
статистику общения, в MEMORY_TIME обновляет карточки людей и групп (если разбор включён),
в WEEKLY_DAY и WEEKLY_TIME присылает недельную сводку по людям. Сразу после разбора
шлёт сигналы: свежие эпизоды важности 3 (лимит в день, тихие часы — `diane.signals`).

worker не ходит в Telegram. В лог идут id, счётчики, стоимость и тип ошибки: тексты
переписки и ответы модели — нет, `str(e)` и трейсбеки тоже (в них бывают параметры).
"""

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings, get_settings
from diane.db import create_engine, create_session_factory
from diane.llm.budget import budgeted_llm
from diane.llm.client import OpenRouterClient, make_client
from diane.llm.types import BudgetExceeded, ModelUnavailable
from diane.logs import install_redaction
from diane.notify import BotNotifier, RichNotifier
from diane.ops.health import (
    WORKER_TASK_KEYS,
    OpsStore,
    TaskAlarm,
    Watch,
    beat_loop,
    monitor_step,
    watches_for,
)
from diane.people.jobs import (
    PeopleStore,
    WeeklyJob,
    memory_step,
    recompute_stats,
    send_weekly,
    stats_step,
    weekly_step,
)
from diane.people.memory import update_cards
from diane.people.weekly import TEMPLATE_FILE as WEEKLY_TEMPLATE_FILE
from diane.people.weekly import load_weekly_template
from diane.processing.analyze import PROMPT_FILE, AnalyzeDeps, Outcome, analyze_episode
from diane.processing.cards import refresh_cards
from diane.processing.episodes import EpisodeConfig, build_episodes
from diane.processing.schema import EpisodeAnalysis, strict_schema
from diane.reports.build import ReportDeps
from diane.reports.daily import DailyJob, report_step, resend_step, send_now
from diane.reports.template import TEMPLATE_FILE, load_template
from diane.signals.job import SignalJob, signals_step
from diane.signals.render import render_signal
from diane.storage.processing import ProcessingRepo
from diane.storage.stores import Stores, open_stores

log = logging.getLogger("diane.worker")

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], datetime]
RepoFactory = Callable[[Settings], AbstractAsyncContextManager[ProcessingRepo]]
ClientFactory = Callable[[Settings], OpenRouterClient | None]
StoresFactory = Callable[[Settings], AbstractAsyncContextManager[Stores]]
NotifierFactory = Callable[[Settings], BotNotifier | None]

# Оценка стоимости: символов на токен и токенов ответа на эпизод. Постоянная часть запроса
# (системный промпт и схема) считается по настоящим файлам — см. `fixed_prompt_tokens`.
CHARS_PER_TOKEN = Decimal("2.5")
OUT_TOKENS_PER_EPISODE = 400
# Столько эпизодов подряд с одной и той же 4xx — сбой конфига модели (опечатка в
# LLM_MODEL_ANALYSIS даёт 400/404 на каждый эпизод), а не вина эпизодов.
SAME_4XX_STOP = 3
_MILLION = Decimal(1_000_000)
RESTART_PAUSE = 60.0
UNAVAILABLE_LOG_EVERY = timedelta(minutes=30)
REPORT_RETRY = timedelta(minutes=10)
JOB_RETRY = timedelta(minutes=10)


class SnoozeWaker(Protocol):
    async def wake_snoozed(self, now: datetime) -> int: ...


@dataclass
class WorkerDeps(AnalyzeDeps):
    """Зависимости worker: то же, что у разбора, но репозиторий — полный (склейка, очередь).

    `items` — вернуть отложенные пункты, `daily` — итог дня, `ops` и `alerts` — heartbeat
    и оповещения владельцу, `people` — статистика людей и карточки, `weekly` — недельная
    сводка, `signals` — сигналы днём. None — шаг не выполняется.
    """

    repo: ProcessingRepo
    items: SnoozeWaker | None = None
    daily: DailyJob | None = None
    ops: OpsStore | None = None
    # бот для оповещений о сбоях (не путать со `Stores.alerts` — таблицей сигналов)
    alerts: RichNotifier | None = None
    watches: list[Watch] = field(default_factory=list)
    started_at: datetime | None = None
    people: PeopleStore | None = None
    weekly: WeeklyJob | None = None
    signals: SignalJob | None = None


@dataclass
class TickState:
    """Что помнит цикл между тиками: в какой день уже написали «бюджет кончился»."""

    budget_logged_on: date | None = field(default=None)
    unavailable_logged_at: datetime | None = field(default=None)
    unavailable_kind: str = ""
    # сбой итога дня: следующая попытка не раньше (каждая попытка может звать модель)
    report_retry_at: datetime | None = field(default=None)
    tick_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("worker_tick_failed", 3))
    report_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("daily_report_failed"))
    unsent_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("daily_report_unsent"))
    stats_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("people_stats_failed"))
    weekly_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("weekly_failed"))
    memory_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("memory_failed"))
    signals_alarm: TaskAlarm = field(default_factory=lambda: TaskAlarm("signals_failed", 3))
    # сбой задачи этапа 5 (ключ job_runs): следующая попытка не раньше
    job_retry_at: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class Estimate:
    episodes: int
    chars: int
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal


def _now() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def open_repo(settings: Settings) -> AsyncIterator[ProcessingRepo]:
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        yield ProcessingRepo(create_session_factory(engine))
    finally:
        await engine.dispose()


def make_notifier(settings: Settings) -> BotNotifier | None:
    """Бот для итога и оповещений. Нет токена или OWNER_TELEGRAM_ID — None."""
    token = settings.telegram_bot_token
    if token is None or not token.get_secret_value() or settings.owner_telegram_id is None:
        return None
    return BotNotifier(token.get_secret_value(), settings.owner_telegram_id)


def _deps(
    settings: Settings,
    repo: ProcessingRepo,
    client: OpenRouterClient | None,
    clock: Clock,
    run_cap: Decimal | None = None,
) -> WorkerDeps:
    llm = budgeted_llm(settings, repo, client, clock, run_cap)
    return WorkerDeps(repo=repo, llm=llm, settings=settings, clock=clock)


def _is_4xx(kind: str) -> bool:
    return kind.startswith("http_4") and len(kind) == 8


async def analyze_queue(
    deps: WorkerDeps, limit: int, concurrency: int, state: "TickState | None" = None
) -> dict[str, int]:
    """Разбирает пачку из очереди, до `concurrency` эпизодов сразу.

    Порядок и состав пачки — `ProcessingRepo.analysis_queue`: не больше одного эпизода
    на чат, так что очередь чата идёт по эпизоду за тик.

    Первый `BudgetExceeded` останавливает старт новых эпизодов; начатые доделываются, так
    что перерасход не больше стоимости уже идущих вызовов. Итог: счётчики
    analyzed / skipped / failed / changed, budget (1, если остановил бюджет) и unavailable
    (1, если модель недоступна: ключ, деньги, лимит, сеть, 5xx, или `SAME_4XX_STOP`
    эпизодов подряд упали с одной и той же 4xx; эпизоды остаются в очереди).
    """
    s = deps.settings
    items_since = deps.clock() - timedelta(days=s.analysis_items_max_age_days)
    ids = await deps.repo.analysis_queue(limit, s.analysis_max_attempts, items_since)
    counts = {
        "analyzed": 0,
        "skipped": 0,
        "failed": 0,
        "changed": 0,
        "budget": 0,
        "unavailable": 0,
    }
    sem = asyncio.Semaphore(concurrency)
    stop = asyncio.Event()
    streak_kind: str | None = None  # одна и та же 4xx у эпизодов, закончившихся подряд
    streak = 0

    def unavailable(kind: str) -> None:
        stop.set()
        counts["unavailable"] = 1
        if state is not None:
            state.unavailable_kind = kind

    def track(outcome: Outcome) -> None:
        nonlocal streak_kind, streak
        if outcome == "skipped":
            return  # модель не вызывали: о конфиге модели ничего не знаем
        kind = outcome.error_kind if outcome == "failed" else None
        if kind is None or not _is_4xx(kind):
            streak_kind, streak = None, 0
            return
        streak = streak + 1 if kind == streak_kind else 1
        streak_kind = kind
        if streak >= SAME_4XX_STOP:
            unavailable(kind)

    async def one(episode_id: int) -> None:
        async with sem:
            if stop.is_set():
                return
            try:
                outcome = await analyze_episode(episode_id, deps)
            except BudgetExceeded:
                stop.set()
                counts["budget"] = 1
                return
            except ModelUnavailable as e:
                unavailable(e.kind)
                return
            except Exception as e:
                log.error("эпизод %s: сбой разбора, %s", episode_id, type(e).__name__)
                outcome = Outcome("failed")
                try:
                    # иначе эпизод вечно в очереди и каждый тик снова платит за вызов
                    await deps.repo.mark_episode(episode_id, "failed", attempt=True)
                except Exception as e2:
                    log.error("эпизод %s: не записали сбой, %s", episode_id, type(e2).__name__)
            counts[outcome] += 1
            track(outcome)

    await asyncio.gather(*(one(i) for i in ids))
    return counts


async def analyze_until(deps: WorkerDeps, limit: int, concurrency: int) -> dict[str, int]:
    """Разовый разбор: пачки `analyze_queue` подряд, пока не разобрано `limit` эпизодов.

    В пачке не больше одного эпизода на чат, поэтому одной пачки мало. Останавливается
    на лимите, на бюджете, на недоступной модели или когда очередь пуста. Итог — суммы.
    """
    total = dict.fromkeys(("analyzed", "skipped", "failed", "changed", "budget", "unavailable"), 0)
    left = limit
    while left > 0:
        counts = await analyze_queue(deps, left, concurrency)
        for k, v in counts.items():
            total[k] += v
        done = counts["analyzed"] + counts["skipped"] + counts["failed"] + counts["changed"]
        if counts["budget"] or counts["unavailable"] or done == 0:
            break
        left -= done
    return total


async def tick(
    deps: WorkerDeps, cfg: EpisodeConfig, settings: Settings, state: TickState | None = None
) -> None:
    """Один проход: склейка, разбор (если включён), сигналы, отложенные пункты, итог дня.

    Не бросает исключений: ошибка шага пишется в лог и не мешает остальным шагам.
    """
    state = state if state is not None else TickState()
    processed = await _process(deps, cfg, settings, state)
    await _signal_step(deps, state)
    await _daily_steps(deps, state)
    await people_steps(deps, state)
    await _ops_steps(deps, state, processed, settings)


async def _ops_steps(
    deps: WorkerDeps, state: TickState, processed: str | None, settings: Settings
) -> None:
    """heartbeat worker, инцидент «тики с ошибкой», присмотр за reader, ботом и бэкапом."""
    if deps.ops is None:
        return
    now = deps.clock()
    try:
        await deps.ops.beat("worker", now)
        if processed is None:
            await state.tick_alarm.ok(deps.ops, now)
        else:
            await state.tick_alarm.failed(deps.ops, now, processed)
        if deps.alerts is not None:
            await monitor_step(
                deps.ops,
                deps.alerts,
                deps.watches,
                now,
                ZoneInfo(settings.timezone),
                task_keys=WORKER_TASK_KEYS,
                started_at=deps.started_at,
            )
    except Exception as e:
        log.error("heartbeat и оповещения: %s", type(e).__name__)


async def _signal_step(deps: WorkerDeps, state: TickState) -> None:
    """Сигналы по свежим важным эпизодам. Сбой 3 тика подряд — инцидент."""
    if deps.signals is None:
        return
    now = deps.clock()
    try:
        counts = await signals_step(deps.signals, now)
    except Exception as e:
        kind = type(e).__name__
        log.error("сигналы: %s", kind)
        await _alarm(deps, state.signals_alarm, now, kind)
        return
    await _alarm(deps, state.signals_alarm, now, None)
    # held повторяется каждый тик всю ночь — в лог только когда что-то изменилось
    if any(v for k, v in counts.items() if k != "held"):
        log.info("сигналы: %s", " ".join(f"{k}={v}" for k, v in counts.items() if v))


async def _daily_steps(deps: WorkerDeps, state: TickState) -> None:
    now = deps.clock()
    if deps.items is not None:
        try:
            woke = await deps.items.wake_snoozed(now)
            if woke:
                log.info("отложенные пункты вернулись: %d", woke)
        except Exception as e:
            log.error("отложенные пункты: %s", type(e).__name__)
    if deps.daily is None:
        return
    if state.report_retry_at is None or now >= state.report_retry_at:
        try:
            result = await report_step(deps.daily, now)
        except Exception as e:
            kind = type(e).__name__
            log.error("итог дня не собран: %s", kind)
            state.report_retry_at = now + REPORT_RETRY
            await _alarm(deps, state.report_alarm, now, kind)
        else:
            # не бросил — итог за слот собран сейчас или раньше
            state.report_retry_at = None
            await _alarm(deps, state.report_alarm, now, None)
            if result == "sent":
                await _alarm(deps, state.unsent_alarm, now, None)
    try:
        resent = await resend_step(deps.daily, now)
    except Exception as e:
        log.error("повтор итога: %s", type(e).__name__)
        return
    if resent.gave_up:
        await _alarm(deps, state.unsent_alarm, now, "telegram")
    elif resent.sent:
        await _alarm(deps, state.unsent_alarm, now, None)


async def people_steps(deps: WorkerDeps, state: TickState) -> None:
    """Пересчёт статистики людей, карточки (если разбор включён) и недельная сводка.

    Сбой шага — инцидент и повтор не раньше чем через `JOB_RETRY`.
    """
    if deps.people is not None:
        people = deps.people
        await _job(
            deps,
            state,
            "stats",
            state.stats_alarm,
            lambda now: stats_step(people, deps.settings, now),
        )
        if deps.settings.analysis_enabled:
            llm, settings = deps.llm, deps.settings
            await _job(
                deps,
                state,
                "memory",
                state.memory_alarm,
                lambda now: memory_step(people, llm, settings, now),
            )
    if deps.weekly is not None:
        weekly = deps.weekly
        await _job(deps, state, "weekly", state.weekly_alarm, lambda now: weekly_step(weekly, now))


async def _job(
    deps: WorkerDeps,
    state: TickState,
    name: str,
    alarm: TaskAlarm,
    step: Callable[[datetime], Awaitable[object]],
) -> None:
    now = deps.clock()
    retry = state.job_retry_at.get(name)
    if retry is not None and now < retry:
        return
    try:
        await step(now)
    except Exception as e:
        kind = type(e).__name__
        log.error("задача %s не выполнена: %s", name, kind)
        state.job_retry_at[name] = now + JOB_RETRY
        await _alarm(deps, alarm, now, kind)
        return
    state.job_retry_at.pop(name, None)
    await _alarm(deps, alarm, now, None)


async def _alarm(deps: WorkerDeps, alarm: TaskAlarm, now: datetime, error: str | None) -> None:
    """Сбой (`error`) или успех задачи — в инцидент. Ошибка базы здесь — только в лог."""
    if deps.ops is None:
        return
    try:
        if error is None:
            await alarm.ok(deps.ops, now)
        else:
            await alarm.failed(deps.ops, now, error)
    except Exception as e:
        log.error("инцидент %s: %s", alarm.key, type(e).__name__)


async def _process(
    deps: WorkerDeps, cfg: EpisodeConfig, settings: Settings, state: TickState | None
) -> str | None:
    """Склейка и разбор. Возвращает тип ошибки или None, если прошло без ошибок."""
    try:
        stats = await build_episodes(deps.repo, cfg, deps.clock())
        if stats.created or stats.extended or stats.closed:
            log.info(
                "склейка: создано %d, дополнено %d, закрыто %d",
                stats.created,
                stats.extended,
                stats.closed,
            )
        if not settings.analysis_enabled:
            return None
        counts = await analyze_queue(
            deps, settings.analysis_batch, settings.analysis_concurrency, state
        )
        if counts["analyzed"] or counts["skipped"] or counts["failed"]:
            log.info(
                "разбор: разобрано %d, пропущено %d, не удалось %d",
                counts["analyzed"],
                counts["skipped"],
                counts["failed"],
            )
        if counts["unavailable"] and state is not None:
            now = deps.clock()
            last = state.unavailable_logged_at
            if last is None or now - last >= UNAVAILABLE_LOG_EVERY:
                state.unavailable_logged_at = now
                log.warning("модель недоступна: %s", state.unavailable_kind)
        if counts["budget"] and state is not None:
            today = deps.clock().astimezone(ZoneInfo(settings.timezone)).date()
            if state.budget_logged_on != today:
                state.budget_logged_on = today
                log.warning("бюджет на модель исчерпан, разбор продолжится, когда он освободится")
    except Exception as e:
        log.error("тик не удался: %s", type(e).__name__)
        return type(e).__name__
    return None


def fixed_prompt_tokens(settings: Settings) -> int:
    """Входные токены, которые платим в каждом эпизоде: системный промпт и строгая схема."""
    prompt = (settings.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8")
    schema = json.dumps(strict_schema(EpisodeAnalysis), ensure_ascii=False)
    return int(Decimal(len(prompt) + len(schema)) / CHARS_PER_TOKEN)


async def estimate(repo: ProcessingRepo, settings: Settings) -> Estimate:
    count, chars = await repo.queue_totals(settings.analysis_max_attempts)
    tokens_in = int(Decimal(chars) / CHARS_PER_TOKEN) + fixed_prompt_tokens(settings) * count
    tokens_out = OUT_TOKENS_PER_EPISODE * count
    cost = (
        Decimal(tokens_in) * settings.llm_price_in_per_m
        + Decimal(tokens_out) * settings.llm_price_out_per_m
    ) / _MILLION
    return Estimate(count, chars, tokens_in, tokens_out, cost)


def _daily_job(
    settings: Settings, stores: Stores, deps: WorkerDeps, notifier: BotNotifier
) -> DailyJob:
    template = load_template(settings.prompts_dir / TEMPLATE_FILE)
    build = ReportDeps(stores.reports, deps.llm, settings, template)
    return DailyJob(store=stores.reports, build=build, notifier=notifier, settings=settings)


def _weekly_job(settings: Settings, stores: Stores, notifier: BotNotifier) -> WeeklyJob:
    template = load_weekly_template(settings.prompts_dir / WEEKLY_TEMPLATE_FILE)
    return WeeklyJob(stores.people, stores.reports, notifier, settings, template)


async def _card_loop(stores: Stores, deps: WorkerDeps) -> None:
    if (
        stores.cards is None
        or not deps.settings.analysis_enabled
        or not deps.settings.item_card_batch
    ):
        return
    while True:
        try:
            count = await refresh_cards(stores.cards, deps.llm, deps.settings, deps.clock())
            if count:
                log.info("Обновлено пояснений к делам: %s", count)
        except Exception as exc:
            log.warning("Пояснения к делам: %s", type(exc).__name__)
        await asyncio.sleep(deps.settings.worker_interval)


async def serve(
    settings: Settings,
    stores: Stores,
    *,
    clock: Clock = _now,
    sleep: Sleep = asyncio.sleep,
    client_factory: ClientFactory = make_client,
    notifier_factory: Callable[[Settings], BotNotifier | None] = make_notifier,
) -> None:
    """Цикл worker: tick раз в `worker_interval`. Выходит только по отмене."""
    cfg = EpisodeConfig.from_settings(settings)
    # клиент модели нужен и разбору, и «Главному» в итоге дня
    client = client_factory(settings)
    effective = settings
    if settings.analysis_enabled and client is None:
        log.error("разбор включён, но нет OPENROUTER_API_KEY: только склейка эпизодов")
        effective = settings.model_copy(update={"analysis_enabled": False})
    deps = _deps(effective, stores.processing, client, clock)
    deps.items = stores.items
    deps.ops = stores.ops
    deps.people = stores.people
    deps.watches = watches_for("worker", settings)
    deps.started_at = clock()
    notifier = notifier_factory(settings)
    if notifier is None:
        log.warning(
            "нет TELEGRAM_BOT_TOKEN или OWNER_TELEGRAM_ID: итог дня и оповещения не отправляются"
        )
    else:
        deps.daily = _daily_job(effective, stores, deps, notifier)
        deps.weekly = _weekly_job(effective, stores, notifier)
        deps.alerts = notifier
        if stores.alerts is not None:
            tz, url = ZoneInfo(settings.timezone), settings.webapp_url
            deps.signals = SignalJob(
                stores.alerts, notifier, settings, lambda v, now: render_signal(v, tz, now, url)
            )
    state = TickState(tick_alarm=TaskAlarm("worker_tick_failed", settings.tick_fail_alert))
    log.info("worker запущен, разбор %s", "включён" if effective.analysis_enabled else "выключен")
    # heartbeat — отдельной задачей: долгий тик (медленная модель) не выглядит простоем
    beats = asyncio.create_task(beat_loop(stores.ops, "worker", settings.health_beat_seconds))
    cards = asyncio.create_task(_card_loop(stores, deps))
    try:
        while True:
            await tick(deps, cfg, effective, state)
            await sleep(settings.worker_interval)
    finally:
        beats.cancel()
        cards.cancel()
        await asyncio.gather(cards, return_exceptions=True)
        if client is not None:
            await client.aclose()
        if notifier is not None:
            await notifier.aclose()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m diane.worker")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("build", help="склеить сообщения в эпизоды")
    sub.add_parser("estimate", help="оценить стоимость очереди")
    sub.add_parser("stats", help="эпизоды, пункты, траты")
    a = sub.add_parser("analyze", help="разовый разбор очереди с потолком трат")
    a.add_argument("--budget", help="потолок трат за запуск, USD (обязателен)")
    a.add_argument("--limit", type=int, help="сколько эпизодов взять")
    a.add_argument("--concurrency", type=int, help="сколько эпизодов разбирать сразу")
    i = sub.add_parser("items", help="открытые пункты с текстами (для владельца)")
    i.add_argument("--limit", type=int, default=30)
    sub.add_parser("report", help="собрать и отправить итог дня сейчас")
    sub.add_parser("people-stats", help="пересчитать статистику людей сейчас")
    sub.add_parser("weekly", help="собрать и отправить недельную сводку сейчас")
    m = sub.add_parser("memory", help="обновить карточки людей и групп сейчас")
    m.add_argument("--budget", help="потолок трат за запуск, USD (обязателен)")
    return p


async def _spent(repo: ProcessingRepo, settings: Settings, clock: Clock) -> tuple[Decimal, Decimal]:
    tz = ZoneInfo(settings.timezone)
    local = clock().astimezone(tz)
    day = datetime.combine(local.date(), time(), tzinfo=tz)
    month = datetime.combine(local.date().replace(day=1), time(), tzinfo=tz)
    return await repo.spent_since(day), await repo.spent_since(month)


async def _cmd_analyze(
    ns: argparse.Namespace,
    settings: Settings,
    repo: ProcessingRepo,
    clock: Clock,
    client_factory: ClientFactory,
) -> int:
    limit = ns.limit if ns.limit is not None else settings.analysis_batch
    concurrency = ns.concurrency if ns.concurrency is not None else settings.analysis_concurrency
    if limit < 1 or not 1 <= concurrency <= 8:
        print("--limit от 1, --concurrency от 1 до 8", file=sys.stderr)
        return 2
    client = client_factory(settings)
    if client is None:
        print("нужен OPENROUTER_API_KEY", file=sys.stderr)
        return 1
    try:
        deps = _deps(settings, repo, client, clock, run_cap=Decimal(ns.budget))
        counts = await analyze_until(deps, limit, concurrency)
    finally:
        await client.aclose()
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


async def _cmd_report(
    settings: Settings,
    stores: Stores,
    clock: Clock,
    client_factory: ClientFactory,
    notifier_factory: NotifierFactory,
) -> int:
    notifier = notifier_factory(settings)
    if notifier is None:
        print("нужны TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_ID", file=sys.stderr)
        return 1
    client = client_factory(settings)
    try:
        deps = _deps(settings, stores.processing, client, clock)
        built = await send_now(_daily_job(settings, stores, deps, notifier), clock())
    finally:
        if client is not None:
            await client.aclose()
        await notifier.aclose()
    print(
        f"items={len(built.rendered.item_ids)} episodes={built.episodes} "
        f"empty={int(built.empty)} cost_usd={built.cost:.4f}"
    )
    return 0


def _budget_arg(ns: argparse.Namespace) -> Decimal | None:
    try:
        cap = Decimal(ns.budget) if ns.budget is not None else None
    except InvalidOperation:
        return None
    return cap if cap is not None and cap.is_finite() and cap > 0 else None


async def _cmd_memory(
    ns: argparse.Namespace,
    settings: Settings,
    stores_factory: StoresFactory,
    clock: Clock,
    client_factory: ClientFactory,
) -> int:
    """Карточки сейчас, с потолком трат. Слот расписания не сдвигается."""
    client = client_factory(settings)
    if client is None:
        print("нужен OPENROUTER_API_KEY", file=sys.stderr)
        return 1
    try:
        async with stores_factory(settings) as stores:
            deps = _deps(settings, stores.processing, client, clock, run_cap=_budget_arg(ns))
            counts = await update_cards(stores.people, deps.llm, settings, clock())
    finally:
        await client.aclose()
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


async def _cmd_weekly(
    settings: Settings,
    stores_factory: StoresFactory,
    clock: Clock,
    notifier_factory: NotifierFactory,
) -> int:
    """Сводка сейчас. Слот воскресенья не сдвигается: сводка придёт и по расписанию."""
    notifier = notifier_factory(settings)
    if notifier is None:
        print("нужны TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_ID", file=sys.stderr)
        return 1
    try:
        async with stores_factory(settings) as stores:
            r = await send_weekly(_weekly_job(settings, stores, notifier), clock())
    finally:
        await notifier.aclose()
    print(f"sent={int(r.sent)} stale={r.stale} dropped={r.dropped} unanswered={r.unanswered}")
    return 0


async def _command(
    ns: argparse.Namespace,
    settings: Settings,
    repo: ProcessingRepo,
    clock: Clock,
    client_factory: ClientFactory,
) -> int:
    match ns.command:
        case "build":
            stats = await build_episodes(repo, EpisodeConfig.from_settings(settings), clock())
            print(f"created={stats.created} extended={stats.extended} closed={stats.closed}")
        case "estimate":
            est = await estimate(repo, settings)
            print(
                f"episodes={est.episodes} chars={est.chars} tokens_in={est.tokens_in} "
                f"tokens_out={est.tokens_out} cost_usd={est.cost_usd:.4f}"
            )
        case "stats":
            stats_ = await repo.stats()
            for name, counts in stats_.items():
                print(f"{name}: " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
            today, month = await _spent(repo, settings, clock)
            print(f"spent_today_usd: {today:.4f}")
            print(f"spent_month_usd: {month:.4f}")
        case "items":
            # С текстами: для владельца в его терминале. Агенты эту команду не запускают.
            for item in await repo.open_items(ns.limit):
                due = item.due_date.isoformat() if item.due_date else "-"
                print(f"{item.id}\t{item.type}\t{due}\t{item.text}")
        case "analyze":
            return await _cmd_analyze(ns, settings, repo, clock, client_factory)
    return 0


async def run(
    argv: list[str],
    settings: Settings,
    *,
    repo_factory: RepoFactory = open_repo,
    stores_factory: StoresFactory = open_stores,
    clock: Clock = _now,
    client_factory: ClientFactory = make_client,
    notifier_factory: NotifierFactory = make_notifier,
    sleep: Sleep = asyncio.sleep,
) -> int:
    try:
        ns = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2
    if ns.command == "memory" and _budget_arg(ns) is None:
        print("нужен --budget USD, число больше нуля", file=sys.stderr)
        return 2
    if ns.command == "analyze":
        if settings.analysis_enabled:
            # цикл worker уже разбирает очередь; второй прогон заплатил бы дважды
            print(
                "разбор уже включён в worker (ANALYSIS_ENABLED=true) — разовый прогон не нужен",
                file=sys.stderr,
            )
            return 2
        # Без потолка трат разовый разбор не запускаем.
        try:
            cap = Decimal(ns.budget) if ns.budget is not None else None
        except InvalidOperation:
            cap = None
        if cap is None or not cap.is_finite() or cap <= 0:
            print("нужен --budget USD, число больше нуля", file=sys.stderr)
            return 2
    try:
        if ns.command is None:
            async with stores_factory(settings) as stores:
                await serve(settings, stores, clock=clock, client_factory=client_factory)
            return 0
        if ns.command == "report":
            async with stores_factory(settings) as stores:
                return await _cmd_report(settings, stores, clock, client_factory, notifier_factory)
        if ns.command == "people-stats":
            async with stores_factory(settings) as stores:
                people, important = await recompute_stats(stores.people, settings, clock())
            print(f"people={people} important={important}")
            return 0
        if ns.command == "weekly":
            return await _cmd_weekly(settings, stores_factory, clock, notifier_factory)
        if ns.command == "memory":
            return await _cmd_memory(ns, settings, stores_factory, clock, client_factory)
        async with repo_factory(settings) as repo:
            return await _command(ns, settings, repo, clock, client_factory)
    except Exception as e:
        # В тексте ошибок базы бывают параметры запроса, то есть тексты сообщений.
        log.error("команда не выполнена: %s", type(e).__name__)
        if ns.command is None:
            # без паузы docker перезапускал бы процесс каждую секунду
            await sleep(RESTART_PAUSE)
        return 1


def setup_logging(settings: Settings) -> None:
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    install_redaction()
    # В адресе и заголовках httpx бывает ключ — выше WARNING не поднимаем.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> int:
    settings = get_settings()
    setup_logging(settings)
    return asyncio.run(run(sys.argv[1:], settings))


if __name__ == "__main__":
    sys.exit(main())
