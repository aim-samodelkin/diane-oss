import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import "./styles.css";

async function start(): Promise<void> {
  // Выдуманные данные для правки интерфейса вне Telegram: `pnpm dev`, адрес с `?mock`.
  // В сборку не попадает: import.meta.env.DEV в production — false.
  if (import.meta.env.DEV && window.location.search.includes("mock")) {
    const { installMock } = await import("./dev/mock");
    await installMock();
  }
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void start();
