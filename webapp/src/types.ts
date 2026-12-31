// Ответы API /api/v1/app/* (src/diane/api/miniapp.py, src/diane/miniapp/views.py).

export type ItemType =
  | "promise_mine"
  | "promise_theirs"
  | "request_to_me"
  | "question_to_me"
  | "decision"
  | "deadline";

export type ItemStatus = "open" | "done" | "cancelled" | "snoozed" | "archived";

export interface Item {
  id: number;
  type: ItemType;
  text: string;
  status: ItemStatus;
  chat_id: number;
  chat_title: string;
  created_at: string;
  due_date: string | null;
  due_text: string | null;
  snoozed_until: string | null;
  explanation?: { context: string; follow_up: string; reason: string } | null;
  suggested_done: boolean;
  closed_by: string | null;
  seen_at: string | null;
}

export interface Message {
  chat_id: number;
  message_id: number;
  date: string;
  sender_name: string | null;
  outgoing: boolean;
  text: string;
  reply_to: number | null;
  media_type: string | null;
  edited: boolean;
  deleted: boolean;
}

export interface Episode {
  id: number;
  chat_id: number;
  start_at: string;
  end_at: string;
  message_count: number;
  summary: string | null;
  importance: number | null;
  importance_reason: string | null;
  messages: Message[];
}

export interface ItemDetail {
  item: Item;
  chat_kind: string;
  person_name: string | null;
  episode: Episode;
  source_message_id: number | null;
  done_episode: Episode | null;
  link: string | null;
}

export type Action = "done" | "cancel" | "wrong" | "undo" | "snooze" | "archive";

export interface ActionResult {
  item: Item;
  changed: boolean;
  conflict: boolean;
}

export const TYPE_LABELS: Record<ItemType, string> = {
  promise_mine: "Я обещал",
  promise_theirs: "Мне обещали",
  request_to_me: "Просят меня",
  question_to_me: "Вопрос мне",
  decision: "Решение",
  deadline: "Срок",
};

/** Кто этот человек для пункта: «Кому», «Кто обещал», «Просит»… */
export const PERSON_LABELS: Record<ItemType, string> = {
  promise_mine: "Кому",
  promise_theirs: "Кто обещал",
  request_to_me: "Просит",
  question_to_me: "Спрашивает",
  decision: "С кем",
  deadline: "С кем",
};

export interface TabCount {
  open: number;
  overdue: number;
  today: number;
}

export type ItemsCounts = Record<"mine" | "theirs" | "wait" | "all", TabCount>;

export interface ItemsPage {
  items: Item[];
  total: number;
}

export interface Chat {
  id: number;
  kind: string;
  title: string;
  mode: "full" | "mentions" | "off";
  messages_7d: number;
  is_client: boolean;
  /** Карточка этапа 5: чем чат занят. Есть только в ответе GET /chats/{id}. */
  memory?: MemoryCard | null;
}

export interface ChatsPage {
  chats: Chat[];
  total: number;
}

export interface SearchHit {
  chat_id: number;
  chat_title: string;
  message_id: number;
  date: string;
  sender_name: string | null;
  outgoing: boolean;
  /** Найденные слова — между \u0002 и \u0003. */
  snippet: string;
}

export interface SearchResult {
  hits: SearchHit[];
  total: number;
}

/** Источник ответа Дайаны: на него ссылается метка `[n]` в тексте. */
export interface AskSource {
  n: number;
  chat_title: string;
  chat_kind: string;
  at: string;
  /** `https://t.me/c/…` — только у супергрупп. */
  link: string | null;
  quote: string;
  episode_id: number | null;
}

export type AskStop = "answer" | "steps" | "budget" | "unavailable" | "error";

/** Ответ на `POST /ask`. `fallback` — модель не ответила: в `answer` причина, в
`sources` — места, найденные поиском. */
export interface AskAnswer {
  answer: string;
  sources: AskSource[];
  stop: AskStop;
  fallback: boolean;
}

export interface Report {
  id: number;
  window_start: string;
  window_end: string;
  created_at: string;
  /** HTML для Telegram (в списке пустой). */
  text: string;
  item_ids: number[];
  /** daily — итог дня, weekly — сводка недели */
  kind?: "daily" | "weekly";
}

export interface ReportsPage {
  reports: Report[];
  total: number;
}

export interface Person {
  id: number;
  name: string;
  username: string | null;
  label: string | null;
  chat_id: number;
  messages_30d: number;
  last_contact: string | null;
  open_items: number;
  /** меткой владельца или по статистике переписки */
  important: boolean;
}

/** Статистика этапа 5 (contact_stats): по датам сообщений за год, без текста. */
export interface PersonStats {
  msgs_7d: number;
  msgs_30d: number;
  /** сообщений за 90 дней до последних 30 */
  msgs_prev90: number;
  msgs_365d: number;
  out_365d: number;
  dialogs_365d: number;
  /** обычный промежуток между разговорами, дней; null — разговоров меньше 3 */
  median_gap_days: number | null;
  /** доля разговоров, начатых владельцем, 0…1 */
  started_by_me: number | null;
  last_contact_at: string | null;
  last_incoming_at: string | null;
  last_outgoing_at: string | null;
  last_from_them: boolean;
}

export interface Trend {
  down: boolean;
  msgs_30d: number;
  usual: number;
}

export interface MemoryCard {
  text: string;
  updated_at: string;
}

export interface PeoplePage {
  people: Person[];
  total: number;
}

export interface Week {
  week: string;
  theirs: number;
  mine: number;
}

export interface PersonCard {
  person: Person;
  weeks: Week[];
  items: Item[];
  stats: PersonStats | null;
  card: MemoryCard | null;
  /** «Общаетесь реже / чаще обычного»; null — как обычно или мало данных */
  trend?: Trend | null;
}
