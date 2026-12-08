import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";

import { MeContext } from "../me";
import type { Route } from "../nav";
import { NavProvider, useNav } from "../nav";
import type { Episode, Item, ItemDetail, Message } from "../types";

export type Reply = unknown | { status: number };

/** Замоканный API: ключ — «МЕТОД путь?запрос» без /api/v1/app. Вызовы — в `calls`. */
export function mockApi(routes: Record<string, Reply>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://t");
    const path = url.pathname.replace("/api/v1/app", "") + url.search;
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });
    const key = `${method} ${path}`;
    const reply = key in routes ? routes[key] : { status: 404 };
    if (reply && typeof reply === "object" && "status" in reply) {
      return new Response("{}", { status: (reply as { status: number }).status });
    }
    return new Response(JSON.stringify(reply));
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

export function telegram(platform = "ios") {
  const app = {
    initData: "x",
    platform,
    ready: vi.fn(),
    expand: vi.fn(),
    openTelegramLink: vi.fn(),
    openLink: vi.fn(),
    BackButton: { show: vi.fn(), hide: vi.fn(), onClick: vi.fn(), offClick: vi.fn() },
    HapticFeedback: { notificationOccurred: vi.fn() },
  };
  (window as { Telegram?: unknown }).Telegram = { WebApp: app };
  return app;
}

function RouteProbe() {
  const { route } = useNav();
  return <output data-testid="route">{JSON.stringify(route)}</output>;
}

export function renderScreen(ui: ReactElement, start: Route = { name: "items" }) {
  return render(
    <MeContext.Provider value={{ user_id: 1, tz: "Europe/Moscow" }}>
      <NavProvider start={start}>
        {ui}
        <RouteProbe />
      </NavProvider>
    </MeContext.Provider>,
  );
}

export function message(id: number, over: Partial<Message> = {}): Message {
  return {
    chat_id: -100,
    message_id: id,
    date: "2026-11-12T11:05:00+00:00",
    sender_name: "Иван Петров",
    outgoing: false,
    text: `сообщение ${id}`,
    reply_to: null,
    media_type: null,
    edited: false,
    deleted: false,
    ...over,
  };
}

export function item(over: Partial<Item> = {}): Item {
  return {
    id: 5,
    type: "request_to_me",
    text: "Обсудить с Иваном финансовые условия и этапы проекта",
    status: "open",
    chat_id: -100,
    chat_title: "Проект Альфа",
    created_at: "2026-11-13T09:00:00+00:00",
    due_date: null,
    due_text: null,
    snoozed_until: null,
    suggested_done: false,
    closed_by: null,
    seen_at: "2026-11-12T12:20:00+00:00",
    ...over,
  };
}

export function episode(messages: Message[], over: Partial<Episode> = {}): Episode {
  return {
    id: 7,
    chat_id: -100,
    start_at: "2026-11-12T11:05:00+00:00",
    end_at: "2026-11-12T12:20:00+00:00",
    message_count: messages.length,
    summary: "Иван предложил обсудить условия и этапы; Алекс обещал посмотреть смету.",
    importance: 2,
    importance_reason: "Деньги и сроки проекта.",
    messages,
    ...over,
  };
}

export function detail(over: Partial<ItemDetail> = {}): ItemDetail {
  return {
    item: item(),
    chat_kind: "supergroup",
    person_name: "Иван Петров",
    episode: episode([
      message(1),
      message(2, { text: "Алекс, давай обсудим условия и этапы?" }),
      message(3, { outgoing: true, sender_name: null, text: "Давай, гляну смету" }),
    ]),
    source_message_id: 2,
    done_episode: null,
    link: "https://t.me/c/100/2",
    ...over,
  };
}
