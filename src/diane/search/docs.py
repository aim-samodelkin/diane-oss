"""Тексты для векторизации: документ эпизода и документ длинного сообщения."""


def episode_doc(
    chat_title: str, summary: str | None, topics: list[str], texts: list[str], max_chars: int
) -> str:
    """`{чат}. {краткое содержание}. Темы: …. {тексты сообщений}`, не длиннее max_chars.

    Пустые части пропускаем, сообщения — через перевод строки.
    """
    head = [chat_title.strip()]
    if summary and summary.strip():
        head.append(summary.strip())
    words = [t.strip() for t in topics if t.strip()]
    if words:
        head.append("Темы: " + ", ".join(words))
    body = "\n".join(t.strip() for t in texts if t.strip())
    parts = [p.rstrip(". ") for p in head if p.rstrip(". ")]
    if body:
        parts.append(body)
    return ". ".join(parts)[:max_chars].rstrip()


def message_doc(text: str, max_chars: int) -> str:
    return text.strip()[:max_chars].rstrip()
