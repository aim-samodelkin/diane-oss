import { act, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import { App } from "./App";

function telegram(initData: string) {
  const app = {
    initData,
    ready: vi.fn(),
    expand: vi.fn(),
    BackButton: { show: vi.fn(), hide: vi.fn(), onClick: vi.fn(), offClick: vi.fn() },
  };
  (window as { Telegram?: unknown }).Telegram = { WebApp: app };
  return app;
}

test("outside telegram asks to open from bot", () => {
  render(<App search="" />);
  expect(screen.getByRole("heading")).toHaveTextContent("Открой Дайану из Telegram");
});

test("401 shows expired session", async () => {
  telegram("x");
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));
  render(<App search="" />);
  expect(await screen.findByRole("heading")).toHaveTextContent("Сессия устарела");
});

test("ready calls telegram ready and opens start route", async () => {
  const app = telegram("x");
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      url.endsWith("/me")
        ? new Response(JSON.stringify({ user_id: 1, tz: "Europe/Moscow" }))
        : new Response("{}", { status: 404 }),
    ),
  );
  render(<App search="?item=5" />);
  expect(await screen.findByText("Пункт не найден")).toBeInTheDocument();
  expect(app.ready).toHaveBeenCalled();
  expect(app.expand).toHaveBeenCalled();
});

test("back keeps the list tab and refetches it", async () => {
  const user = (await import("@testing-library/user-event")).default.setup();
  const app = telegram("x");
  const { item, mockApi } = await import("./test/helpers");
  const calls = mockApi({
    "GET /me": { user_id: 1, tz: "Europe/Moscow" },
    "GET /items?tab=focus&closed=false&offset=0&limit=30": { items: [], total: 0 },
    "GET /items?tab=wait&closed=false&offset=0&limit=30": {
      items: [item({ id: 5, text: "ждущий пункт" })],
      total: 1,
    },
    "GET /items/5": { status: 404 },
  });
  render(<App search="" />);
  await user.click(await screen.findByRole("tab", { name: /^Меня просят/ }));
  await user.click(await screen.findByRole("button", { name: /^ждущий пункт/ }));
  await screen.findByText("Пункт не найден");
  const onBack = app.BackButton.onClick.mock.calls.at(-1)?.[0] as () => void;
  const before = calls.filter((c) => c.path.includes("tab=wait")).length;
  act(() => onBack());
  expect(screen.getByRole("tab", { name: /^Меня просят/ })).toHaveAttribute("aria-selected", "true");
  await waitFor(() =>
    expect(calls.filter((c) => c.path.includes("tab=wait")).length).toBe(before + 1),
  );
});
