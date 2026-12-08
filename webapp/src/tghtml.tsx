import type { ReactNode } from "react";

import { openLink } from "./telegram";

// Разметка Telegram, которую пишет Дайана в итогах. Всё прочее выводим текстом.
const ALLOWED: Record<string, string> = {
  b: "b",
  strong: "b",
  i: "i",
  em: "i",
  u: "u",
  ins: "u",
  s: "s",
  strike: "s",
  del: "s",
  code: "code",
  pre: "pre",
};
const DROP = new Set(["script", "style", "iframe", "object", "embed", "template"]);

function convert(node: Node, key: string): ReactNode {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent;
  if (node.nodeType !== Node.ELEMENT_NODE) return null;
  const el = node as Element;
  const tag = el.tagName.toLowerCase();
  if (DROP.has(tag)) return null;
  const children = Array.from(el.childNodes).map((c, k) => convert(c, `${key}.${k}`));
  if (tag === "a") {
    const href = el.getAttribute("href") ?? "";
    if (!href.startsWith("https://")) return <span key={key}>{children}</span>;
    return (
      <a
        key={key}
        href={href}
        onClick={(e) => {
          e.preventDefault();
          openLink(href);
        }}
      >
        {children}
      </a>
    );
  }
  const Tag = ALLOWED[tag] as keyof React.JSX.IntrinsicElements | undefined;
  if (!Tag) return <span key={key}>{children}</span>;
  return <Tag key={key}>{children}</Tag>;
}

/** HTML итога для Telegram → React. Разбор DOMParser без исполнения скриптов. */
export function TgHtml({ html }: { html: string }) {
  const doc = new DOMParser().parseFromString(`<body>${html}</body>`, "text/html");
  return (
    <div className="tg-html">
      {Array.from(doc.body.childNodes).map((n, k) => convert(n, String(k)))}
    </div>
  );
}
