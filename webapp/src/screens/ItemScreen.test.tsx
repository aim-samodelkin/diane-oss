import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";

import { detail, episode, item, message, mockApi, renderScreen, telegram } from "../test/helpers";
import { ItemScreen } from "./ItemScreen";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-14T09:00:00Z"));
});

function show(d = detail(), extra: Record<string, unknown> = {}) {
  const tgApp = telegram();
  const calls = mockApi({ "GET /items/5": d, ...extra });
  renderScreen(<ItemScreen id={5} />, { name: "item", id: 5 });
  return { calls, tgApp };
}

test("ItemScreen shows header, why and messages", async () => {
  show(detail({ item: item({ due_date: "2026-11-15" }) }));
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent(
    "Обсудить с Иваном финансовые условия и этапы проекта",
  );
  expect(screen.getByText("Просят меня")).toBeInTheDocument();
  expect(screen.getByText("Проект Альфа")).toBeInTheDocument();
  expect(screen.getByText("15.11, завтра")).toBeInTheDocument();
  expect(screen.getByText(/Из переписки 2 дн\. назад/)).toBeInTheDocument();
  expect(screen.getByText("Иван Петров", { selector: "dd" })).toBeInTheDocument();
  expect(screen.getByText(/Иван предложил обсудить условия/)).toBeInTheDocument();
  expect(screen.getByText(/Деньги и сроки проекта/)).toBeInTheDocument();
  const thread = screen.getByRole("list", { name: "Переписка" });
  expect(within(thread).getAllByRole("listitem")).toHaveLength(3);
  expect(within(thread).getByText("Давай, гляну смету")).toBeInTheDocument();
});

test("ItemScreen highlights source message", async () => {
  show();
  const source = await screen.findByText("Алекс, давай обсудим условия и этапы?");
  const bubble = source.closest("li")!;
  expect(bubble).toHaveAttribute("aria-current", "true");
  expect(within(bubble).getByText("Отсюда пункт")).toBeInTheDocument();
  expect(document.querySelectorAll('[aria-current="true"]')).toHaveLength(1);
});

test("ItemScreen without source has no highlight", async () => {
  show(detail({ source_message_id: null }));
  await screen.findByRole("heading", { level: 1 });
  expect(document.querySelector('[aria-current="true"]')).toBeNull();
  expect(screen.queryByText("Отсюда пункт")).toBeNull();
});

test("ItemScreen done hint collapsed then expands", async () => {
  const user = userEvent.setup();
  show(
    detail({
      item: item({ suggested_done: true }),
      done_episode: episode([message(40, { outgoing: true, text: "Отправил смету" })], {
        id: 9,
        summary: "Алекс отправил смету.",
      }),
    }),
  );
  expect(await screen.findByText("Похоже, уже сделано")).toBeInTheDocument();
  expect(screen.getByText("Алекс отправил смету.")).toBeInTheDocument();
  expect(screen.queryByText("Отправил смету")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Показать переписку" }));
  expect(screen.getByText("Отправил смету")).toBeInTheDocument();
});

test("ItemScreen earlier loads 30 before first", async () => {
  const user = userEvent.setup();
  const { calls } = show(detail(), {
    "GET /chats/-100/messages?anchor=1&direction=before&limit=30": [message(0, { text: "раньше" })],
  });
  await user.click(await screen.findByRole("button", { name: "Показать раньше" }));
  expect(calls.at(-1)?.path).toBe("/chats/-100/messages?anchor=1&direction=before&limit=30");
  const thread = screen.getByRole("list", { name: "Переписка" });
  expect(within(thread).getAllByRole("listitem")[0]).toHaveTextContent("раньше");
  // меньше 30 — дальше раньше ничего нет
  expect(screen.queryByRole("button", { name: "Показать раньше" })).toBeNull();
});

test("ItemScreen later loads 30 after last", async () => {
  const user = userEvent.setup();
  const { calls } = show(detail(), {
    "GET /chats/-100/messages?anchor=3&direction=after&limit=30": [message(4, { text: "позже" })],
  });
  await user.click(await screen.findByRole("button", { name: "Показать позже" }));
  expect(calls.at(-1)?.path).toBe("/chats/-100/messages?anchor=3&direction=after&limit=30");
  const items = within(screen.getByRole("list", { name: "Переписка" })).getAllByRole("listitem");
  expect(items.at(-1)).toHaveTextContent("позже");
});

test("ItemScreen opens the source message in a supergroup on macOS", async () => {
  const user = userEvent.setup();
  const { tgApp } = show();
  tgApp.platform = "macos";
  await user.click(await screen.findByRole("button", { name: "Открыть в Telegram" }));
  expect(tgApp.openTelegramLink).toHaveBeenCalledWith("https://t.me/c/100/2");
});

test.each([
  ["macos", "https://t.me/ivan?direct"],
  ["ios", "https://t.me/ivan"],
])("ItemScreen opens a private chat on %s", async (platform, link) => {
  const user = userEvent.setup();
  const { tgApp } = show(detail({ chat_kind: "private", link: "https://t.me/ivan" }));
  tgApp.platform = platform;
  await user.click(await screen.findByRole("button", { name: "Открыть чат в Telegram" }));
  expect(tgApp.openTelegramLink).toHaveBeenCalledWith(link);
});

test("ItemScreen without link has no telegram button", async () => {
  show(detail({ link: null }));
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("button", { name: /в Telegram/ })).toBeNull();
});

test("ItemScreen action done updates status", async () => {
  const user = userEvent.setup();
  const { calls } = show(detail(), {
    "POST /items/5/action": { item: item({ status: "done" }), changed: true, conflict: false },
  });
  await user.click(await screen.findByRole("button", { name: "Сделано" }));
  expect(calls.at(-1)).toEqual({
    method: "POST",
    path: "/items/5/action",
    body: { action: "done" },
  });
  expect(await screen.findByText("Отметила: сделано")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Вернуть" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Сделано" })).toBeNull();
});

test("ItemScreen snooze asks days", async () => {
  const user = userEvent.setup();
  const { calls } = show(detail(), {
    "POST /items/5/action": {
      item: item({ status: "snoozed", snoozed_until: "2026-11-17T09:00:00+00:00" }),
      changed: true,
      conflict: false,
    },
  });
  await user.click(await screen.findByRole("button", { name: "Отложить" }));
  await user.click(screen.getByRole("button", { name: "3 дня" }));
  expect(calls.at(-1)?.body).toEqual({ action: "snooze", snooze_days: 3 });
  expect(await screen.findByText("Отложено до 17.11")).toBeInTheDocument();
});

test("ItemScreen conflict on undo tells why", async () => {
  const user = userEvent.setup();
  show(detail({ item: item({ status: "done" }) }), {
    "POST /items/5/action": { item: item({ status: "done" }), changed: false, conflict: true },
  });
  await user.click(await screen.findByRole("button", { name: "Вернуть" }));
  expect(await screen.findByText("Уже есть такой открытый пункт")).toBeInTheDocument();
});

test("ItemScreen shows not found", async () => {
  const user = userEvent.setup();
  telegram();
  mockApi({ "GET /items/5": { status: 404 } });
  renderScreen(<ItemScreen id={5} />, { name: "item", id: 5 });
  expect(await screen.findByRole("heading")).toHaveTextContent("Пункт не найден");
  await user.click(screen.getByRole("button", { name: "К пунктам" }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"items"}');
});

test("ItemScreen header hint opens done episode", async () => {
  const user = userEvent.setup();
  Element.prototype.scrollIntoView = vi.fn();
  show(
    detail({
      item: item({ suggested_done: true }),
      done_episode: episode([message(40, { outgoing: true, text: "Отправил смету" })], {
        id: 9,
        end_at: "2026-11-13T10:00:00+00:00",
      }),
    }),
  );
  await user.click(await screen.findByRole("button", { name: /Похоже, уже сделано 13\.11/ }));
  expect(await screen.findByText("Отправил смету")).toBeInTheDocument();
  expect(window.location.hash).toBe("");
});

test("ItemScreen earlier failure offers retry", async () => {
  const user = userEvent.setup();
  show(detail(), { "GET /chats/-100/messages?anchor=1&direction=before&limit=30": { status: 500 } });
  await user.click(await screen.findByRole("button", { name: "Показать раньше" }));
  expect(await screen.findByRole("button", { name: "Не получилось. Повторить" })).toBeInTheDocument();
});

test("item opened from bot has back to items", async () => {
  const { tgApp } = show();
  await screen.findByRole("heading", { level: 1 });
  expect(tgApp.BackButton.show).toHaveBeenCalled();
  const onBack = tgApp.BackButton.onClick.mock.calls.at(-1)?.[0] as () => void;
  act(() => onBack());
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"items"}');
});

test("ItemScreen uses Telegram MainButton for done", async () => {
  const tgApp = telegram();
  const main = {
    setText: vi.fn(),
    show: vi.fn(),
    hide: vi.fn(),
    enable: vi.fn(),
    disable: vi.fn(),
    showProgress: vi.fn(),
    hideProgress: vi.fn(),
    onClick: vi.fn(),
    offClick: vi.fn(),
  };
  Object.assign(tgApp, { MainButton: main });
  const done = item({ status: "done" });
  const calls = mockApi({
    "GET /items/5": detail(),
    "POST /items/5/action": { item: done, changed: true, conflict: false },
  });
  renderScreen(<ItemScreen id={5} />, { name: "item", id: 5 });
  await screen.findByRole("heading", { level: 1 });
  await waitFor(() => expect(main.onClick).toHaveBeenCalled());
  expect(main.setText).toHaveBeenCalledWith("Сделано");
  // кнопка общая: спиннер от другого экрана снят
  expect(main.hideProgress).toHaveBeenCalled();
  expect(main.enable).toHaveBeenCalled();
  expect(main.show).toHaveBeenCalled();
  // в ряду кнопок «Сделано» нет — она внизу, нативная
  expect(screen.queryByRole("button", { name: "Сделано" })).toBeNull();
  const click = main.onClick.mock.calls.at(-1)?.[0] as () => void;
  act(() => click());
  await waitFor(() =>
    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([
      { action: "done" },
    ]),
  );
  expect(await screen.findByText("Отметила: сделано")).toBeInTheDocument();
  expect(main.hide).toHaveBeenCalled();
});

test("owner can undo an automatic completion", async () => {
  show(detail({ item: item({ status: "done", closed_by: "auto" }) }));
  expect(await screen.findByText("Закрыла Дайана")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Вернуть/ })).toBeInTheDocument();
});

test("shows the item's own explanation above the episode", async () => {
  const explanation = { context: "Оля ждёт смету.", follow_up: "", reason: "Нужно уточнить цену." };
  show(detail({ item: item({ explanation }) }));
  expect(await screen.findByText(explanation.context)).toBeVisible();
  expect(screen.getByText(explanation.reason)).toBeVisible();
});
