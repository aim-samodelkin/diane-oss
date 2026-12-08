import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";

import { telegram } from "./test/helpers";
import { TgHtml } from "./tghtml";

test("renders telegram html safely", () => {
  const html =
    "<b>Главное</b>\n1. Пришлю &lt;img src=x onerror=alert(1)&gt; <i>завтра</i>" +
    '<script>alert(2)</script><img src=x onerror="alert(3)"><a href="javascript:alert(4)">ссылка</a>';
  const { container } = render(<TgHtml html={html} />);
  expect(container.querySelector("b")).toHaveTextContent("Главное");
  expect(container.querySelector("i")).toHaveTextContent("завтра");
  expect(container.querySelector("script, img, a")).toBeNull();
  expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument();
  expect(container.textContent).not.toContain("alert(2)");
  expect(screen.getByText("ссылка")).toBeInTheDocument();
});

test("telegram links open inside telegram", async () => {
  const app = telegram();
  const user = userEvent.setup();
  render(<TgHtml html='Смотри <a href="https://t.me/c/1/2">сообщение</a>' />);
  await user.click(screen.getByRole("link", { name: "сообщение" }));
  expect(app.openTelegramLink).toHaveBeenCalledWith("https://t.me/c/1/2");
});

test("keeps line breaks", () => {
  const { container } = render(<TgHtml html={"раз\nдва"} />);
  // переносы строк остаются в тексте, их показывает white-space: pre-wrap в .tg-html
  expect(container.querySelector(".tg-html")?.textContent).toBe("раз\nдва");
});
