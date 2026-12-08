import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";

import { WeeklyChart } from "../components/WeeklyChart";
import { item, mockApi, renderScreen, telegram } from "../test/helpers";
import type { Person, PersonStats } from "../types";
import { PeopleScreen } from "./PeopleScreen";
import { PersonScreen } from "./PersonScreen";

beforeEach(() => {
  telegram();
});

const person: Person = {
  id: 10,
  name: "Иван Петров",
  username: "ivan",
  label: "important",
  chat_id: 10,
  messages_30d: 21,
  last_contact: "2026-11-13T10:00:00+00:00",
  open_items: 1,
  important: true,
};

const stats: PersonStats = {
  msgs_7d: 5,
  msgs_30d: 42,
  msgs_prev90: 90,
  msgs_365d: 300,
  out_365d: 150,
  dialogs_365d: 60,
  median_gap_days: 2.5,
  started_by_me: 0.4,
  last_contact_at: "2026-11-13T10:00:00+00:00",
  last_incoming_at: "2026-11-13T10:00:00+00:00",
  last_outgoing_at: "2026-11-12T10:00:00+00:00",
  last_from_them: true,
};

test("WeeklyChart bar heights proportional", () => {
  const { container } = render(
    <WeeklyChart
      name="Иван"
      weeks={[
        { week: "2026-10-26", theirs: 0, mine: 0 },
        { week: "2026-11-02", theirs: 2, mine: 3 },
        { week: "2026-11-09", theirs: 10, mine: 0 },
      ]}
    />,
  );
  const heights = [...container.querySelectorAll("[data-height]")].map((g) =>
    Number(g.getAttribute("data-height")),
  );
  expect(heights).toEqual([0, 48, 96]);
  expect(screen.getByRole("img")).toHaveAccessibleName(
    "Сообщений за 3 недель: 15, больше всего — 10 в неделю",
  );
  expect(screen.getByText("ноя")).toBeInTheDocument();
});

test("PeopleScreen lists people", async () => {
  const user = userEvent.setup();
  mockApi({ "GET /people?offset=0&limit=50": { people: [person], total: 1 } });
  renderScreen(<PeopleScreen />, { name: "people" });
  expect(await screen.findByText("21 сообщение за 30 дней")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Иван Петров/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"person","id":10}');
});

test("PersonScreen shows items and opens item", async () => {
  const user = userEvent.setup();
  const app = telegram();
  mockApi({
    "GET /people/10": {
      person,
      weeks: [{ week: "2026-11-09", theirs: 3, mine: 2 }],
      items: [item({ id: 5 })],
      stats: null,
      card: null,
    },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("Иван Петров");
  expect(screen.getByRole("img")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "В Telegram" }));
  expect(app.openTelegramLink).toHaveBeenCalledWith("https://t.me/ivan");
  await user.click(screen.getByRole("button", { name: /Обсудить с Иваном/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"item","id":5}');
});

test("PersonScreen opens a private chat on macOS", async () => {
  const user = userEvent.setup();
  const app = telegram("macos");
  mockApi({
    "GET /people/10": { person, weeks: [], items: [], stats: null, card: null },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  await user.click(await screen.findByRole("button", { name: "В Telegram" }));
  expect(app.openTelegramLink).toHaveBeenCalledWith("https://t.me/ivan?direct");
});

test("PersonScreen shows stats and memory card", async () => {
  mockApi({
    "GET /people/10": {
      person,
      weeks: [{ week: "2026-11-09", theirs: 3, mine: 2 }],
      items: [],
      stats,
      card: { text: "Кто: сосед по даче\nО чём: ремонт", updated_at: "2026-11-13T02:00:00+00:00" },
    },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  expect(await screen.findByText(/Кто: сосед по даче/)).toBeInTheDocument();
  expect(screen.getByText("Карточка от 13.11, обновляется по новым разговорам.")).toBeInTheDocument();
  expect(screen.getByText("раз в 2,5 дня")).toBeInTheDocument();
  expect(screen.getByText("42 сообщения (было 30)")).toBeInTheDocument();
  expect(screen.getByText("300 сообщений")).toBeInTheDocument();
  expect(screen.getByText("в 40% разговоров")).toBeInTheDocument();
});

test("PersonScreen without stats and card", async () => {
  mockApi({
    "GET /people/10": { person, weeks: [], items: [], stats: null, card: null },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  expect(await screen.findByText("Статистика за год появится после ночного пересчёта.")).toBeInTheDocument();
  expect(screen.getByText("Карточки пока нет: соберу её, когда разберу ваши разговоры.")).toBeInTheDocument();
});

test("PersonScreen shows the trend from the server", async () => {
  mockApi({
    "GET /people/10": {
      person,
      weeks: [],
      items: [],
      stats,
      card: null,
      trend: { down: true, msgs_30d: 4, usual: 20 },
    },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  expect(
    await screen.findByText("Общаетесь реже: 4 сообщения за 30 дней, обычно 20"),
  ).toBeInTheDocument();
});

test("PersonScreen sets a label", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /people/10": { person, weeks: [], items: [], stats: null, card: null },
    "POST /people/10/label": { ...person, label: "ignore", important: false },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  const ignore = await screen.findByRole("button", { name: "Игнорировать" });
  expect(screen.getByRole("button", { name: "Важный" })).toHaveAttribute("aria-pressed", "true");
  await user.click(ignore);
  expect(calls.at(-1)).toMatchObject({ method: "POST", body: { label: "ignore" } });
  expect(await screen.findByText(/Новые разговоры в личном чате не разбираю/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Игнорировать" })).toHaveAttribute("aria-pressed", "true");
});

test("PersonScreen opens all items with the person", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /people/10": { person, weeks: [], items: [item({ id: 5 })], stats: null, card: null },
  });
  renderScreen(<PersonScreen id={10} />, { name: "person", id: 10 });
  await user.click(await screen.findByRole("button", { name: "Открыть в «Пунктах»" }));
  expect(screen.getByTestId("route")).toHaveTextContent(
    '{"name":"items","personId":10,"filterTitle":"Иван Петров"}',
  );
});
