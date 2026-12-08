import { useEffect, useState } from "react";

import { api } from "../api";
import { ErrorGate, failureOf } from "../components/ErrorGate";
import type { Failure } from "../components/ErrorGate";
import { ItemRow } from "../components/ItemRow";
import { WeeklyChart } from "../components/WeeklyChart";
import { fmtAgo, fmtDate, fmtNum, plural } from "../format";
import { useMe } from "../me";
import { useNav, useRevealed } from "../nav";
import { openPrivateChat, tg } from "../telegram";
import type { Person, PersonCard, PersonStats, Trend } from "../types";
import { messagesCount } from "./ChatsScreen";

/** Строки статистики за год: подпись и значение. */
export function statFacts(st: PersonStats): [string, string][] {
  const facts: [string, string][] = [];
  if (st.median_gap_days !== null) {
    const d = st.median_gap_days;
    facts.push(["Обычно", `раз в ${fmtNum(d)} ${plural(d, "день", "дня", "дней")}`]);
  }
  const before = st.msgs_prev90 / 3;
  // «было» — в среднем за 30 дней по предыдущим 90
  facts.push(["За 30 дней", `${messagesCount(st.msgs_30d)} (было ${fmtNum(before)})`]);
  facts.push(["За год", messagesCount(st.msgs_365d)]);
  if (st.started_by_me !== null) {
    facts.push(["Начинаю я", `в ${Math.round(st.started_by_me * 100)}% разговоров`]);
  }
  return facts;
}

/** Строка динамики: правило и пороги — на сервере, те же, что в недельной сводке. */
export function trendText(t: Trend): string {
  const now = `${messagesCount(t.msgs_30d)} за 30 дней`;
  return t.down
    ? `Общаетесь реже: ${now}, обычно ${t.usual}`
    : `Общаетесь чаще обычного: ${now}, обычно ${t.usual}`;
}

// как в боте (/people): те же метки и названия
const LABELS: { label: string | null; text: string }[] = [
  { label: null, text: "Без метки" },
  { label: "important", text: "Важный" },
  { label: "ignore", text: "Игнорировать" },
];

const LABEL_HELP: Record<string, string> = {
  none: "Важным станет сам, если вы часто общаетесь.",
  auto: "Уже важный по переписке: часто общаетесь.",
  important: "Слежу, не пропадает ли общение: напомню в недельной сводке.",
  ignore: "Новые разговоры в личном чате не разбираю, в списке «Люди» и в сводках его нет.",
};

export function PersonScreen({ id }: { id: number }) {
  const { tz } = useMe();
  const { push } = useNav();
  const [card, setCard] = useState<PersonCard | null>(null);
  const [failed, setFailed] = useState<Failure | null>(null);
  const [attempt, setAttempt] = useState(0);
  const revealed = useRevealed();
  const [saving, setSaving] = useState(false);
  const [labelFailed, setLabelFailed] = useState(false);

  async function setLabel(label: string | null) {
    if (!card || card.person.label === label) return;
    setSaving(true);
    setLabelFailed(false);
    try {
      const person = await api.post<Person>(`/people/${id}/label`, { label });
      setCard((cur) => (cur ? { ...cur, person } : cur));
      tg()?.HapticFeedback?.notificationOccurred("success");
    } catch {
      setLabelFailed(true);
      tg()?.HapticFeedback?.notificationOccurred("error");
    } finally {
      setSaving(false);
    }
  }

  useEffect(() => {
    let alive = true;
    api
      .get<PersonCard>(`/people/${id}`)
      .then((c) => alive && setCard(c))
      .catch((e: unknown) => alive && setFailed(failureOf(e)));
    return () => {
      alive = false;
    };
    // revealed: вернулись с экрана пункта — открытые пункты могли поменяться
  }, [id, attempt, revealed]);

  if (failed) {
    return (
      <ErrorGate
        failure={failed}
        missingTitle="Человек не найден"
        missingText="Вернись к списку людей."
        onRetry={() => {
          setFailed(null);
          setAttempt((a) => a + 1);
        }}
      />
    );
  }
  if (!card) {
    return (
      <main className="screen" aria-busy="true">
        <div className="item-head">
          <div className="skeleton tall" style={{ width: "50%" }} />
          <div className="skeleton" />
        </div>
      </main>
    );
  }
  const { person, weeks, items } = card;
  const stats = card.stats ?? null;
  const memory = card.card ?? null;
  // со статистикой число за 30 дней показываем в ней: иначе два разных числа
  const headLine = [
    person.username ? `@${person.username}` : null,
    stats ? null : `${messagesCount(person.messages_30d)} за 30 дней`,
    person.last_contact ? `последний раз ${fmtAgo(person.last_contact, tz)}` : null,
  ].filter((x) => x !== null);
  const change = card.trend ?? null;
  return (
    <main className="screen">
      <header className="item-head">
        <h1 className="item-text">{person.name}</h1>
        <p className="item-seen hint">{headLine.join(" · ")}</p>
        {change ? <p className={change.down ? "trend down" : "trend"}>{trendText(change)}</p> : null}
        <div className="person-actions">
          <button className="btn" onClick={() => push({ name: "chat", id: person.chat_id })}>
            Переписка
          </button>
          {person.username ? (
            <button className="btn" onClick={() => openPrivateChat(`https://t.me/${person.username}`)}>
              В Telegram
            </button>
          ) : null}
        </div>
      </header>
      <section className="section" aria-labelledby="memory-head">
        <h2 className="section-head" id="memory-head">
          Кто это
        </h2>
        <div className="section-body">
          {memory ? (
            <p className="memory-text">{memory.text}</p>
          ) : (
            <p className="memory-text hint">Карточки пока нет: соберу её, когда разберу ваши разговоры.</p>
          )}
        </div>
        {memory ? (
          <p className="section-foot">
            Карточка от {fmtDate(memory.updated_at, tz)}, обновляется по новым разговорам.
          </p>
        ) : null}
      </section>
      <section className="section" aria-labelledby="person-items">
        <h2 className="section-head" id="person-items">
          Открытые пункты · {person.open_items}
        </h2>
        <div className="section-body list">
          {items.length ? (
            <ul className="rows">
              {items.map((i) => (
                <ItemRow key={i.id} item={i} showType />
              ))}
            </ul>
          ) : (
            <p className="hint empty">Между вами ничего не висит.</p>
          )}
        </div>
        {items.length ? (
          <button
            className="more"
            onClick={() => push({ name: "items", personId: person.id, filterTitle: person.name })}
          >
            Открыть в «Пунктах»
          </button>
        ) : null}
      </section>
      <section className="section" aria-labelledby="chart-head">
        <h2 className="section-head" id="chart-head">
          Как часто общаемся · по неделям
        </h2>
        <div className="section-body">
          <WeeklyChart weeks={weeks} name={person.name.split(" ")[0] ?? person.name} />
          {stats ? (
            <dl className="facts">
              {statFacts(stats).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="hint facts-empty">Статистика за год появится после ночного пересчёта.</p>
          )}
        </div>
      </section>
      <section className="section" aria-labelledby="person-label">
        <h2 className="section-head" id="person-label">
          Метка
        </h2>
        <div className="segmented wide" role="group" aria-label="Метка человека">
          {LABELS.map((l) => (
            <button
              key={l.text}
              aria-pressed={(person.label ?? null) === l.label}
              disabled={saving}
              onClick={() => void setLabel(l.label)}
            >
              {l.text}
            </button>
          ))}
        </div>
        <p className="section-foot" role={labelFailed ? "alert" : undefined}>
          {labelFailed
            ? "Не получилось поменять метку. Попробуй ещё раз."
            : LABEL_HELP[person.label ?? (person.important ? "auto" : "none")]}
        </p>
      </section>
    </main>
  );
}
