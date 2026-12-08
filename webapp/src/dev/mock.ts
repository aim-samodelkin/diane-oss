// Только для `pnpm dev`: выдуманный Telegram и выдуманный API, чтобы смотреть экраны
// в обычном браузере. Данные — вымышленные. В production-сборку модуль не попадает.
// Позже зарегистрированный обработчик проверяется первым.

/** Ответ или обещание ответа: так можно показать ожидание, как у `/ask`. */
type Handler = (url: URL, init?: RequestInit) => unknown;

const routes: [RegExp, Handler][] = [[/\/me$/, () => ({ user_id: 1, tz: "Europe/Moscow" })]];

export function registerMock(re: RegExp, handler: Handler): void {
  routes.unshift([re, handler]);
}

// Тема как у Telegram на iOS: настоящий клиент ставит эти переменные сам.
const THEMES: Record<"light" | "dark", Record<string, string>> = {
  light: {
    "bg-color": "#ffffff",
    "secondary-bg-color": "#efeff4",
    "section-bg-color": "#ffffff",
    "text-color": "#000000",
    "hint-color": "#8e8e93",
    "link-color": "#007aff",
    "button-color": "#007aff",
    "button-text-color": "#ffffff",
    "accent-text-color": "#007aff",
    "section-header-text-color": "#6d6d72",
    "subtitle-text-color": "#8e8e93",
    "destructive-text-color": "#ff3b30",
    "section-separator-color": "#c8c7cc",
  },
  dark: {
    "bg-color": "#000000",
    "secondary-bg-color": "#1c1c1d",
    "section-bg-color": "#2c2c2e",
    "text-color": "#ffffff",
    "hint-color": "#98989e",
    "link-color": "#3e88f7",
    "button-color": "#3e88f7",
    "button-text-color": "#ffffff",
    "accent-text-color": "#3e88f7",
    "section-header-text-color": "#8d8e93",
    "subtitle-text-color": "#98989e",
    "destructive-text-color": "#eb5545",
    "section-separator-color": "#545458",
  },
};

export async function installMock(): Promise<void> {
  const scheme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  for (const [k, v] of Object.entries(THEMES[scheme])) {
    document.documentElement.style.setProperty(`--tg-theme-${k}`, v);
  }
  const noop = () => undefined;
  (window as { Telegram?: unknown }).Telegram = {
    WebApp: {
      initData: "mock",
      platform: "unknown",
      colorScheme: scheme,
      ready: noop,
      expand: noop,
      openTelegramLink: (u: string) => console.info("openTelegramLink", u),
      openLink: (u: string) => console.info("openLink", u),
      BackButton: { show: noop, hide: noop, onClick: noop, offClick: noop },
    },
  };
  const real = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    if (!url.pathname.startsWith("/api/v1/app")) return real(input, init);
    for (const [re, handler] of routes) {
      if (re.test(url.pathname)) {
        const body = await handler(url, init);
        if (body === null) return new Response('{"detail":"not_found"}', { status: 404 });
        return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
      }
    }
    return new Response("{}", { status: 404 });
  };
  const { installFixtures } = await import("./fixtures");
  installFixtures();
}
