import type { Week } from "../types";

const MONTHS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
const BAR = 10;
const GAP = 4;
const H = 96;

/** Частота общения по неделям: столбик — неделя, снизу его сообщения, сверху мои. */
export function WeeklyChart({ weeks, name }: { weeks: Week[]; name: string }) {
  const max = Math.max(1, ...weeks.map((w) => w.theirs + w.mine));
  const total = weeks.reduce((n, w) => n + w.theirs + w.mine, 0);
  const width = weeks.length * (BAR + GAP) - GAP;
  const h = (n: number) => Math.round((n / max) * H);
  // подпись месяца — у первой недели, которая начинается в этом месяце
  const labels = weeks.map(
    (w, k) =>
      Number(w.week.slice(8, 10)) <= 7 &&
      (k === 0 || w.week.slice(5, 7) !== weeks[k - 1]?.week.slice(5, 7)),
  );
  return (
    <figure className="chart">
      <svg
        viewBox={`0 0 ${width} ${H + 18}`}
        role="img"
        aria-label={`Сообщений за ${weeks.length} недель: ${total}, больше всего — ${max} в неделю`}
      >
        <line x1="0" x2={width} y1={H + 0.5} y2={H + 0.5} className="chart-axis" />
        {weeks.map((w, k) => {
          const x = k * (BAR + GAP);
          const theirs = h(w.theirs);
          const mine = h(w.theirs + w.mine) - theirs;
          const month = Number(w.week.slice(5, 7)) - 1;
          const label = labels[k];
          return (
            <g key={w.week} data-week={w.week} data-height={theirs + mine}>
              {theirs ? (
                <rect x={x} y={H - theirs} width={BAR} height={theirs} rx="2" className="bar-theirs" />
              ) : null}
              {mine ? (
                <rect x={x} y={H - theirs - mine} width={BAR} height={mine} rx="2" className="bar-mine" />
              ) : null}
              {label ? (
                <text x={x} y={H + 14} className="chart-label">
                  {MONTHS[month]}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
      <figcaption className="chart-legend">
        <span>
          <i className="bar-theirs" /> {name}
        </span>
        <span>
          <i className="bar-mine" /> Я
        </span>
      </figcaption>
    </figure>
  );
}
