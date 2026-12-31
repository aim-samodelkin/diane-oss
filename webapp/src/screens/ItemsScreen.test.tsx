import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";

import { item, mockApi, renderScreen, telegram } from "../test/helpers";
import { ItemsScreen } from "./ItemsScreen";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-14T09:00:00Z"));
  telegram();
});

const page = (ids: number[], total = ids.length) => ({
  items: ids.map((id) => item({ id, text: `пункт ${id}` })),
  total,
});

test("ItemsScreen tabs switch", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([1]),
    "GET /items?tab=wait&closed=false&offset=0&limit=30": page([2, 3]),
  });
  renderScreen(<ItemsScreen />);
  expect(await screen.findByText("пункт 1")).toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Меня просят" }));
  expect(await screen.findByText("пункт 3")).toBeInTheDocument();
  expect(screen.queryByText("пункт 1")).toBeNull();
  expect(screen.getByRole("tab", { name: "Меня просят" })).toHaveAttribute("aria-selected", "true");
  expect(calls.map((c) => c.path)).toContain("/items?tab=wait&closed=false&offset=0&limit=30");
});

test("ItemsScreen closed toggle", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([1]),
    "GET /items?tab=all&closed=true&offset=0&limit=30": {
      items: [item({ id: 9, text: "закрытый", status: "done" })],
      total: 1,
    },
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("пункт 1");
  await user.click(screen.getByRole("button", { name: "Закрытые" }));
  expect(await screen.findByText("закрытый")).toBeInTheDocument();
  expect(screen.getByText("Сделано")).toBeInTheDocument();
});

test("ItemsScreen row shows chat and due", async () => {
  mockApi({
    "GET /items?tab=focus&closed=false&offset=0&limit=30": {
      items: [item({ id: 1, due_date: "2026-11-13", suggested_done: true })],
      total: 1,
    },
  });
  renderScreen(<ItemsScreen />);
  const row = (await screen.findByText(/Обсудить с Иваном/)).closest("li")!;
  expect(within(row).getByText("Проект Альфа")).toBeInTheDocument();
  expect(within(row).getByText("13.11, просрочен на 1 дн.")).toBeInTheDocument();
  expect(within(row).getByText("похоже, сделано")).toBeInTheDocument();
});

test("ItemsScreen tap opens item", async () => {
  const user = userEvent.setup();
  mockApi({ "GET /items?tab=focus&closed=false&offset=0&limit=30": page([7]) });
  renderScreen(<ItemsScreen />);
  await user.click(await screen.findByRole("button", { name: /^пункт 7/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"item","id":7}');
});

test("ItemsScreen loads more", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([1, 2], 3),
    "GET /items?tab=focus&closed=false&offset=2&limit=30": page([3], 3),
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("пункт 2");
  await user.click(screen.getByRole("button", { name: "Показать ещё 1" }));
  expect(await screen.findByText("пункт 3")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Показать ещё/ })).toBeNull();
});

test("ItemsScreen empty state", async () => {
  mockApi({ "GET /items?tab=focus&closed=false&offset=0&limit=30": page([]) });
  renderScreen(<ItemsScreen />);
  expect(await screen.findByText(/Сейчас дел нет/)).toBeInTheDocument();
});

test("ItemsScreen chat filter", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /items?tab=all&closed=false&chat_id=-100&offset=0&limit=30": page([1]),
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([1, 2]),
  });
  renderScreen(<ItemsScreen chatId={-100} filterTitle="Проект Альфа" />);
  await screen.findByText("пункт 1");
  expect(calls[0]?.path).toContain("chat_id=-100");
  await user.click(screen.getByRole("button", { name: "Убрать фильтр: Проект Альфа" }));
  expect(await screen.findByText("пункт 2")).toBeInTheDocument();
});

const OPEN = "GET /items?tab=focus&closed=false&offset=0&limit=30";

test("ItemsScreen tabs show open counts", async () => {
  const c = (open: number, overdue = 0, today = 0) => ({ open, overdue, today });
  mockApi({
    [OPEN]: page([1]),
    "GET /items/counts": { mine: c(3, 1), theirs: c(2), wait: c(5, 0, 2), all: c(10, 1, 2) },
  });
  renderScreen(<ItemsScreen />);
  expect(await screen.findByRole("tab", { name: "Я обещал 3" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Меня просят 5" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Все 10" })).toBeInTheDocument();
});

test("ItemsScreen groups open items by due date", async () => {
  mockApi({
    [OPEN]: {
      items: [
        item({ id: 1, text: "давно", due_date: "2026-11-10" }),
        item({ id: 2, text: "сегодня", due_date: "2026-11-14" }),
        item({ id: 3, text: "потом", due_date: "2026-11-20" }),
        item({ id: 4, text: "без срока", due_date: null }),
      ],
      total: 4,
    },
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("давно");
  const heads = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(heads).toEqual(["Просрочено", "Сегодня", "Дальше", "Без срока"]);
  const late = screen.getByRole("region", { name: "Просрочено" });
  expect(within(late).getByText("давно")).toBeInTheDocument();
});

test("ItemsScreen done in one tap with undo toast", async () => {
  const user = userEvent.setup();
  const app = telegram();
  const done = item({ id: 1, text: "пункт 1", status: "done" });
  const calls = mockApi({
    [OPEN]: page([1, 2]),
    "POST /items/1/action": { item: done, changed: true, conflict: false },
  });
  renderScreen(<ItemsScreen />);
  await user.click(await screen.findByRole("button", { name: "Сделано: пункт 1" }));
  expect(screen.queryByText("пункт 1")).toBeNull();
  const posts = () => calls.filter((c) => c.method === "POST").map((c) => c.body);
  expect(posts()).toEqual([{ action: "done" }]);
  expect(await screen.findByText("Сделано: пункт 1")).toBeInTheDocument();
  expect(app.HapticFeedback.notificationOccurred).toHaveBeenCalledWith("success");
  await user.click(screen.getByRole("button", { name: "Отменить" }));
  expect(posts()).toEqual([{ action: "done" }, { action: "undo" }]);
  expect(await screen.findByText("пункт 1")).toBeInTheDocument();
});

test("ItemsScreen done failure brings item back", async () => {
  const user = userEvent.setup();
  mockApi({ [OPEN]: page([1]), "POST /items/1/action": { status: 500 } });
  renderScreen(<ItemsScreen />);
  await user.click(await screen.findByRole("button", { name: "Сделано: пункт 1" }));
  expect(await screen.findByText(/Не получилось отметить/)).toBeInTheDocument();
  expect(screen.getByText("пункт 1")).toBeInTheDocument();
});

test("ItemsScreen person filter", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /items?tab=all&closed=false&person_id=10&offset=0&limit=30": page([1]),
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([1, 2]),
  });
  renderScreen(<ItemsScreen personId={10} filterTitle="Иван" />);
  await screen.findByText("пункт 1");
  expect(calls.map((c) => c.path)).toContain("/items/counts?person_id=10");
  await user.click(screen.getByRole("button", { name: "Убрать фильтр: Иван" }));
  expect(await screen.findByText("пункт 2")).toBeInTheDocument();
});

test("ItemsScreen filter sheet picks a person", async () => {
  const user = userEvent.setup();
  mockApi({
    [OPEN]: page([1]),
    "GET /people?offset=0&limit=5": {
      people: [
        {
          id: 10,
          name: "Иван Петров",
          username: null,
          label: null,
          chat_id: 10,
          messages_30d: 3,
          last_contact: null,
          open_items: 1,
          important: false,
        },
      ],
      total: 1,
    },
    "GET /chats?offset=0&limit=5": { chats: [], total: 0 },
    "GET /items?tab=all&closed=false&person_id=10&offset=0&limit=30": page([5]),
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("пункт 1");
  await user.click(screen.getByRole("button", { name: "Фильтр" }));
  await user.click(await screen.findByRole("button", { name: /Иван Петров/ }));
  expect(await screen.findByText("пункт 5")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Убрать фильтр: Иван Петров" })).toBeInTheDocument();
});

test("ItemsScreen error has retry", async () => {
  const user = userEvent.setup();
  mockApi({ [OPEN]: { status: 500 } });
  renderScreen(<ItemsScreen />);
  const retry = await screen.findByRole("button", { name: "Повторить" });
  mockApi({ [OPEN]: page([1]) });
  await user.click(retry);
  expect(await screen.findByText("пункт 1")).toBeInTheDocument();
});

test("ItemsScreen load more after done does not skip items", async () => {
  const user = userEvent.setup();
  const done = item({ id: 1, text: "пункт 1", status: "done" });
  const calls = mockApi({
    [OPEN]: page([1, 2], 3),
    "POST /items/1/action": { item: done, changed: true, conflict: false },
    // на сервере пункт 1 закрыт: третий открытый теперь второй по счёту
    "GET /items?tab=focus&closed=false&offset=1&limit=30": page([3], 2),
  });
  renderScreen(<ItemsScreen />);
  await user.click(await screen.findByRole("button", { name: "Сделано: пункт 1" }));
  await user.click(await screen.findByRole("button", { name: "Показать ещё 1" }));
  expect(await screen.findByText("пункт 3")).toBeInTheDocument();
  expect(calls.map((c) => c.path)).toContain("/items?tab=focus&closed=false&offset=1&limit=30");
});

test("ItemsScreen snoozed items are not overdue", async () => {
  mockApi({
    [OPEN]: {
      items: [item({ id: 1, text: "отложенный", status: "snoozed", due_date: "2026-11-01" })],
      total: 1,
    },
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("отложенный");
  const heads = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(heads).toEqual(["Отложено"]);
});

test("starts with current items and can show older unanswered requests", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /items?tab=focus&closed=false&offset=0&limit=30": page([91]),
    "GET /items?tab=unanswered&closed=false&offset=0&limit=30": page([92]),
  });
  renderScreen(<ItemsScreen />);
  expect(await screen.findByText("пункт 91")).toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Без ответа" }));
  expect(await screen.findByText("пункт 92")).toBeInTheDocument();
});

test("archive is separate from completed and has no quick completion", async () => {
  const user = userEvent.setup();
  mockApi({
    [OPEN]: page([1]),
    "GET /items?tab=all&closed=false&archived=true&offset=0&limit=30": {
      items: [item({ id: 2, text: "Старый вопрос", status: "archived" })], total: 1,
    },
  });
  renderScreen(<ItemsScreen />);
  await screen.findByText("пункт 1");
  await user.click(screen.getByRole("button", { name: "Архив" }));
  expect(await screen.findByText("Старый вопрос")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Сделано:/ })).toBeNull();
});

test("shows context and next step in the list without opening an item", async () => {
  const explanation = { context: "Оля ждёт смету.", follow_up: "Ты пообещал проверить цифры.", reason: "Осталось согласовать цену." };
  mockApi({ [OPEN]: { items: [item({ explanation })], total: 1 } });
  renderScreen(<ItemsScreen />);
  for (const part of Object.values(explanation)) expect(await screen.findByText(part)).toBeVisible();
});
