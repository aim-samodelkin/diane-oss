// Telegram WebApp из https://telegram.org/js/telegram-web-app.js.
// Типы — только на поля, которыми пользуемся.

export interface BackButton {
  show(): void;
  hide(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
}

export interface MainButton {
  setText(text: string): void;
  show(): void;
  hide(): void;
  enable(): void;
  disable(): void;
  showProgress(leaveActive?: boolean): void;
  hideProgress(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
}

export interface TelegramWebApp {
  initData: string;
  platform: string;
  colorScheme: "light" | "dark";
  ready(): void;
  setHeaderColor?(color: "bg_color" | "secondary_bg_color"): void;
  setBackgroundColor?(color: "bg_color" | "secondary_bg_color"): void;
  expand(): void;
  openTelegramLink(url: string): void;
  openLink(url: string): void;
  BackButton: BackButton;
  HapticFeedback?: {
    notificationOccurred(type: "error" | "success" | "warning"): void;
    selectionChanged?(): void;
  };
  MainButton?: MainButton;
}

export function tg(): TelegramWebApp | null {
  const w = window as { Telegram?: { WebApp?: TelegramWebApp } };
  return w.Telegram?.WebApp ?? null;
}

/** Ссылку t.me открываем внутри Telegram, остальные — во внешнем браузере. */
export function openLink(url: string): void {
  const app = tg();
  if (!app) {
    window.open(url, "_blank", "noopener");
  } else if (url.startsWith("https://t.me/")) {
    app.openTelegramLink(url);
  } else {
    app.openLink(url);
  }
}

/** В нативном Telegram на Mac `direct` открывает чат с человеком без черновика. */
export function openPrivateChat(url: string): void {
  openLink(tg()?.platform === "macos" ? `${url}?direct` : url);
}
