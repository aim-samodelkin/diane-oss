// Выдуманные данные для `pnpm dev` (?mock). Люди, чаты и тексты — вымышленные.
import type { Chat, ItemDetail, Message } from "../types";
import { todayIn } from "../format";
import { registerMock } from "./mock";

const day = "2026-11-12";

function m(id: number, time: string, text: string, from: string | null, extra: Partial<Message> = {}): Message {
  return {
    chat_id: -1001234567890,
    message_id: id,
    date: `${day}T${time}:00+03:00`,
    sender_name: from,
    outgoing: from === null,
    text,
    reply_to: null,
    media_type: null,
    edited: false,
    deleted: false,
    ...extra,
  };
}

const thread: Message[] = [
  m(101, "14:05", "Коллеги, по проекту «Северный склад»: смету прислал вчера, гляньте.", "Олег Миронов"),
  m(102, "14:07", "", "Олег Миронов", { media_type: "document" }),
  m(103, "14:12", "Алекс, давай на неделе обсудим финансовые условия и этапы? Хочу до пятницы понять, во сколько выходит первый этап.", "Олег Миронов"),
  m(104, "14:20", "Да, посмотрю смету и вернусь", null),
  m(105, "14:31", "Я тоже подключусь, если надо по логистике", "Вера Котова", { edited: true }),
  m(106, "15:20", "Ок, спасибо", "Олег Миронов"),
];

const detail: ItemDetail = {
  item: {
    id: 42,
    explanation: {
      context: "12 ноября Олег попросил до пятницы оценить первый этап.",
      follow_up: "13 ноября вы созвонились и согласовали сумму.",
      reason: "Если этапы тоже согласовали, дело можно закрыть.",
    },
    type: "request_to_me",
    text: "Обсудить с Олегом финансовые условия и этапы проекта",
    status: "open",
    chat_id: -1001234567890,
    chat_title: "Северный склад · проект",
    created_at: "2026-11-12T19:00:00+03:00",
    due_date: "2026-11-14",
    due_text: "до пятницы",
    snoozed_until: null,
    suggested_done: true,
    closed_by: null,
    seen_at: "2026-11-12T15:20:00+03:00",
  },
  chat_kind: "supergroup",
  person_name: "Олег Миронов",
  episode: {
    id: 900,
    chat_id: -1001234567890,
    start_at: `${day}T14:05:00+03:00`,
    end_at: `${day}T15:20:00+03:00`,
    message_count: 6,
    summary:
      "Олег прислал смету по «Северному складу» и попросил Алекса обсудить условия и этапы до пятницы. Алекс обещал посмотреть смету.",
    importance: 2,
    importance_reason: "Деньги и срок первого этапа, просьба лично к Алексу.",
    messages: thread,
  },
  source_message_id: 103,
  done_episode: {
    id: 950,
    chat_id: -1001234567890,
    start_at: "2026-11-13T11:00:00+03:00",
    end_at: "2026-11-13T11:40:00+03:00",
    message_count: 2,
    summary: "Алекс и Олег созвонились и договорились о сумме первого этапа.",
    importance: 2,
    importance_reason: "Решение по деньгам.",
    messages: [
      { ...m(201, "11:00", "Созвонились, по первому этапу ок, жду договор", null), date: "2026-11-13T11:00:00+03:00" },
      { ...m(202, "11:40", "Отлично, пришлю завтра", "Олег Миронов"), date: "2026-11-13T11:40:00+03:00" },
    ],
  },
  link: "https://t.me/c/1234567890/103",
};

// Отдельный пример для README. Даты считаем в часовом поясе деморежима.
function piePromise(): ItemDetail {
  const today = todayIn("Europe/Moscow");
  const yesterday = todayIn("Europe/Moscow", new Date(Date.now() - 86_400_000));
  const start = yesterday + "T19:10:00+03:00";
  const end = yesterday + "T19:12:00+03:00";
  const chat = { chat_id: 24 };
  const harry = "Гарри Трумэн";
  return {
    item: {
      ...chat,
      id: 24,
      type: "promise_mine",
      text: "Привезти два вишнёвых пирога в управление",
      status: "open",
      chat_title: harry,
      created_at: end,
      seen_at: end,
      due_date: today,
      due_text: "к 11:30",
      snoozed_until: null,
      explanation: {
        context: "Вчера вечером Гарри попросил захватить два пирога из кафе «Дабл Р». Ты пообещал заехать за ними перед совещанием.",
        follow_up: "Сегодня утром Гарри написал, что Норма подтвердила заказ. Пироги готовы.",
        reason: "Осталось забрать пироги до 11:30.",
      },
      suggested_done: false,
      closed_by: null,
    },
    chat_kind: "private",
    person_name: harry,
    episode: {
      ...chat,
      id: 24,
      start_at: start,
      end_at: end,
      message_count: 2,
      summary: "Гарри ждёт два вишнёвых пирога к утреннему совещанию.",
      importance: 2,
      importance_reason: "Ты обещал привезти их к определённому часу.",
      messages: [
        m(1, "19:10", "Купер, захватишь завтра два вишнёвых пирога к 11:30?", harry, { ...chat, date: start }),
        m(2, "19:12", "Заеду в «Дабл Р» и привезу оба к совещанию.", null, { ...chat, date: end }),
      ],
    },
    source_message_id: 2,
    done_episode: null,
    link: null,
  };
}

const LIST: { type: ItemDetail["item"]["type"]; text: string; chat: string; due?: string; hint?: boolean; status?: ItemDetail["item"]["status"] }[] = [
  { type: "promise_mine", text: "Прислать Олегу подписанный акт за октябрь", chat: "Олег Миронов", due: "2026-11-12" },
  { type: "promise_mine", text: "Скинуть Вере контакты юриста по аренде", chat: "Вера Котова", due: "2026-11-15" },
  { type: "promise_mine", text: "Посмотреть смету по «Северному складу» и вернуться с вопросами", chat: "Северный склад · проект", hint: true },
  { type: "promise_mine", text: "Позвонить маме насчёт поездки на выходные", chat: "Мама", due: "2026-11-16", status: "snoozed" },
  { type: "promise_theirs", text: "Андрей пришлёт договор поставки", chat: "Андрей Белов", due: "2026-11-18" },
  { type: "request_to_me", text: "Обсудить с Олегом финансовые условия и этапы проекта", chat: "Северный склад · проект", due: "2026-11-14", hint: true },
  { type: "question_to_me", text: "Свободен ли Алекс в субботу вечером", chat: "Кирилл" },
  { type: "promise_mine", text: "Отправить Андрею реквизиты для счёта", chat: "Андрей Белов", due: "2026-11-09" },
  { type: "request_to_me", text: "Согласовать макет вывески до запуска печати", chat: "Северный склад · проект", due: "2026-11-11" },
  { type: "promise_theirs", text: "Вера обещала прислать фото квартиры", chat: "Вера Котова", due: "2026-11-14" },
  { type: "promise_mine", text: "Забронировать столик на пятницу", chat: "Семья", due: "2026-11-14" },
];

const CHATS: Chat[] = [
  { id: -1001234567890, kind: "supergroup", title: "Северный склад · проект", mode: "full", messages_7d: 214, is_client: true },
  { id: 501, kind: "private", title: "Олег Миронов", mode: "full", messages_7d: 63, is_client: false },
  { id: 502, kind: "private", title: "Мама", mode: "full", messages_7d: 41, is_client: false },
  { id: -4002, kind: "group", title: "Семья", mode: "mentions", messages_7d: 37, is_client: false },
  { id: -1009, kind: "supergroup", title: "Соседи по даче", mode: "off", messages_7d: 12, is_client: false },
];

const REPORT_TEXT = [
  "<b>Итог дня · 14 ноября, суббота</b>",
  "",
  "<b>Главное</b>",
  "• Олег прислал смету по «Северному складу», ждёт обсуждения этапов до пятницы.",
  "• С Андреем договорились о поставке, договор пришлёт он.",
  "",
  "<b>Ждут тебя</b>",
  "1. Обсудить с Олегом финансовые условия и этапы — <i>Северный склад</i>, до 14.11",
  "2. Свободен ли в субботу вечером — <i>Кирилл</i>",
  "",
  "<b>Обещания</b>",
  "3. Андрей пришлёт договор поставки — <i>Андрей Белов</i>, до 18.11",
  "",
  "Разобрала 23 разговора, открытых пунктов: 7.",
].join("\n");

/** Метки, поставленные в dev-сессии: живут до перезагрузки страницы. */
const labels = new Map<number, string | null>();

const PEOPLE = [
  { id: 501, name: "Олег Миронов", username: "oleg_m", label: "important", chat_id: 501, messages_30d: 128, last_contact: "2026-11-14T10:00:00+03:00", open_items: 2, important: true },
  { id: 502, name: "Мама", username: null, label: null, chat_id: 502, messages_30d: 64, last_contact: "2026-11-13T19:00:00+03:00", open_items: 1, important: true },
  { id: 503, name: "Андрей Белов", username: "abelov", label: null, chat_id: 503, messages_30d: 22, last_contact: "2026-11-10T12:00:00+03:00", open_items: 1, important: false },
  { id: 504, name: "Лена Соколова", username: "lena_s", label: null, chat_id: 504, messages_30d: 0, last_contact: "2026-09-02T12:00:00+03:00", open_items: 0, important: false },
];

function weeks(seed: number) {
  const out = [];
  const start = Date.parse("2026-05-18T00:00:00Z");
  for (let k = 0; k < 26; k++) {
    const d = new Date(start + k * 7 * 86_400_000).toISOString().slice(0, 10);
    const wave = Math.max(0, Math.round(14 + 10 * Math.sin((k + seed) / 3) + (k > 20 ? 8 : 0)));
    out.push({ week: d, theirs: wave, mine: Math.round(wave * 0.7) });
  }
  return out;
}

export function installFixtures(): void {
  registerMock(/\/people$/, (u) => {
    const q = (u.searchParams.get("query") ?? "").toLowerCase();
    const people = PEOPLE.filter((p) => p.name.toLowerCase().includes(q));
    return { people, total: people.length };
  });
  registerMock(/\/people\/\d+$/, (u) => {
    const p = PEOPLE.find((x) => u.pathname.endsWith(`/${x.id}`));
    if (!p) return null;
    // у Лены (504) статистики и карточки ещё нет — пустые состояния
    const fresh = p.id === 504;
    // Андрей (503) пишет реже обычного — видно «Общаетесь реже»
    const prev90 = p.id === 503 ? 210 : 270;
    return {
      person: { ...p, label: labels.get(p.id) ?? p.label },
      weeks: weeks(p.id),
      items: [detail.item],
      stats: fresh ? null : {
        msgs_7d: 31, msgs_30d: p.messages_30d, msgs_prev90: prev90, msgs_365d: 1140, out_365d: 520,
        dialogs_365d: 140, median_gap_days: 2.5, started_by_me: 0.38,
        last_contact_at: p.last_contact, last_incoming_at: p.last_contact,
        last_outgoing_at: p.last_contact, last_from_them: true,
      },
      card: fresh ? null : {
        text: "Кто: подрядчик по «Северному складу», ведёт смету и этапы.\nО чём: сроки, оплата этапов, поставки.\nВажно: просит отвечать до пятницы.",
        updated_at: "2026-11-14T05:00:00+03:00",
      },
    };
  });
  registerMock(/\/people\/\d+\/label$/, (u, init) => {
    const id = Number(u.pathname.split("/").at(-2));
    const p = PEOPLE.find((x) => x.id === id);
    if (!p) return null;
    const label = (JSON.parse(String(init?.body)) as { label: string | null }).label;
    labels.set(id, label);
    return { ...p, label, important: label === "important" };
  });
  registerMock(/\/reports$/, () => ({
    reports: [
      {
        id: 71,
        kind: "weekly",
        window_start: "2026-11-08T20:00:00+03:00",
        window_end: "2026-11-15T20:00:00+03:00",
        created_at: "2026-11-15T20:00:05+03:00",
        text: "",
        item_ids: [],
      },
      ...[14, 13, 12].map((d, k) => ({
      id: 70 - k,
      window_start: `2026-11-${d - 1}T21:00:00+03:00`,
      window_end: `2026-11-${d}T21:00:00+03:00`,
      created_at: `2026-11-${d}T21:00:05+03:00`,
      text: "",
      item_ids: k === 1 ? [] : [42, 307, 304],
    })),
    ],
    total: 4,
  }));
  registerMock(/\/reports\/\d+$/, (u) => ({
    id: Number(u.pathname.split("/").pop()),
    window_start: "2026-11-13T21:00:00+03:00",
    window_end: "2026-11-14T21:00:00+03:00",
    created_at: "2026-11-14T21:00:05+03:00",
    text: REPORT_TEXT,
    item_ids: [42, 306, 304],
  }));
  // «Спросить Дайану»: ответ через 1,5 с, чтобы видно было «Думаю…». Слово «модель» в
  // вопросе — запасной ответ без модели.
  registerMock(/\/ask$/, async (_u, init) => {
    const q = (JSON.parse(String(init?.body)) as { question: string }).question.toLowerCase();
    await new Promise((r) => setTimeout(r, 1500));
    const sources = [
      {
        n: 1,
        chat_title: "Северный склад · проект",
        chat_kind: "supergroup",
        at: `${day}T14:12:00+03:00`,
        link: "https://t.me/c/1234567890/103",
        quote: "Алекс, давай на неделе обсудим финансовые условия и этапы?",
        episode_id: 900,
      },
      {
        n: 2,
        chat_title: "Вера Котова",
        chat_kind: "private",
        at: "2026-11-10T18:40:00+03:00",
        link: null,
        quote: "Логистику по складу возьму на себя, напиши, когда созвон.",
        episode_id: null,
      },
    ];
    if (q.includes("модель")) {
      return { answer: "Модель сейчас недоступна", sources, stop: "unavailable", fallback: true };
    }
    return {
      answer:
        "Олег просил обсудить финансовые условия и этапы «Северного склада» до пятницы [1]. " +
        "Ты обещал посмотреть смету. Вера готова взять логистику [2].",
      sources,
      stop: "answer",
      fallback: false,
    };
  });
  registerMock(/\/search$/, (_u, init) => {
    const q = (JSON.parse(String(init?.body)) as { q: string }).q.toLowerCase();
    const hits = [...thread, ...detail.done_episode!.messages]
      .filter((x) => x.text.toLowerCase().includes(q.slice(0, 4)))
      .map((x) => {
        const at = x.text.toLowerCase().indexOf(q.slice(0, 4));
        const end = x.text.indexOf(" ", at) < 0 ? x.text.length : x.text.indexOf(" ", at);
        return {
          chat_id: x.chat_id,
          chat_title: "Северный склад · проект",
          message_id: x.message_id,
          date: x.date,
          sender_name: x.sender_name,
          outgoing: x.outgoing,
          snippet: `${x.text.slice(0, at)}\u0002${x.text.slice(at, end)}\u0003${x.text.slice(end)}`,
        };
      });
    return { hits, total: hits.length };
  });
  registerMock(/\/chats$/, (u) => {
    const q = (u.searchParams.get("query") ?? "").toLowerCase();
    const chats = CHATS.filter((c) => c.title.toLowerCase().includes(q));
    return { chats, total: chats.length };
  });
  registerMock(/\/chats\/-?\d+$/, (u) => {
    const c = CHATS.find((x) => u.pathname.endsWith(`/${x.id}`));
    if (!c) return null;
    // у «Соседей по даче» сводки ещё нет — пустое состояние
    const memory =
      c.id === -1009
        ? null
        : {
            text: "Последние дни: смета первого этапа, сроки поставки стеллажей, кто едет на приёмку в четверг.",
            updated_at: "2026-11-14T05:00:00+03:00",
          };
    return { ...c, memory };
  });
  registerMock(/\/chats\/-?\d+\/mode$/, (u, init) => {
    const c = CHATS.find((x) => u.pathname.includes(`/${x.id}/`));
    return c ? { ...c, mode: (JSON.parse(String(init?.body)) as { mode: string }).mode } : null;
  });
  const types: Record<string, string[]> = {
    unanswered: ["request_to_me", "question_to_me"],
    mine: ["promise_mine"],
    theirs: ["promise_theirs"],
    wait: ["request_to_me", "question_to_me"],
  };
  // фильтр по человеку — по названию его личного чата, по чату — по названию
  const scoped = (u: URL) => {
    const pid = Number(u.searchParams.get("person_id") ?? NaN);
    const cid = Number(u.searchParams.get("chat_id") ?? NaN);
    const person = PEOPLE.find((p) => p.id === pid)?.name;
    const chat = CHATS.find((c) => c.id === cid)?.title;
    return LIST.map((x, k) => ({ x, k })).filter(
      ({ x }) => (!person || x.chat === person) && (!chat || x.chat === chat),
    );
  };
  registerMock(/\/items\/counts$/, (u) => {
    const today = todayIn("Europe/Moscow");
    const rows = scoped(u).filter(({ x }) => (x.status ?? "open") !== "done");
    const count = (tab: string) => {
      const r = rows.filter(({ x }) => !types[tab] || types[tab]!.includes(x.type));
      return {
        open: r.length,
        overdue: r.filter(({ x }) => !x.status && x.due && x.due < today).length,
        today: r.filter(({ x }) => !x.status && x.due === today).length,
      };
    };
    return { mine: count("mine"), theirs: count("theirs"), wait: count("wait"), all: count("all") };
  });
  registerMock(/\/items$/, (u) => {
    const tab = u.searchParams.get("tab");
    const closed = u.searchParams.get("closed") === "true" || u.searchParams.get("archived") === "true";
    const items = scoped(u)
      .filter(({ x }) => !types[tab ?? ""] || types[tab ?? ""]!.includes(x.type))
      .filter(() => !closed)
      .sort((a, b) => (a.x.due ?? "9999").localeCompare(b.x.due ?? "9999"))
      .map(({ x, k }) => ({
        ...detail.item,
        id: k === 5 ? 42 : 300 + k,
        type: x.type,
        explanation: k === 5 ? detail.item.explanation : k === 7 ? {
          context: "9 ноября Андрей попросил данные, чтобы выставить счёт за аренду.",
          follow_up: "Ты уточнил, на какое юрлицо оформить документы.",
          reason: "Проверь, отправил ли ты реквизиты.",
        } : k === 8 ? {
          context: "11 ноября Вера прислала два варианта вывески для нового склада.",
          follow_up: "",
          reason: "Нужно выбрать вариант до начала печати.",
        } : null,
        text: x.text,
        chat_title: x.chat,
        due_date: x.due ?? null,
        suggested_done: x.hint ?? false,
        status: x.status ?? "open",
      }));
    return { items, total: items.length };
  });
  registerMock(/\/items\/\d+$/, () => null);
  registerMock(/\/items\/42$/, () => detail);
  const pie = piePromise();
  registerMock(/\/items\/24$/, () => pie);
  registerMock(/\/items\/\d+\/action$/, (u, init) => {
    const body = JSON.parse(String(init?.body)) as { action: string };
    const status = body.action === "archive" ? "archived" : body.action === "done" ? "done" : body.action === "undo" ? "open" : "cancelled";
    const source = u.pathname.endsWith("/items/24/action") ? pie : detail;
    return { item: { ...source.item, status }, changed: true, conflict: false };
  });
  registerMock(/\/chats\/-?\d+\/messages$/, (u) => {
    if (u.pathname.endsWith("/chats/24/messages")) {
      if (u.searchParams.get("direction") !== "after") return [];
      return [m(3, "08:15", "Норма звонила. Оба пирога уже готовы!", pie.person_name, {
        chat_id: 24, date: pie.item.due_date + "T08:15:00+03:00",
      })];
    }
    if (!u.searchParams.get("anchor")) return thread;
    const anchor = Number(u.searchParams.get("anchor"));
    const before = u.searchParams.get("direction") === "before";
    return before
      ? [m(anchor - 2, "13:40", "Всем привет, завтра созвон в 11?", "Вера Котова"), m(anchor - 1, "13:42", "Да", null)]
      : [m(anchor + 1, "16:02", "Скинул обновлённую смету", "Олег Миронов")];
  });
}
