import type { ReactNode } from "react";

import { fmtDate } from "../format";
import { tg } from "../telegram";
import type { AskAnswer, AskSource } from "../types";
import type { Failure } from "./ErrorGate";
import { LoadError } from "./LoadError";

export type AskState =
  | { kind: "idle" }
  | { kind: "busy"; question: string }
  | { kind: "done"; question: string; answer: AskAnswer }
  | { kind: "failed"; question: string; failure: Failure };

/** Только ссылки на сообщения в Telegram: всё остальное не открываем. */
const TG_LINK = /^https:\/\/t\.me\//;

/** Метки `[n]` в тексте ответа — маленькие номера источников, пробел перед меткой
убираем. Метка без такого источника («[2024]») остаётся текстом. Только текст, без HTML. */
function AnswerText({ text, known }: { text: string; known: Set<number> }) {
  const out: ReactNode[] = [];
  const re = /\[(\d+)\]/g;
  let last = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (!known.has(Number(m[1]))) continue;
    const before = text.slice(last, m.index).replace(/[ \t]+$/, "");
    if (before) out.push(before);
    out.push(
      <sup className="ask-ref" key={m.index}>
        <span className="sr-only"> источник </span>
        {m[1]}
      </sup>,
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return <p className="ask-text">{out}</p>;
}

function SourceRow({ s, tz }: { s: AskSource; tz: string }) {
  const title = `${s.n}. ${s.chat_title}, ${fmtDate(s.at, tz)}`;
  const link = s.link && TG_LINK.test(s.link) ? s.link : null;
  if (link) {
    return (
      <button className="row" onClick={() => tg()?.openTelegramLink(link)}>
        <span className="row-title">{title}</span>
        <span className="row-meta">
          <span className="row-type">Открыть в Telegram</span>
        </span>
      </button>
    );
  }
  return (
    <div className="row">
      <span className="row-title">{title}</span>
      {s.quote ? <span className="hit-text hint">«{s.quote}»</span> : null}
    </div>
  );
}

/** Ответ Дайаны на экране поиска: текст с номерами и источники под ним. Обёртка —
постоянная живая область: готовый ответ скринридер прочитает сам. */
export function AskCard({ state, tz, onRetry }: { state: AskState; tz: string; onRetry: () => void }) {
  return (
    <div className="ask" role="status" aria-live="polite">
      {state.kind === "idle" ? null : <AskBody state={state} tz={tz} onRetry={onRetry} />}
    </div>
  );
}

function AskBody({
  state,
  tz,
  onRetry,
}: {
  state: Exclude<AskState, { kind: "idle" }>;
  tz: string;
  onRetry: () => void;
}) {
  const head = (
    <>
      <h2 className="section-head" id="ask-head">
        Ответ Дайаны
      </h2>
      <p className="ask-question">{state.question}</p>
    </>
  );
  if (state.kind === "busy") {
    return (
      <section className="section" aria-labelledby="ask-head" aria-busy="true">
        {head}
        <div className="section-body">
          <span className="sr-only">Думаю…</span>
          <div className="skeleton" aria-hidden="true" />
          <div className="skeleton" aria-hidden="true" style={{ width: "60%" }} />
        </div>
      </section>
    );
  }
  if (state.kind === "failed") {
    return (
      <section className="section" aria-labelledby="ask-head">
        {head}
        <div className="section-body">
          {state.failure === "expired" ? (
            <p className="hint">Сессия устарела. Закрой окно и открой Дайану заново из бота.</p>
          ) : (
            <LoadError text="Не получилось спросить." onRetry={onRetry} />
          )}
        </div>
      </section>
    );
  }
  const { answer, sources, fallback } = state.answer;
  const known = new Set(sources.map((x) => x.n));
  return (
    <>
      <section className="section" aria-labelledby="ask-head">
        {head}
        <div className="section-body">
          {fallback ? <p className="hint ask-text">{answer}</p> : <AnswerText text={answer} known={known} />}
        </div>
      </section>
      {sources.length > 0 ? (
        <section className="section" aria-labelledby="ask-sources">
          <h2 className="section-head" id="ask-sources">
            {fallback ? "Нашла в переписке" : "Источники"}
          </h2>
          <div className="section-body list">
            <ul className="rows">
              {sources.map((s) => (
                <li key={s.n}>
                  <SourceRow s={s} tz={tz} />
                </li>
              ))}
            </ul>
          </div>
        </section>
      ) : null}
    </>
  );
}
