import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";

import { message, mockApi, renderScreen, telegram } from "../test/helpers";
import type { Chat } from "../types";
import { ChatScreen } from "./ChatScreen";
import { ChatsScreen } from "./ChatsScreen";

beforeEach(() => {
  telegram();
});

const chat = (over: Partial<Chat> = {}): Chat => ({
  id: -100,
  kind: "supergroup",
  title: "Проект Альфа",
  mode: "mentions",
  messages_7d: 42,
  is_client: false,
  ...over,
});

test("ChatsScreen lists recent chats", async () => {
  mockApi({ "GET /chats?offset=0&limit=30": { chats: [chat()], total: 1 } });
  renderScreen(<ChatsScreen />, { name: "chats" });
  const row = (await screen.findByText("Проект Альфа")).closest("li")!;
  expect(within(row).getByText("только про меня")).toBeInTheDocument();
  expect(within(row).getByText("42 сообщения за неделю")).toBeInTheDocument();
});

test("ChatsScreen shows client label only for client chats", async () => {
  mockApi({
    "GET /chats?offset=0&limit=30": {
      chats: [chat({ is_client: true }), chat({ id: -200, title: "Соседи" })],
      total: 2,
    },
  });
  renderScreen(<ChatsScreen />, { name: "chats" });
  const clientRow = (await screen.findByText("Проект Альфа")).closest("li")!;
  const regularRow = screen.getByText("Соседи").closest("li")!;
  expect(within(clientRow).getByText("клиентский")).toBeInTheDocument();
  expect(within(regularRow).queryByText("клиентский")).toBeNull();
});

test("ChatsScreen search", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /chats?offset=0&limit=30": { chats: [chat()], total: 1 },
    "GET /chats?query=%D0%BC%D0%B0%D0%BC%D0%B0&offset=0&limit=30": {
      chats: [chat({ id: 5, kind: "private", title: "Мама", mode: "full" })],
      total: 1,
    },
  });
  renderScreen(<ChatsScreen />, { name: "chats" });
  await screen.findByText("Проект Альфа");
  await user.type(screen.getByRole("searchbox", { name: "Поиск чата" }), "мама");
  expect(await screen.findByText("Мама")).toBeInTheDocument();
  expect(calls.at(-1)?.path).toContain("query=");
});

test("ChatsScreen tap opens chat", async () => {
  const user = userEvent.setup();
  mockApi({ "GET /chats?offset=0&limit=30": { chats: [chat()], total: 1 } });
  renderScreen(<ChatsScreen />, { name: "chats" });
  await user.click(await screen.findByRole("button", { name: /Проект Альфа/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"chat","id":-100}');
});

test("ChatScreen mode switch", async () => {
  const user = userEvent.setup();
  const calls = mockApi({
    "GET /chats/-100": chat(),
    "GET /chats/-100/messages?direction=before&limit=30": [message(1)],
    "POST /chats/-100/mode": chat({ mode: "off", messages_7d: 0 }),
  });
  renderScreen(<ChatScreen id={-100} />, { name: "chat", id: -100 });
  await user.click(await screen.findByRole("button", { name: "Выключен" }));
  expect(calls.at(-1)).toMatchObject({ method: "POST", body: { mode: "off" } });
  expect(screen.getByRole("button", { name: "Выключен" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText(/не читаю/)).toBeInTheDocument();
});

test("ChatScreen shows client source without changing mode controls", async () => {
  mockApi({
    "GET /chats/-100": chat({ is_client: true }),
    "GET /chats/-100/messages?direction=before&limit=30": [],
  });
  renderScreen(<ChatScreen id={-100} />, { name: "chat", id: -100 });
  expect(await screen.findByText("Клиентский чат · из папки Telegram")).toBeInTheDocument();
  expect(within(screen.getByRole("group", { name: "Режим чтения" })).getAllByRole("button")).toHaveLength(3);
  expect(screen.queryByRole("button", { name: /Клиентский чат/ })).toBeNull();
});

test("ChatScreen private has two modes", async () => {
  mockApi({
    "GET /chats/5": chat({ id: 5, kind: "private", title: "Мама", mode: "full" }),
    "GET /chats/5/messages?direction=before&limit=30": [],
  });
  renderScreen(<ChatScreen id={5} />, { name: "chat", id: 5 });
  await screen.findByRole("heading", { name: "Мама" });
  expect(screen.queryByRole("button", { name: "Про меня" })).toBeNull();
  expect(screen.getByRole("button", { name: "Всё" })).toBeInTheDocument();
});

test("ChatScreen items link", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /chats/-100": chat(),
    "GET /chats/-100/messages?direction=before&limit=30": [message(1)],
  });
  renderScreen(<ChatScreen id={-100} />, { name: "chat", id: -100 });
  await user.click(await screen.findByRole("button", { name: "Пункты чата" }));
  expect(screen.getByTestId("route")).toHaveTextContent(
    '{"name":"items","chatId":-100,"filterTitle":"Проект Альфа"}',
  );
});

test("ChatScreen anchor loads around and highlights", async () => {
  const calls = mockApi({
    "GET /chats/-100": chat(),
    "GET /chats/-100/messages?anchor=2&direction=around&limit=30": [
      message(1),
      message(2, { text: "найдено" }),
      message(3),
    ],
  });
  renderScreen(<ChatScreen id={-100} anchor={2} />, { name: "chat", id: -100, anchor: 2 });
  const hit = await screen.findByText("найдено");
  expect(hit.closest("li")).toHaveAttribute("aria-current", "true");
  expect(calls.map((c) => c.path)).toContain(
    "/chats/-100/messages?anchor=2&direction=around&limit=30",
  );
});

test("ChatsScreen loads more", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /chats?offset=0&limit=30": { chats: [chat()], total: 2 },
    "GET /chats?offset=1&limit=30": { chats: [chat({ id: -200, title: "Второй" })], total: 2 },
  });
  renderScreen(<ChatsScreen />, { name: "chats" });
  await screen.findByText("Проект Альфа");
  await user.click(screen.getByRole("button", { name: "Показать ещё 1" }));
  expect(await screen.findByText("Второй")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Показать ещё/ })).toBeNull();
});

test("ChatScreen search in chat", async () => {
  const user = userEvent.setup();
  mockApi({
    "GET /chats/-100": chat(),
    "GET /chats/-100/messages?direction=before&limit=30": [message(1)],
  });
  renderScreen(<ChatScreen id={-100} />, { name: "chat", id: -100 });
  await user.click(await screen.findByRole("button", { name: "Искать в чате" }));
  expect(screen.getByTestId("route")).toHaveTextContent(
    '{"name":"search","chatId":-100,"chatTitle":"Проект Альфа"}',
  );
});

test("ChatScreen shows what the chat is busy with", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-14T09:00:00Z"));
  mockApi({
    "GET /chats/-100": chat({
      memory: { text: "Обсуждают смету и сроки склада", updated_at: "2026-11-13T02:00:00+00:00" },
    }),
    "GET /chats/-100/messages?direction=before&limit=30": [message(1)],
  });
  renderScreen(<ChatScreen id={-100} />, { name: "chat", id: -100 });
  expect(await screen.findByRole("heading", { name: "Чем занят чат" })).toBeInTheDocument();
  expect(screen.getByText("Обсуждают смету и сроки склада")).toBeInTheDocument();
  expect(screen.getByText("Обновлена вчера.")).toBeInTheDocument();
  vi.useRealTimers();
});
