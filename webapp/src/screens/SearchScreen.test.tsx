import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";

import { mockApi, renderScreen, telegram } from "../test/helpers";
import type { AskAnswer, AskSource, SearchHit } from "../types";
import { SearchScreen } from "./SearchScreen";

beforeEach(() => {
  telegram();
});

const hit = (over: Partial<SearchHit> = {}): SearchHit => ({
  chat_id: -100,
  chat_title: "Проект Альфа",
  message_id: 77,
  date: "2026-11-12T11:05:00+00:00",
  sender_name: "Иван Петров",
  outgoing: false,
  snippet: "Пришлю \u0002договор\u0003 завтра",
  ...over,
});

test("SearchScreen posts query", async () => {
  const user = userEvent.setup();
  const calls = mockApi({ "POST /search": { hits: [hit()], total: 1 } });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "договор{Enter}");
  expect(await screen.findByText("Проект Альфа")).toBeInTheDocument();
  expect(calls.at(-1)).toMatchObject({
    method: "POST",
    path: "/search",
    body: { q: "договор", offset: 0, limit: 30 },
  });
  expect(screen.getByText("договор", { selector: "mark" })).toBeInTheDocument();
});

test("SearchScreen renders marks as text", async () => {
  const user = userEvent.setup();
  mockApi({
    "POST /search": {
      hits: [hit({ snippet: "<b>жирный</b> <img src=x onerror=alert(1)> \u0002ключ\u0003" })],
      total: 1,
    },
  });
  const { container } = renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "ключ{Enter}");
  expect(await screen.findByText("ключ", { selector: "mark" })).toBeInTheDocument();
  expect(container.querySelector("b, img")).toBeNull();
  expect(screen.getByText(/<b>жирный<\/b>/)).toBeInTheDocument();
});

test("SearchScreen hit opens chat at message", async () => {
  const user = userEvent.setup();
  mockApi({ "POST /search": { hits: [hit()], total: 1 } });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "договор{Enter}");
  await user.click(await screen.findByRole("button", { name: /Проект Альфа/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"chat","id":-100,"anchor":77}');
});

test("SearchScreen dates go to request", async () => {
  const user = userEvent.setup();
  const calls = mockApi({ "POST /search": { hits: [], total: 0 } });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByLabelText("С"), "2026-11-01");
  await user.type(screen.getByLabelText("По"), "2026-11-10");
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "смета{Enter}");
  expect(await screen.findByText(/Ничего не нашла/)).toBeInTheDocument();
  expect(calls.at(-1)?.body).toMatchObject({ q: "смета", since: "2026-11-01", until: "2026-11-10" });
});

test("SearchScreen in chat sends chat_id until cleared", async () => {
  const user = userEvent.setup();
  const calls = mockApi({ "POST /search": { hits: [], total: 0 } });
  renderScreen(<SearchScreen chatId={-100} chatTitle="Проект Альфа" />, { name: "search" });
  const box = screen.getByRole("searchbox", { name: "Что найти" });
  await user.type(box, "смета{Enter}");
  await screen.findByText(/Ничего не нашла/);
  expect(calls.at(-1)?.body).toMatchObject({ q: "смета", chat_id: -100 });
  await user.click(screen.getByRole("button", { name: /Искать везде/ }));
  await user.type(box, "{Enter}");
  await screen.findByText(/Ничего не нашла/);
  expect(calls.at(-1)?.body).not.toHaveProperty("chat_id");
});

test("SearchScreen person scope goes to request and more keeps it", async () => {
  const user = userEvent.setup();
  const many = Array.from({ length: 30 }, (_, k) => hit({ message_id: k + 1 }));
  const calls = mockApi({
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
          open_items: 0,
          important: false,
        },
      ],
      total: 1,
    },
    "GET /chats?offset=0&limit=5": { chats: [], total: 0 },
    "POST /search": { hits: many, total: 40 },
  });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.click(screen.getByRole("button", { name: /Человек или чат/ }));
  await user.click(await screen.findByRole("button", { name: "Иван Петров" }));
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "смета{Enter}");
  await screen.findByText("Найдено · 40");
  expect(calls.at(-1)?.body).toMatchObject({ q: "смета", person_id: 10 });
  await user.click(screen.getByRole("button", { name: /Показать ещё/ }));
  expect(calls.at(-1)?.body).toMatchObject({ person_id: 10, offset: 30 });
});

const askReply = (over: Partial<AskAnswer> = {}): AskAnswer => ({
  answer: "Иван обещал прислать договор завтра [1], смету обсудили [2].",
  sources: [
    {
      n: 1,
      chat_title: "Проект Альфа",
      chat_kind: "supergroup",
      at: "2026-11-12T11:05:00+00:00",
      link: "https://t.me/c/100/77",
      quote: "Пришлю договор завтра",
      episode_id: 7,
    },
    {
      n: 2,
      chat_title: "Иван Петров",
      chat_kind: "private",
      at: "2026-11-10T09:00:00+00:00",
      link: null,
      quote: "Смету посмотрел, всё ок",
      episode_id: null,
    },
  ],
  stop: "answer",
  fallback: false,
  ...over,
});

const askButton = () => screen.getByRole("button", { name: "Спросить Дайану" });

test("SearchScreen ask button needs a question", async () => {
  const user = userEvent.setup();
  mockApi({});
  renderScreen(<SearchScreen />, { name: "search" });
  expect(askButton()).toBeDisabled();
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "   ");
  expect(askButton()).toBeDisabled();
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "что со сметой?");
  expect(askButton()).toBeEnabled();
});

test("SearchScreen asks Diane and shows answer with sources", async () => {
  const user = userEvent.setup();
  const app = telegram();
  const calls = mockApi({ "POST /ask": askReply() });
  const { container } = renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), " что с договором? ");
  await user.click(askButton());
  expect(await screen.findByRole("heading", { name: "Источники" })).toBeInTheDocument();
  expect(calls).toEqual([{ method: "POST", path: "/ask", body: { question: "что с договором?" } }]);
  const text = container.querySelector(".ask-text");
  expect(text).toHaveTextContent(
    "Иван обещал прислать договор завтра источник 1, смету обсудили источник 2.",
  );
  expect(container.querySelectorAll("sup.ask-ref")).toHaveLength(2);
  expect(screen.getByText("«Смету посмотрел, всё ок»")).toBeInTheDocument();
  expect(screen.getByText("2. Иван Петров, 10.11")).toBeInTheDocument();
  expect(screen.queryByText(/Пришлю договор/)).toBeNull();
  await user.click(screen.getByRole("button", { name: /1\. Проект Альфа, 12\.11/ }));
  expect(app.openTelegramLink).toHaveBeenCalledWith("https://t.me/c/100/77");
  expect(screen.getByText("что с договором?", { selector: ".ask-question" })).toBeInTheDocument();
  expect(screen.queryByText(/ищет по словам/)).toBeNull();
  expect(container.querySelector('[aria-live="polite"] .ask-text')).not.toBeNull();
});

test("SearchScreen ask opens only t.me links", async () => {
  const user = userEvent.setup();
  const app = telegram();
  const open = vi.spyOn(window, "open").mockImplementation(() => null);
  const [first, second] = askReply().sources as [AskSource, AskSource];
  mockApi({
    "POST /ask": askReply({
      sources: [
        { ...first, link: "https://evil.example/x", quote: "Цитата один" },
        { ...second, link: "javascript:alert(1)", quote: "Цитата два" },
      ],
    }),
  });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "вопрос");
  await user.click(askButton());
  expect(await screen.findByText("«Цитата один»")).toBeInTheDocument();
  expect(screen.getByText("«Цитата два»")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Проект Альфа|Иван Петров/ })).toBeNull();
  expect(screen.queryByText("Открыть в Telegram")).toBeNull();
  await user.click(screen.getByText("1. Проект Альфа, 12.11"));
  expect(app.openTelegramLink).not.toHaveBeenCalled();
  expect(app.openLink).not.toHaveBeenCalled();
  expect(open).not.toHaveBeenCalled();
  open.mockRestore();
});

test("SearchScreen ask keeps unknown markers as text", async () => {
  const user = userEvent.setup();
  mockApi({ "POST /ask": askReply({ answer: "В [2024] году [1], см. [7]." }) });
  const { container } = renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "вопрос");
  await user.click(askButton());
  await screen.findByRole("heading", { name: "Источники" });
  expect(container.querySelectorAll("sup.ask-ref")).toHaveLength(1);
  expect(container.querySelector(".ask-text")).toHaveTextContent("В [2024] году источник 1, см. [7].");
});

test("SearchScreen hides the answer when the query changes", async () => {
  const user = userEvent.setup();
  mockApi({ "POST /ask": askReply(), "POST /search": { hits: [hit()], total: 1 } });
  renderScreen(<SearchScreen />, { name: "search" });
  const box = screen.getByRole("searchbox", { name: "Что найти" });
  await user.type(box, "что с договором?");
  await user.click(askButton());
  await screen.findByRole("heading", { name: "Ответ Дайаны" });
  await user.clear(box);
  await user.type(box, "смета{Enter}");
  await screen.findByText("Найдено · 1");
  expect(screen.queryByRole("heading", { name: "Ответ Дайаны" })).toBeNull();
  await user.clear(box);
  await user.type(box, "что с договором?");
  expect(screen.getByRole("heading", { name: "Ответ Дайаны" })).toBeInTheDocument();
});

test("SearchScreen does not send a too long question", async () => {
  const user = userEvent.setup();
  const calls = mockApi({ "POST /ask": askReply() });
  renderScreen(<SearchScreen />, { name: "search" });
  const box = screen.getByRole("searchbox", { name: "Что найти" });
  await user.click(box);
  await user.paste("я".repeat(1001));
  expect(askButton()).toBeDisabled();
  expect(screen.getByText(/Вопрос длиннее 1000 символов/)).toBeInTheDocument();
  await user.click(askButton());
  expect(calls).toHaveLength(0);
  await user.type(box, "{Backspace}");
  expect(askButton()).toBeEnabled();
  expect(screen.queryByText(/Вопрос длиннее/)).toBeNull();
});

test("SearchScreen ask renders markers as text", async () => {
  const user = userEvent.setup();
  mockApi({ "POST /ask": askReply({ answer: "<b>жирный</b> <img src=x onerror=alert(1)> [1]" }) });
  const { container } = renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "вопрос");
  await user.click(askButton());
  await screen.findByRole("heading", { name: "Источники" });
  expect(container.querySelector(".ask-text b, .ask-text img")).toBeNull();
  expect(screen.getByText(/<b>жирный<\/b>/)).toBeInTheDocument();
});

test("SearchScreen ask fallback shows reason and found places", async () => {
  const user = userEvent.setup();
  mockApi({
    "POST /ask": askReply({ answer: "Модель сейчас недоступна", stop: "unavailable", fallback: true }),
  });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "что с договором?");
  await user.click(askButton());
  const notice = await screen.findByText("Модель сейчас недоступна");
  expect(notice).toHaveClass("hint");
  expect(screen.getByRole("heading", { name: "Нашла в переписке" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Источники" })).toBeNull();
  expect(screen.getByText("«Смету посмотрел, всё ок»")).toBeInTheDocument();
});

test("SearchScreen ask sends one request on double click", async () => {
  const user = userEvent.setup();
  let release: (r: Response) => void = () => undefined;
  const fetchMock = vi.fn(() => new Promise<Response>((res) => (release = res)));
  vi.stubGlobal("fetch", fetchMock);
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "что с договором?");
  await user.dblClick(askButton());
  const waiting = screen.getByRole("button", { name: "Думаю…" });
  expect(waiting).toBeDisabled();
  await user.click(waiting);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  release(new Response(JSON.stringify(askReply())));
  expect(await screen.findByRole("heading", { name: "Источники" })).toBeInTheDocument();
  expect(askButton()).toBeEnabled();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("SearchScreen ask error offers retry", async () => {
  const user = userEvent.setup();
  const calls = mockApi({ "POST /ask": { status: 500 } });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "что с договором?");
  await user.click(askButton());
  expect(await screen.findByText("Не получилось спросить.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Повторить" }));
  await screen.findByText("Не получилось спросить.");
  expect(calls.filter((c) => c.path === "/ask")).toHaveLength(2);
});

test("SearchScreen ask 401 says session expired", async () => {
  const user = userEvent.setup();
  mockApi({ "POST /ask": { status: 401 } });
  renderScreen(<SearchScreen />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "что с договором?");
  await user.click(askButton());
  expect(await screen.findByText(/Сессия устарела/)).toBeInTheDocument();
});

test("SearchScreen drops a late answer after the scope changed", async () => {
  const user = userEvent.setup();
  const many = Array.from({ length: 30 }, (_, k) => hit({ message_id: k + 1 }));
  let release: (r: Response) => void = () => undefined;
  const bodies: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const b = JSON.parse(String(init?.body)) as { offset: number; chat_id?: number };
      bodies.push(b);
      if (b.offset === 30) {
        // «Показать ещё» по старому чату отвечает последним
        return new Promise<Response>((res) => (release = res));
      }
      const hits = b.chat_id ? many : [hit({ chat_id: -7, message_id: 900, chat_title: "Везде" })];
      return new Response(JSON.stringify({ hits, total: b.chat_id ? 40 : 1 }));
    }),
  );
  renderScreen(<SearchScreen chatId={-100} chatTitle="Проект Альфа" />, { name: "search" });
  await user.type(screen.getByRole("searchbox", { name: "Что найти" }), "смета{Enter}");
  await screen.findByText("Найдено · 40");
  await user.click(screen.getByRole("button", { name: /Показать ещё/ }));
  await user.click(screen.getByRole("button", { name: /Искать везде/ }));
  await screen.findByText("Найдено · 1");
  release(new Response(JSON.stringify({ hits: many, total: 40 })));
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.getByText("Найдено · 1")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: /Везде|Проект Альфа/ })).toHaveLength(1);
});
