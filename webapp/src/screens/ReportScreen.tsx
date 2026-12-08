import { useEffect, useState } from "react";

import { api } from "../api";
import { ErrorGate, failureOf } from "../components/ErrorGate";
import type { Failure } from "../components/ErrorGate";
import { fmtDay, fmtWeek } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import { TgHtml } from "../tghtml";
import type { Report } from "../types";

/** Итог дня как в боте: текст и номера пунктов; номер открывает экран пункта. */
export function ReportScreen({ id }: { id: number }) {
  const { tz } = useMe();
  const { push } = useNav();
  const [report, setReport] = useState<Report | null>(null);
  const [failed, setFailed] = useState<Failure | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    api
      .get<Report>(`/reports/${id}`)
      .then((r) => alive && setReport(r))
      .catch((e: unknown) => alive && setFailed(failureOf(e)));
    return () => {
      alive = false;
    };
  }, [id, attempt]);

  if (failed) {
    return (
      <ErrorGate
        failure={failed}
        missingTitle="Итог не найден"
        missingText="Вернись к списку итогов."
        onRetry={() => {
          setFailed(null);
          setAttempt((a) => a + 1);
        }}
      />
    );
  }
  if (!report) {
    return (
      <main className="screen" aria-busy="true">
        <div className="item-head">
          <div className="skeleton tall" style={{ width: "50%" }} />
          <div className="skeleton" />
          <div className="skeleton" />
        </div>
      </main>
    );
  }
  return (
    <main className="screen">
      <article
        className="item-head report"
        aria-label={
          report.kind === "weekly"
            ? `Сводка за неделю ${fmtWeek(report.window_end, tz)}`
            : `Итог за ${fmtDay(report.window_end, tz)}`
        }
      >
        <TgHtml html={report.text} />
      </article>
      {report.item_ids.length ? (
        <section className="section">
          <h2 className="section-head">Пункты по номерам</h2>
          <div className="numbers">
            {report.item_ids.map((itemId, k) => (
              <button
                key={itemId}
                className="btn"
                aria-label={`Пункт ${k + 1}`}
                onClick={() => push({ name: "item", id: itemId })}
              >
                {k + 1}
              </button>
            ))}
          </div>
        </section>
      ) : null}
    </main>
  );
}
