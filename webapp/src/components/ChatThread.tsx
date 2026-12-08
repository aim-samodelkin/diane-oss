import { useState } from "react";

import { api } from "../api";
import type { Message } from "../types";
import { MessageList } from "./MessageList";

export const PAGE = 30;

interface Props {
  chatId: number;
  label: string;
  initial: Message[];
  /** Можно ли подгружать раньше и позже первого и последнего сообщения. */
  earlier: boolean;
  later: boolean;
  highlightId?: number | null;
  highlightNote?: string;
}

/** Переписка чата с подгрузкой по 30 сообщений раньше и позже. */
export function ChatThread({ chatId, label, initial, earlier, later, ...rest }: Props) {
  const [messages, setMessages] = useState<Message[]>(initial);
  const [more, setMore] = useState({
    earlier: earlier && initial.length > 0,
    later: later && initial.length > 0,
  });
  const [loading, setLoading] = useState<"earlier" | "later" | null>(null);
  const [failed, setFailed] = useState<"earlier" | "later" | null>(null);

  async function load(dir: "earlier" | "later") {
    const edge = dir === "earlier" ? messages[0] : messages[messages.length - 1];
    if (!edge) return;
    setLoading(dir);
    setFailed(null);
    try {
      const direction = dir === "earlier" ? "before" : "after";
      const got = await api.get<Message[]>(
        `/chats/${chatId}/messages?anchor=${edge.message_id}&direction=${direction}&limit=${PAGE}`,
      );
      setMessages((cur) => (dir === "earlier" ? [...got, ...cur] : [...cur, ...got]));
      if (got.length < PAGE) setMore((m) => ({ ...m, [dir]: false }));
    } catch {
      setFailed(dir);
    } finally {
      setLoading(null);
    }
  }

  return (
    <MessageList
      label={label}
      messages={messages}
      onEarlier={more.earlier ? () => void load("earlier") : undefined}
      onLater={more.later ? () => void load("later") : undefined}
      loading={loading}
      failed={failed}
      {...rest}
    />
  );
}
