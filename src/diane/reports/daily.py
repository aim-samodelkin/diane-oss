"""Итог дня по расписанию: пора ли, собрать, сохранить (окно сдвинуто), отправить.

Отправка — через Bot API (`BotNotifier.send_rich`). Не ушло — повтор с растущей паузой
(`RESEND_DELAYS`: 10 мин, 30 мин, 1 ч … 8 ч), в пределах суток. Последняя попытка не
удалась — `ResendResult.gave_up`, вызывающий открывает инцидент. В лог — id итога и
счётчики, без текстов.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.notify import RichNotifier
from diane.reports.build import BuiltReport, ReportDeps, ReportSource, build_report
from diane.reports.render import number_keyboard
from diane.reports.window import due_slot, window_start
from diane.storage.reports import StoredReport

log = logging.getLogger(__name__)

# пауза перед повтором после k-й неудачной попытки (k = 1, 2, …)
RESEND_DELAYS = tuple(timedelta(minutes=m) for m in (10, 30, 60, 120, 240, 480))
RESEND_ATTEMPTS = len(RESEND_DELAYS) + 1
RESEND_WITHIN = timedelta(hours=24)

StepResult = Literal["sent", "built_unsent", "skipped_empty"]


class ReportStore(ReportSource, Protocol):
    async def last_end(self, kind: str = "daily") -> datetime | None: ...

    async def save(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        text: str,
        item_ids: list[int],
        model: str | None,
        cost: Decimal,
    ) -> int: ...

    async def mark_sent(self, report_id: int, message_id: int | None) -> None: ...

    async def bump_attempt(self, report_id: int, now: datetime) -> None: ...

    async def unsent(self, since: datetime, max_attempts: int) -> list[StoredReport]: ...


@dataclass(frozen=True)
class ResendResult:
    sent: int = 0
    gave_up: int = 0  # итогов, у которых кончились попытки


@dataclass
class DailyJob:
    store: ReportStore
    build: ReportDeps
    notifier: RichNotifier
    settings: Settings


async def _deliver(job: DailyJob, report_id: int, built: BuiltReport, now: datetime) -> StepResult:
    """Отправка сохранённого итога. Сбой базы после отправки не бросаем: итог у владельца,
    а исключение выглядело бы как «итог не собран» (и повтор прислал бы его снова —
    редкий дубль лучше ложной тревоги)."""
    try:
        return await _deliver_once(job, report_id, built, now)
    except Exception as e:
        log.error("итог %s: сбой при отметке отправки, %s", report_id, type(e).__name__)
        return "built_unsent"


async def _deliver_once(
    job: DailyJob, report_id: int, built: BuiltReport, now: datetime
) -> StepResult:
    if built.empty and not job.settings.report_send_empty:
        await job.store.mark_sent(report_id, None)  # не слать и не повторять
        log.info("итог %s: пустой день, не отправляем", report_id)
        return "skipped_empty"
    message_id = await job.notifier.send_rich(built.rendered.text, built.rendered.keyboard)
    if message_id is None:
        await job.store.bump_attempt(report_id, now)
        log.warning("итог %s: не отправлен, повторим", report_id)
        return "built_unsent"
    await job.store.mark_sent(report_id, message_id)
    log.info(
        "итог %s отправлен: пунктов %d, эпизодов %d, $%s",
        report_id,
        len(built.rendered.item_ids),
        built.episodes,
        built.cost,
    )
    return "sent"


async def _build_and_send(
    job: DailyJob, start: datetime, end: datetime, now: datetime
) -> tuple[BuiltReport, StepResult]:
    built = await build_report("daily", start, end, job.build)
    r = built.rendered
    report_id = await job.store.save(
        "daily", start, end, r.text, r.item_ids, built.model, built.cost
    )
    return built, await _deliver(job, report_id, built, now)


async def report_step(job: DailyJob, now: datetime) -> StepResult | None:
    """Итог дня, если пришло его время. None — не пора или уже собран.

    Бросает только ошибки сборки и сохранения (до них итога нет): вызывающий пишет их в
    лог и в инцидент. Ошибки после сохранения — внутри, итог уйдёт повтором.
    """
    s = job.settings
    last = await job.store.last_end("daily")
    slot = due_slot(now, last, s.report_time, ZoneInfo(s.timezone))
    if slot is None:
        return None
    _, result = await _build_and_send(job, window_start(last, slot), slot, now)
    return result


def resend_due(attempts: int, last_attempt_at: datetime | None, now: datetime) -> bool:
    """Пора ли повторить: после k-й неудачи ждём RESEND_DELAYS[k-1]."""
    if attempts <= 0 or last_attempt_at is None:
        return True
    delay = RESEND_DELAYS[min(attempts, len(RESEND_DELAYS)) - 1]
    return now - last_attempt_at >= delay


async def resend_step(job: DailyJob, now: datetime) -> ResendResult:
    """Повторная отправка итогов, которые не ушли, с растущей паузой."""
    sent = gave_up = 0
    for rep in await job.store.unsent(now - RESEND_WITHIN, RESEND_ATTEMPTS):
        if not resend_due(rep.attempts, rep.last_attempt_at, now):
            continue
        message_id = await job.notifier.send_rich(
            rep.text, number_keyboard(rep.item_ids, job.settings.webapp_url)
        )
        if message_id is None:
            await job.store.bump_attempt(rep.id, now)
            log.warning("итог %s: повтор %d не удался", rep.id, rep.attempts + 1)
            if rep.attempts + 1 >= RESEND_ATTEMPTS:
                gave_up += 1
            continue
        await job.store.mark_sent(rep.id, message_id)
        sent += 1
        log.info("итог %s отправлен повторно", rep.id)
    return ResendResult(sent, gave_up)


async def send_now(job: DailyJob, now: datetime) -> BuiltReport:
    """Ручной итог (`python -m diane.worker report`): окно от прошлого итога до сейчас.

    Это настоящий итог дня: окно сдвигается, следующий в 21:00 начнётся отсюда.
    """
    last = await job.store.last_end("daily")
    built, _ = await _build_and_send(job, window_start(last, now), now, now)
    return built
