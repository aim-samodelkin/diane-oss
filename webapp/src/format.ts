/** Форма слова для числа: plural(3, "день", "дня", "дней") → «дня». Дробное — «дня». */
export function plural(n: number, one: string, few: string, many: string): string {
  if (!Number.isInteger(n)) return few;
  const d = n % 10;
  const dd = n % 100;
  if (d === 1 && dd !== 11) return one;
  if (d >= 2 && d <= 4 && (dd < 12 || dd > 14)) return few;
  return many;
}

/** «2,5»; целое — без дробной части. */
export function fmtNum(n: number): string {
  const r = Math.round(n * 10) / 10;
  return String(r).replace(".", ",");
}

// Даты по часовому поясу владельца (приходит из GET /me).

function parts(iso: string, tz: string): Record<string, string> {
  const fmt = new Intl.DateTimeFormat("ru-RU", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  return Object.fromEntries(fmt.formatToParts(new Date(iso)).map((p) => [p.type, p.value]));
}

/** «12.11»; другой год — «12.11.2025». */
export function fmtDate(iso: string, tz: string, now: Date = new Date()): string {
  const p = parts(iso, tz);
  const year = parts(now.toISOString(), tz).year;
  return p.year === year ? `${p.day}.${p.month}` : `${p.day}.${p.month}.${p.year}`;
}

/** «14:05» */
export function fmtTime(iso: string, tz: string): string {
  const p = parts(iso, tz);
  return `${p.hour}:${p.minute}`;
}

/** Сегодня в поясе владельца: «2026-11-14». */
export function todayIn(tz: string, now: Date = new Date()): string {
  const p = parts(now.toISOString(), tz);
  return `${p.year}-${p.month}-${p.day}`;
}

/** «сегодня в 14:05», «вчера», «3 дн. назад»; неделя и раньше — дата. */
export function fmtAgo(iso: string, tz: string, now: Date = new Date()): string {
  const n = days(todayIn(tz, new Date(iso)), todayIn(tz, now));
  if (n <= 0) return `сегодня в ${fmtTime(iso, tz)}`;
  if (n === 1) return "вчера";
  if (n < 7) return `${n} дн. назад`;
  return fmtDate(iso, tz, now);
}

export type DueGroup = "overdue" | "today" | "later" | "none" | "snoozed";

/** Группа пункта в утреннем разборе по сроку. Даты — «2026-11-14». Отложенный —
отдельно: владелец сам убрал его с глаз, в «Просрочено» ему не место. */
export function dueGroup(due: string | null, today: string, snoozed = false): DueGroup {
  if (snoozed) return "snoozed";
  if (due === null) return "none";
  if (due < today) return "overdue";
  return due === today ? "today" : "later";
}

function days(from: string, to: string): number {
  return Math.round((Date.parse(to) - Date.parse(from)) / 86_400_000);
}

/** Срок как в боте (`diane.items.due_phrase`): дата и подпись относительно сегодня. */
export function duePhrase(due: string, today: string | null): string {
  const [, m, d] = due.split("-");
  const text = `${d}.${m}`;
  if (today === null) return text;
  const n = days(today, due);
  if (n < 0) return `${text}, просрочен на ${-n} дн.`;
  if (n === 0) return `${text}, сегодня`;
  if (n === 1) return `${text}, завтра`;
  if (n < 7) return `${text}, через ${n} дн.`;
  return text;
}

/** Неделя сводки: «9–15 ноября»; через месяц — «27 октября – 2 ноября». Окно сводки —
семь суток до её запуска (воскресенье вечером), поэтому неделя — семь дней по дату конца
окна в поясе владельца, а не по началу окна: оно приходится на вечер прошлого воскресенья. */
export function fmtWeek(endIso: string, tz: string): string {
  const p = parts(endIso, tz);
  const end = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day));
  const start = end - 6 * 86_400_000;
  const dm = new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", day: "numeric", month: "long" });
  const d = new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", day: "numeric" });
  const sameMonth = new Date(start).getUTCMonth() === new Date(end).getUTCMonth();
  return sameMonth
    ? `${d.format(start)}–${dm.format(end)}`
    : `${dm.format(start)} – ${dm.format(end)}`;
}

/** «14 ноября, пятница» */
export function fmtDay(iso: string, tz: string): string {
  const d = new Date(iso);
  const day = new Intl.DateTimeFormat("ru-RU", { timeZone: tz, day: "numeric", month: "long" });
  const wd = new Intl.DateTimeFormat("ru-RU", { timeZone: tz, weekday: "long" });
  return `${day.format(d)}, ${wd.format(d)}`;
}
