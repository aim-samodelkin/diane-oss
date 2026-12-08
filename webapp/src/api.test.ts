import { describe, expect, test, vi } from "vitest";

import { api, ApiError, ask, startItemId, withOffset } from "./api";

function withTelegram(initData: string): void {
  (window as { Telegram?: unknown }).Telegram = { WebApp: { initData } };
}

describe("api", () => {
  test("api sends tma header", async () => {
    withTelegram("auth_date=1&hash=x");
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: 1 })));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.get("/me")).resolves.toEqual({ ok: 1 });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/app/me", {
      method: "GET",
      headers: { Authorization: "tma auth_date=1&hash=x" },
      body: undefined,
    });
  });

  test("api posts json", async () => {
    withTelegram("x");
    const fetchMock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    await api.post("/items/5/action", { action: "done" });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/app/items/5/action", {
      method: "POST",
      headers: { Authorization: "tma x", "Content-Type": "application/json" },
      body: '{"action":"done"}',
    });
  });

  test("ask posts trimmed question", async () => {
    withTelegram("x");
    const reply = { answer: "Да [1]", sources: [], stop: "answer", fallback: false };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(reply)));
    vi.stubGlobal("fetch", fetchMock);
    await expect(ask("  что со сметой?  ")).resolves.toEqual(reply);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/app/ask", {
      method: "POST",
      headers: { Authorization: "tma x", "Content-Type": "application/json" },
      body: '{"question":"что со сметой?"}',
    });
  });

  test("api throws ApiError on 401", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));
    await expect(api.get("/me")).rejects.toEqual(new ApiError(401));
    await expect(api.get("/me")).rejects.toMatchObject({ status: 401 });
  });

  test("startItemId parses ?item=", () => {
    expect(startItemId("?item=12")).toBe(12);
    expect(startItemId("?item=abc")).toBeNull();
    expect(startItemId("?item=-1")).toBeNull();
    expect(startItemId("")).toBeNull();
  });
});

test("withOffset changes only the offset of the first page", () => {
  expect(withOffset("/people?query=offset%3D0&offset=0&limit=50", 50)).toBe(
    "/people?query=offset%3D0&offset=50&limit=50",
  );
  expect(withOffset("/items?tab=all&closed=false&offset=0&limit=30", 30)).toBe(
    "/items?tab=all&closed=false&offset=30&limit=30",
  );
});
