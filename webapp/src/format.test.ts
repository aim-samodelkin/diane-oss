import { expect, test } from "vitest";

import { dueGroup, duePhrase, fmtAgo, fmtDate, fmtTime, fmtWeek, todayIn } from "./format";

test("duePhrase matches bot", () => {
  const today = "2026-11-14";
  expect(duePhrase("2026-11-13", today)).toBe("13.11, просрочен на 1 дн.");
  expect(duePhrase("2026-11-14", today)).toBe("14.11, сегодня");
  expect(duePhrase("2026-11-15", today)).toBe("15.11, завтра");
  expect(duePhrase("2026-11-17", today)).toBe("17.11, через 3 дн.");
  expect(duePhrase("2026-11-24", today)).toBe("24.11");
  expect(duePhrase("2026-11-24", null)).toBe("24.11");
});

test("dates in Moscow time", () => {
  const iso = "2026-11-14T21:30:00+00:00"; // 00:30 15.11 по Москве
  expect(fmtDate(iso, "Europe/Moscow")).toBe("15.11");
  expect(fmtTime(iso, "Europe/Moscow")).toBe("00:30");
  expect(todayIn("Europe/Moscow", new Date(iso))).toBe("2026-11-15");
});

test("fmtDate adds year only for other years", () => {
  const now = new Date("2026-11-14T09:00:00Z");
  expect(fmtDate("2026-11-12T09:00:00Z", "Europe/Moscow", now)).toBe("12.11");
  expect(fmtDate("2025-12-31T09:00:00Z", "Europe/Moscow", now)).toBe("31.12.2025");
});

test("fmtAgo is relative to today in Moscow", () => {
  const now = new Date("2026-11-14T09:00:00Z"); // 12:00 по Москве
  const tz = "Europe/Moscow";
  expect(fmtAgo("2026-11-14T06:05:00Z", tz, now)).toBe("сегодня в 09:05");
  expect(fmtAgo("2026-11-13T20:00:00Z", tz, now)).toBe("вчера");
  expect(fmtAgo("2026-11-11T09:00:00Z", tz, now)).toBe("3 дн. назад");
  expect(fmtAgo("2026-11-01T09:00:00Z", tz, now)).toBe("01.11");
});

test("dueGroup splits by today", () => {
  expect(dueGroup("2026-11-13", "2026-11-14")).toBe("overdue");
  expect(dueGroup("2026-11-14", "2026-11-14")).toBe("today");
  expect(dueGroup("2026-11-15", "2026-11-14")).toBe("later");
  expect(dueGroup(null, "2026-11-14")).toBe("none");
  expect(dueGroup("2026-11-01", "2026-11-14", true)).toBe("snoozed");
});

test("fmtWeek counts seven days back from the end in Moscow", () => {
  // сводка в воскресенье 15.11 в 20:00 по Москве, окно — неделя до этого
  expect(fmtWeek("2026-11-15T17:00:00Z", "Europe/Moscow")).toBe("9–15 ноября");
  expect(fmtWeek("2026-11-01T17:00:00Z", "Europe/Moscow")).toBe("26 октября – 1 ноября");
});
