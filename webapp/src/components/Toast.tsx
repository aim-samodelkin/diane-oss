import { useEffect } from "react";

export interface ToastData {
  /** Новый тост с тем же текстом — новый `id`: таймер начинается заново. */
  id: number;
  text: string;
  undo?: () => void;
}

const SHOW_MS = 5000;

/** Плашка над нижним меню: что случилось и «Отменить». Через 5 с прячется. */
export function Toast({ toast, onClose }: { toast: ToastData | null; onClose: () => void }) {
  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(onClose, SHOW_MS);
    return () => window.clearTimeout(t);
  }, [toast, onClose]);

  return (
    <div className="toast-slot" aria-live="polite">
      {toast ? (
        <div className="toast" role="status" key={toast.id}>
          <span className="toast-text">{toast.text}</span>
          {toast.undo ? (
            <button
              className="toast-undo"
              onClick={() => {
                toast.undo?.();
                onClose();
              }}
            >
              Отменить
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
