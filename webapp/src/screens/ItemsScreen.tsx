import { useCallback, useEffect, useState } from "react";

import { api, withOffset } from "../api";
import { FilterSheet } from "../components/FilterSheet";
import type { ItemsFilter } from "../components/FilterSheet";
import { Icon } from "../components/Icon";
import { ItemRow } from "../components/ItemRow";
import { LoadError } from "../components/LoadError";
import { MoreButton } from "../components/MoreButton";
import { Toast } from "../components/Toast";
import type { ToastData } from "../components/Toast";
import { dueGroup, todayIn } from "../format";
import type { DueGroup } from "../format";
import { useMe } from "../me";
import { useRevealed } from "../nav";
import { tg } from "../telegram";
import type { ActionResult, Item, ItemsCounts, ItemsPage } from "../types";

const PAGE = 30;

const TABS = [
  { key: "focus", label: "Сейчас" },
  { key: "unanswered", label: "Без ответа" },
  { key: "mine", label: "Я обещал" },
  { key: "wait", label: "Меня просят" },
  { key: "theirs", label: "Мне обещали" },
  { key: "all", label: "Все" },
] as const;

type Tab = (typeof TABS)[number]["key"];

const GROUPS: { key: DueGroup; label: string }[] = [
  { key: "overdue", label: "Просрочено" },
  { key: "today", label: "Сегодня" },
  { key: "later", label: "Дальше" },
  { key: "none", label: "Без срока" },
  { key: "snoozed", label: "Отложено" },
];

interface Props {
  chatId?: number;
  personId?: number;
  /** Подпись фильтра: название чата или имя человека. */
  filterTitle?: string;
}

function scope(f: ItemsFilter | null): string {
  if (!f) return "";
  return f.kind === "chat" ? `chat_id=${f.id}` : `person_id=${f.id}`;
}

function query(tab: Tab, closed: boolean, archived: boolean, f: ItemsFilter | null, offset: number): string {
  const s = scope(f);
  return `/items?tab=${tab}&closed=${closed}${archived ? "&archived=true" : ""}${s ? `&${s}` : ""}&offset=${offset}&limit=${PAGE}`;
}

let toastIds = 1;

export function ItemsScreen({ chatId, personId, filterTitle }: Props) {
  const start: ItemsFilter | null =
    chatId !== undefined
      ? { kind: "chat", id: chatId, title: filterTitle ?? "Чат" }
      : personId !== undefined
        ? { kind: "person", id: personId, title: filterTitle ?? "Человек" }
        : null;
  const { tz } = useMe();
  // пункты одного чата или человека — сразу все типы
  const [tab, setTab] = useState<Tab>(start ? "all" : "focus");
  const revealed = useRevealed();
  const [status, setStatus] = useState<"open" | "closed" | "archived">("open");
  const closed = status === "closed";
  const archived = status === "archived";
  const [filter, setFilter] = useState(start);
  const [picking, setPicking] = useState(false);
  const [attempt, setAttempt] = useState(0);
  /** Перезагрузить список: после «Отменить» пункт снова открыт, его место — в порядке сервера. */
  const [reload, setReload] = useState(0);
  const key = query(tab, closed, archived, filter, 0);
  const [data, setData] = useState<{ key: string; items: Item[]; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // состояние «Показать ещё» — для своего списка; сменился список — снова idle
  const [moreAt, setMoreAt] = useState<{ key: string; state: "busy" | "failed" } | null>(null);
  const more = moreAt?.key === key ? moreAt.state : "idle";
  const [counts, setCounts] = useState<ItemsCounts | null>(null);
  const [countsTick, setCountsTick] = useState(0);
  /** «Сделано» отправлено, ответа ещё нет: строку прячем сразу. После ответа пункт
  уходит из `data` (и из счёта страниц для «Показать ещё») или возвращается. */
  const [hidden, setHidden] = useState<ReadonlySet<number>>(new Set());
  const [toast, setToast] = useState<ToastData | null>(null);
  const closeToast = useCallback(() => setToast(null), []);
  const closeSheet = useCallback(() => setPicking(false), []);

  useEffect(() => {
    let alive = true;
    api
      .get<ItemsPage>(key)
      .then((p) => {
        if (!alive) return;
        setData({ key, items: p.items, total: p.total });
      })
      .catch(() => alive && setError(`${key}#${attempt}`));
    return () => {
      alive = false;
    };
    // revealed: вернулись с экрана пункта — статус мог поменяться
  }, [key, revealed, attempt, reload]);

  const countsKey = scope(filter);
  useEffect(() => {
    let alive = true;
    api
      .get<ItemsCounts>(`/items/counts${countsKey ? `?${countsKey}` : ""}`)
      .then((c) => alive && setCounts(c))
      .catch(() => alive && setCounts(null));
    return () => {
      alive = false;
    };
  }, [countsKey, revealed, countsTick]);

  async function loadMore() {
    if (!data) return;
    // ответ мог прийти после смены вкладки: тогда его выбрасываем
    const k = data.key;
    setMoreAt({ key: k, state: "busy" });
    try {
      const p = await api.get<ItemsPage>(withOffset(k, data.items.length));
      setData((cur) =>
        cur?.key === k ? { key: k, items: [...cur.items, ...p.items], total: p.total } : cur,
      );
      setMoreAt(null);
    } catch {
      setMoreAt({ key: k, state: "failed" });
    }
  }

  function show(id: number, on: boolean) {
    setHidden((h) => {
      const next = new Set(h);
      if (on) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function act(item: Item, action: "done" | "undo"): Promise<boolean> {
    try {
      await api.post<ActionResult>(`/items/${item.id}/action`, { action });
      setCountsTick((t) => t + 1);
      return true;
    } catch {
      return false;
    }
  }

  async function markDone(item: Item) {
    show(item.id, false);
    const haptic = tg()?.HapticFeedback;
    if (await act(item, "done")) {
      // убираем из загруженного: иначе «Показать ещё» начнёт со сдвигом и пропустит пункты
      setData((cur) =>
        cur && cur.items.some((i) => i.id === item.id)
          ? { ...cur, items: cur.items.filter((i) => i.id !== item.id), total: cur.total - 1 }
          : cur,
      );
      show(item.id, true);
      haptic?.notificationOccurred("success");
      setToast({
        id: toastIds++,
        text: `Сделано: ${item.text}`,
        undo: () => {
          void act(item, "undo").then((ok) => {
            if (ok) setReload((r) => r + 1);
            else setToast({ id: toastIds++, text: "Не получилось вернуть пункт" });
          });
        },
      });
    } else {
      show(item.id, true);
      haptic?.notificationOccurred("error");
      setToast({ id: toastIds++, text: "Не получилось отметить. Попробуй ещё раз." });
    }
  }

  function pick(f: ItemsFilter | null) {
    setFilter(f);
    // С человеком или чатом открываем все пункты.
    setTab(f || status !== "open" ? "all" : "focus");
    setPicking(false);
  }

  const ready = data?.key === key ? data : null;
  // ошибка — только у этой попытки: после «Повторить» снова скелетон
  const failed = error === `${key}#${attempt}` && !ready;
  const visible = ready ? ready.items.filter((i) => !hidden.has(i.id)) : [];
  const total = ready ? ready.total - (ready.items.length - visible.length) : 0;
  const left = ready ? ready.total - ready.items.length : 0;
  const today = todayIn(tz);
  const groups = archived
    ? [{ key: "archived", label: "В архиве", items: visible }]
    : closed
    ? [{ key: "closed", label: "Закрытые", items: visible }]
    : GROUPS.map((g) => ({
        ...g,
        items: visible.filter((i) => dueGroup(i.due_date, today, i.status === "snoozed") === g.key),
      }));
  // в заголовке группы — сколько всего, а не сколько загружено (счётчики с сервера)
  const groupCount = (g: string): number | undefined => {
    if (status !== "open" || tab === "focus" || tab === "unanswered") return undefined;
    if (g === "overdue" || g === "today") return counts?.[tab][g];
    return undefined;
  };
  const showType = tab !== "mine" && tab !== "theirs";

  return (
    <main className="screen with-tabbar">
      <div className="tabs" role="tablist" aria-label="Какие пункты">
        {TABS.map((t) => {
          const special = t.key === "focus" || t.key === "unanswered";
          if (special && status !== "open") return null;
          const n = special || archived ? undefined : counts?.[t.key]?.open;
          return (
            <button
              key={t.key}
              role="tab"
              aria-selected={tab === t.key}
              aria-label={n ? `${t.label} ${n}` : undefined}
              className="tab-pill"
              onClick={(e) => {
                e.currentTarget.scrollIntoView?.({ inline: "nearest", block: "nearest" });
                if (tab !== t.key) tg()?.HapticFeedback?.selectionChanged?.();
                setTab(t.key);
              }}
            >
              {t.label}
              {n ? <span className="tab-count">{n}</span> : null}
            </button>
          );
        })}
      </div>
      <div className="filters">
        <div className="segmented" role="group" aria-label="Статус">
          <button aria-pressed={status === "open"} onClick={() => setStatus("open")}>
            Открытые
          </button>
          <button
            aria-pressed={closed}
            onClick={() => {
              if (tab === "focus" || tab === "unanswered") setTab("all");
              setStatus("closed");
            }}
          >
            Закрытые
          </button>
          <button
            aria-pressed={archived}
            onClick={() => {
              if (tab === "focus" || tab === "unanswered") setTab("all");
              setStatus("archived");
            }}
          >
            Архив
          </button>
        </div>
        {filter ? (
          <button
            className="chip"
            aria-label={`Убрать фильтр: ${filter.title}`}
            onClick={() => pick(null)}
          >
            <span className="chip-text">{filter.title}</span> <Icon name="close" size={16} />
          </button>
        ) : (
          <button className="chip quiet" onClick={() => setPicking(true)}>
            <Icon name="filter" size={16} /> Фильтр
          </button>
        )}
      </div>
      {archived ? (
        <p className="hint">Эти пункты не входят в счётчики и напоминания. Открой карточку, чтобы вернуть дело.</p>
      ) : tab === "theirs" && !closed ? (
        <p className="hint">Новые обещания других людей ищи в архиве.</p>
      ) : null}
      {tab === "focus" ? (
        <p className="hint">Свежие дела, ближайшие сроки и срочные просрочки. Остальное — во вкладке «Все».</p>
      ) : null}
      {tab === "unanswered" ? (
        <p className="hint">Личные вопросы и просьбы, после которых ты не писал в этот чат.</p>
      ) : null}
      {failed ? (
        <section className="section">
          <div className="section-body list">
            <LoadError onRetry={() => setAttempt((a) => a + 1)} />
          </div>
        </section>
      ) : !ready ? (
        <section className="section">
          <div className="section-body list" aria-busy="true">
            <div className="skeleton" />
            <div className="skeleton" style={{ width: "60%" }} />
            <div className="skeleton" />
          </div>
        </section>
      ) : total === 0 ? (
        <section className="section">
          <div className="section-body list">
            <p className="hint empty">
              {archived ? "Архив пуст." : closed
                ? "Закрытых пунктов нет."
                : tab === "focus" ? "Сейчас дел нет. Проверь вкладку «Без ответа»."
                : tab === "unanswered" ? "Личных чатов без ответа нет."
                : "Открытых пунктов нет. Новые появятся после разбора переписки."}
            </p>
          </div>
        </section>
      ) : (
        groups
          .filter((g) => g.items.length > 0)
          .map((g) => (
            <section className="section" key={g.key} aria-labelledby={`group-${g.key}`}>
              <h2 className={`section-head${g.key === "overdue" ? " danger" : ""}`} id={`group-${g.key}`}>
                {g.label}
                {groupCount(g.key) ? ` · ${groupCount(g.key)}` : ""}
              </h2>
              <div className="section-body list">
                <ul className="rows">
                  {g.items.map((i) => (
                    <ItemRow
                      key={i.id}
                      item={i}
                      showType={showType}
                      onDone={status !== "open" ? undefined : (it) => void markDone(it)}
                    />
                  ))}
                </ul>
              </div>
            </section>
          ))
      )}
      {left > 0 ? (
        <MoreButton state={more} left={left} page={PAGE} onClick={() => void loadMore()} />
      ) : null}
      <Toast toast={toast} onClose={closeToast} />
      {picking ? <FilterSheet onPick={pick} onClose={closeSheet} /> : null}
    </main>
  );
}
