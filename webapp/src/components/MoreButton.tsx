/** «Показать ещё N» под списком; ошибка — «Не получилось. Повторить». */
export function MoreButton({
  state,
  left,
  page,
  onClick,
}: {
  state: "idle" | "busy" | "failed";
  left: number;
  page: number;
  onClick: () => void;
}) {
  return (
    <button className="more" onClick={onClick} disabled={state === "busy"}>
      {state === "busy"
        ? "Загружаю…"
        : state === "failed"
          ? "Не получилось. Повторить"
          : `Показать ещё ${Math.min(left, page)}`}
    </button>
  );
}
