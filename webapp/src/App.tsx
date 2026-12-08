import { useEffect, useState } from "react";
import type { ReactNode } from "react";

import { ApiError, api, startItemId } from "./api";
import type { Me } from "./me";
import { MeContext } from "./me";
import type { Route } from "./nav";
import { ActiveProvider, NavProvider, RevealProvider, isRoot, useNav } from "./nav";
import { TabBar } from "./components/TabBar";
import { ChatScreen } from "./screens/ChatScreen";
import { ChatsScreen } from "./screens/ChatsScreen";
import { ItemScreen } from "./screens/ItemScreen";
import { ItemsScreen } from "./screens/ItemsScreen";
import { PeopleScreen } from "./screens/PeopleScreen";
import { PersonScreen } from "./screens/PersonScreen";
import { ReportScreen } from "./screens/ReportScreen";
import { ReportsScreen } from "./screens/ReportsScreen";
import { SearchScreen } from "./screens/SearchScreen";
import { tg } from "./telegram";

type Boot = { state: "loading" } | { state: "ready"; me: Me } | { state: "gate"; gate: Gate };
type Gate = "outside" | "expired" | "error";

const GATES: Record<Gate, { title: string; text: string }> = {
  outside: {
    title: "Открой Дайану из Telegram",
    text: "Здесь показываю переписку, поэтому пускаю только через бота твоего экземпляра.",
  },
  expired: {
    title: "Сессия устарела",
    text: "Закрой это окно и открой Дайану заново из бота.",
  },
  error: {
    title: "Не получилось загрузить",
    text: "Сервер не ответил. Попробуй открыть Дайану заново чуть позже.",
  },
};

export function GateScreen({ gate }: { gate: Gate }) {
  const { title, text } = GATES[gate];
  return (
    <main className="gate">
      <h1>{title}</h1>
      <p>{text}</p>
    </main>
  );
}

function screenFor(route: Route): ReactNode {
  switch (route.name) {
    case "item":
      return <ItemScreen id={route.id} />;
    case "chat":
      return <ChatScreen id={route.id} anchor={route.anchor} />;
    case "person":
      return <PersonScreen id={route.id} />;
    case "people":
      return <PeopleScreen />;
    case "report":
      return <ReportScreen id={route.id} />;
    case "reports":
      return <ReportsScreen />;
    case "search":
      return <SearchScreen chatId={route.chatId} chatTitle={route.chatTitle} />;
    case "chats":
      return <ChatsScreen />;
    case "items":
      return (
        <ItemsScreen chatId={route.chatId} personId={route.personId} filterTitle={route.filterTitle} />
      );
  }
}

/** Весь стек экранов: видим только верхний, остальные спрятаны и помнят состояние. */
function Screens() {
  const { stack } = useNav();
  const top = stack.length - 1;
  const current = stack[top]!;
  return (
    <>
      {stack.map((e, k) => (
        <div key={e.key} hidden={k !== top}>
          <ActiveProvider value={k === top}>
            <RevealProvider value={e.reveals}>{screenFor(e.route)}</RevealProvider>
          </ActiveProvider>
        </div>
      ))}
      {isRoot(current.route) ? <TabBar /> : null}
    </>
  );
}

export function App({ search = window.location.search }: { search?: string }) {
  const [boot, setBoot] = useState<Boot>(() =>
    tg()?.initData ? { state: "loading" } : { state: "gate", gate: "outside" },
  );

  useEffect(() => {
    const app = tg();
    if (!app?.initData) return;
    app.ready();
    app.expand();
    // фон страницы — secondary_bg, как у списков в Telegram: шапка и фон окна тоже
    app.setHeaderColor?.("secondary_bg_color");
    app.setBackgroundColor?.("secondary_bg_color");
    api
      .get<Me>("/me")
      .then((me) => setBoot({ state: "ready", me }))
      .catch((e: unknown) => {
        const gate = e instanceof ApiError && e.status === 401 ? "expired" : "error";
        setBoot({ state: "gate", gate });
      });
  }, []);

  if (boot.state === "gate") return <GateScreen gate={boot.gate} />;
  if (boot.state === "loading") return <div className="gate" aria-busy="true" />;
  const itemId = startItemId(search);
  const start: Route = itemId === null ? { name: "items" } : { name: "item", id: itemId };
  return (
    <MeContext.Provider value={boot.me}>
      <NavProvider start={start}>
        <Screens />
      </NavProvider>
    </MeContext.Provider>
  );
}
