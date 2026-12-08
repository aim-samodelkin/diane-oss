import { useEffect, useState } from "react";

import { api } from "../api";
import { LoadError } from "../components/LoadError";
import { fmtDay, fmtWeek } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import type { ReportsPage } from "../types";

export function ReportsScreen() {
  const { tz } = useMe();
  const { push } = useNav();
  const [page, setPage] = useState<ReportsPage | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    api
      .get<ReportsPage>("/reports?offset=0&limit=60")
      .then((p) => alive && setPage(p))
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
    };
  }, [attempt]);

  return (
    <main className="screen with-tabbar">
      <section className="section">
        <h1 className="section-head">Итоги и сводки{page ? ` · ${page.total}` : ""}</h1>
        <div className="section-body list">
          {failed ? (
            <LoadError
              onRetry={() => {
                setFailed(false);
                setAttempt((a) => a + 1);
              }}
            />
          ) : !page ? (
            <div aria-busy="true">
              <div className="skeleton" />
              <div className="skeleton" style={{ width: "60%" }} />
            </div>
          ) : page.reports.length === 0 ? (
            <p className="hint empty">Итогов ещё нет. Первый придёт в 21:00.</p>
          ) : (
            <ul className="rows">
              {page.reports.map((r) => (
                <li key={r.id}>
                  <button className="row" onClick={() => push({ name: "report", id: r.id })}>
                    <span className="row-title">
                      {r.kind === "weekly"
                        ? `Неделя ${fmtWeek(r.window_end, tz)}`
                        : fmtDay(r.window_end, tz)}
                    </span>
                    <span className="row-meta">
                      {r.item_ids.length ? <span>пунктов: {r.item_ids.length}</span> : <span>без пунктов</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </main>
  );
}
