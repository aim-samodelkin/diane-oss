/** Загрузка не удалась: короткая причина и «Повторить». */
export function LoadError({ onRetry, text = "Не получилось загрузить." }: { onRetry: () => void; text?: string }) {
  return (
    <div className="load-error">
      <p className="hint">{text}</p>
      <button className="btn" onClick={onRetry}>
        Повторить
      </button>
    </div>
  );
}
