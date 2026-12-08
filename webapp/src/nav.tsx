import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";

import { tg } from "./telegram";

export type Route =
  | { name: "items"; chatId?: number; personId?: number; filterTitle?: string }
  | { name: "item"; id: number }
  | { name: "chats" }
  | { name: "chat"; id: number; anchor?: number }
  | { name: "search"; chatId?: number; chatTitle?: string }
  | { name: "reports" }
  | { name: "report"; id: number }
  | { name: "people" }
  | { name: "person"; id: number };

/** Экран в стеке. Экраны ниже верхнего не размонтируются, только прячутся: после
«Назад» у поиска и списков остаются запрос, вкладка и прокрутка. */
export interface Entry {
  key: number;
  route: Route;
  /** Сколько раз экран снова оказывался сверху после «Назад»: повод обновить данные. */
  reveals: number;
}

interface Nav {
  route: Route;
  stack: Entry[];
  depth: number;
  push(r: Route): void;
  back(): void;
  /** Вкладка нижнего меню: стек начинается заново. */
  reset(r: Route): void;
  /** Окно поверх экрана: «Назад» Telegram закрывает его, а не экран. */
  setOverlay(close: (() => void) | null): void;
}

/** Разделы нижнего меню: у них «Назад» нет. */
const ROOTS = new Set<Route["name"]>(["items", "people", "chats", "search", "reports"]);

const NavContext = createContext<Nav | null>(null);

let nextKey = 1;

export function NavProvider({ start, children }: { start: Route; children: ReactNode }) {
  const [stack, setStack] = useState<Entry[]>(() => [{ key: nextKey++, route: start, reveals: 0 }]);
  const scrolls = useRef<number[]>([]);
  const push = useCallback((r: Route) => {
    setStack((s) => {
      scrolls.current[s.length - 1] = window.scrollY;
      return [...s, { key: nextKey++, route: r, reveals: 0 }];
    });
  }, []);
  const back = useCallback(
    () =>
      setStack((s) => {
        const below = s[s.length - 2];
        if (!below) return s;
        return [...s.slice(0, -2), { ...below, reveals: below.reveals + 1 }];
      }),
    [],
  );
  const reset = useCallback((r: Route) => {
    scrolls.current = [];
    setStack([{ key: nextKey++, route: r, reveals: 0 }]);
  }, []);
  const [overlay, setOverlayState] = useState<{ close: () => void } | null>(null);
  const setOverlay = useCallback(
    (close: (() => void) | null) => setOverlayState(close ? { close } : null),
    [],
  );
  const top = stack[stack.length - 1]!;
  const route = top.route;

  // Новый экран — сверху страницы; после «Назад» — там, где владелец был.
  useLayoutEffect(() => {
    window.scrollTo(0, scrolls.current[stack.length - 1] ?? 0);
    scrolls.current.length = stack.length - 1;
  }, [top.key, stack.length]);

  // Кнопка «Назад» Telegram — когда есть куда возвращаться. Экран открыт из бота
  // (пункт без стека) — «Назад» ведёт к списку пунктов, иначе тупик.
  const deep = stack.length > 1 || !ROOTS.has(route.name);
  useEffect(() => {
    const button = tg()?.BackButton;
    if (!button) return;
    const onBack = overlay
      ? overlay.close
      : !deep
        ? null
        : stack.length > 1
          ? back
          : () => reset({ name: "items" });
    if (!onBack) {
      button.hide();
      return;
    }
    button.show();
    button.onClick(onBack);
    return () => button.offClick(onBack);
  }, [overlay, deep, stack.length, back, reset]);

  const value = useMemo(
    () => ({ route, stack, depth: stack.length, push, back, reset, setOverlay }),
    [route, stack, push, back, reset, setOverlay],
  );
  return <NavContext.Provider value={value}>{children}</NavContext.Provider>;
}

/** Экран сейчас сверху стека (остальные спрятаны, но не размонтированы). */
const ActiveContext = createContext(true);
export const ActiveProvider = ActiveContext.Provider;
export function useActive(): boolean {
  return useContext(ActiveContext);
}

/** Счётчик `Entry.reveals` верхнего экрана для его эффектов загрузки. */
const RevealContext = createContext(0);
export const RevealProvider = RevealContext.Provider;
export function useRevealed(): number {
  return useContext(RevealContext);
}

export function isRoot(r: Route): boolean {
  return ROOTS.has(r.name);
}

export function useNav(): Nav {
  const nav = useContext(NavContext);
  if (!nav) throw new Error("useNav вне NavProvider");
  return nav;
}

/** Пока компонент на экране, «Назад» Telegram вызывает `close`. `close` — стабильный. */
export function useBackButton(close: () => void): void {
  const { setOverlay } = useNav();
  useEffect(() => {
    setOverlay(close);
    return () => setOverlay(null);
  }, [close, setOverlay]);
}
