import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";

import { App } from "../App";
import { installMock } from "./mock";

test("the README demo opens the pie promise and its source", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
  vi.stubGlobal("scrollTo", vi.fn());
  const user = userEvent.setup();
  const original = window.fetch;
  try {
    await installMock();
    render(<App search="?mock&item=24" />);
    expect(await screen.findByText("Привезти два вишнёвых пирога в управление")).toBeInTheDocument();
    expect(screen.getByText("Осталось забрать пироги до 11:30.")).toBeInTheDocument();
    expect(await screen.findByText("Заеду в «Дабл Р» и привезу оба к совещанию.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Показать позже" }));
    expect(await screen.findByText("Норма звонила. Оба пирога уже готовы!")).toBeInTheDocument();
  } finally {
    window.fetch = original;
    vi.unstubAllGlobals();
  }
});
