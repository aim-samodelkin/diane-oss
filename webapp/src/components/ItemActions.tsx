import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import { useActive } from "../nav";
import { tg } from "../telegram";
import type { Action, ActionResult, Item } from "../types";

const DONE_TEXT: Record<Action, string> = {
  archive: "В архиве",
  done: "Отметила: сделано",
  cancel: "Отменила",
  wrong: "Поняла, это не пункт",
  undo: "Вернула в открытые",
  snooze: "Отложила",
};

const SNOOZE = [
  { days: 1, label: "Завтра" },
  { days: 3, label: "3 дня" },
  { days: 7, label: "Неделя" },
];

/** Кнопки пункта, как в боте. Каждое нажатие пишет feedback на сервере. */
export function ItemActions({ item, onChange }: { item: Item; onChange: (i: Item) => void }) {
  const [busy, setBusy] = useState(false);
  const [snoozing, setSnoozing] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const active = useActive();
  const main = tg()?.MainButton;
  const canDone = item.status === "open" || item.status === "snoozed";
  // «Сделано» — нативная кнопка Telegram внизу, под большой палец; без неё — в ряду
  const native = Boolean(main) && canDone && !snoozing;
  const onMain = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (!main) return;
    if (!native || !active) {
      main.hide();
      return;
    }
    const click = () => onMain.current();
    // кнопка общая на все экраны: спиннер от другого экрана снимаем
    main.hideProgress();
    main.enable();
    main.setText("Сделано");
    main.show();
    main.onClick(click);
    return () => {
      main.offClick(click);
      main.hide();
    };
  }, [main, native, active]);

  useEffect(() => {
    if (!main || !native || !active) return;
    if (busy) {
      main.disable();
      main.showProgress(false);
    } else {
      main.hideProgress();
      main.enable();
    }
  }, [main, native, active, busy]);

  async function act(action: Action, snooze_days?: number) {
    setBusy(true);
    setNote(null);
    try {
      const body = snooze_days ? { action, snooze_days } : { action };
      const r = await api.post<ActionResult>(`/items/${item.id}/action`, body);
      onChange(r.item);
      setSnoozing(false);
      if (r.conflict) {
        setNote("Уже есть такой открытый пункт");
        tg()?.HapticFeedback?.notificationOccurred("warning");
      } else {
        setNote(r.changed ? DONE_TEXT[action] : "Уже отмечено");
        tg()?.HapticFeedback?.notificationOccurred("success");
      }
    } catch {
      setNote("Не получилось. Попробуй ещё раз.");
      tg()?.HapticFeedback?.notificationOccurred("error");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    onMain.current = () => void act("done");
  });

  let buttons: React.ReactNode;
  if (snoozing) {
    buttons = (
      <>
        {SNOOZE.map((s) => (
          <button key={s.days} className="btn" disabled={busy} onClick={() => act("snooze", s.days)}>
            {s.label}
          </button>
        ))}
        <button className="btn ghost" disabled={busy} onClick={() => setSnoozing(false)}>
          Отмена
        </button>
      </>
    );
  } else if (item.status === "open" || item.status === "snoozed") {
    buttons = (
      <>
        {native ? null : (
          <button className="btn primary" disabled={busy} onClick={() => act("done")}>
            Сделано
          </button>
        )}
        <button className="btn" disabled={busy} onClick={() => setSnoozing(true)}>
          Отложить
        </button>
        <button className="btn" disabled={busy} onClick={() => act("cancel")}>
          Отменить
        </button>
        <button className="btn" disabled={busy} onClick={() => act("archive")}>
          В архив
        </button>
        {item.status === "snoozed" ? (
          <button className="btn" disabled={busy} onClick={() => act("undo")}>
            Вернуть
          </button>
        ) : (
          <button className="btn" disabled={busy} onClick={() => act("wrong")}>
            Не то
          </button>
        )}
      </>
    );
  } else {
    buttons = (
      <button className="btn" disabled={busy} onClick={() => act("undo")}>
        Вернуть
      </button>
    );
  }

  return (
    <div className="actions" role="group" aria-label="Что сделать с пунктом">
      {note ? (
        <p className="actions-note" role="status">
          {note}
        </p>
      ) : null}
      {snoozing ? <p className="actions-note">Отложить на сколько?</p> : null}
      <div className="actions-row">{buttons}</div>
    </div>
  );
}
