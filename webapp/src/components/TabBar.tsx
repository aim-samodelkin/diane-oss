import type { Route } from "../nav";
import { useNav } from "../nav";
import type { IconName } from "./Icon";
import { Icon } from "./Icon";

const TABS: { route: Route["name"]; label: string; icon: IconName }[] = [
  { route: "items", label: "Пункты", icon: "items" },
  { route: "people", label: "Люди", icon: "people" },
  { route: "chats", label: "Чаты", icon: "chats" },
  { route: "search", label: "Поиск", icon: "search" },
  { route: "reports", label: "Итоги", icon: "reports" },
];

/** Нижнее меню разделов. Нажатие начинает раздел заново. */
export function TabBar() {
  const { route, reset } = useNav();
  return (
    <nav className="tabbar" aria-label="Разделы">
      {TABS.map((t) => (
        <button
          key={t.route}
          className="tab"
          aria-current={route.name === t.route ? "page" : undefined}
          onClick={() => reset({ name: t.route } as Route)}
        >
          <Icon name={t.icon} />
          <span>{t.label}</span>
        </button>
      ))}
    </nav>
  );
}
