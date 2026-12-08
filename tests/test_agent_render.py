"""Ответ агента в HTML: метки → номера, источники, экранирование, лимит; запасной ответ."""

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fakes import make_hit

from diane.agent.render import answer_html, answer_plain, hits_html
from diane.agent.types import AgentAnswer, Source

MSK = ZoneInfo("Europe/Moscow")
AT = datetime(2026, 10, 5, 11, 0, tzinfo=UTC)


def src(ref: str, kind: str = "private", title: str = "Петя", quote: str = "Привезу") -> Source:
    link = "https://t.me/c/123/45" if kind == "supergroup" else None
    return Source(ref, title, kind, AT, link, quote)


def ans(text: str, sources: list[Source]) -> AgentAnswer:
    return AgentAnswer(text, sources, 2, Decimal("0.001"), 1, "answer")


def test_render_drops_unknown_markers() -> None:
    a = ans("Решили [S2] и [S9]. Ещё [S1], [S2].", [src("S1", title="Вася"), src("S2")])
    html = answer_html(a, MSK)
    body, tail = html.split("<b>Источники</b>")
    assert body.strip() == "Решили [1] и. Ещё [2], [1]."
    assert "S9" not in html and "[S" not in html
    assert tail.strip().splitlines() == ["1. 05.10, Петя: «Привезу»", "2. 05.10, Вася: «Привезу»"]


def test_render_groups_markers() -> None:
    a = ans("Так [S1, S2] и [S3][S1].", [src("S1"), src("S2", title="Вася")])
    body = answer_html(a, MSK).split("<b>Источники</b>")[0]
    assert body.strip() == "Так [1, 2] и [1]."


def test_render_no_sources_no_section() -> None:
    html = answer_html(ans("Ничего не нашла.", []), MSK)
    assert html == "Ничего не нашла."


def test_render_lists_cited_only_in_sources_field() -> None:
    html = answer_html(ans("Вот так.", [src("S4")]), MSK)
    assert "1. 05.10, Петя: «Привезу»" in html


def test_render_escapes_and_clips() -> None:
    a = ans("<b>&" * 2000 + " [S1]", [src("S1", quote="<i>" + "ц" * 400)])
    html = answer_html(a, MSK, limit=3900)
    assert len(html) <= 3900
    assert "&lt;b&gt;&amp;" in html and "<b>&" not in html.split("<b>Источники</b>")[0]
    assert "<b>Источники</b>" in html and "&lt;i&gt;" in html
    quote = html.split("«")[1].split("»")[0]
    assert len(quote) <= 160 and quote.endswith("…")
    assert html.split("<b>Источники</b>")[0].rstrip().endswith("…")
    plain = answer_html(ans("слово " * 1000, []), MSK, limit=3900)
    assert 3800 < len(plain) <= 3900 and plain.endswith("…")


def test_render_private_quote_vs_group_link() -> None:
    a = ans(
        "Группа [S1], личка [S2].",
        [src("S1", kind="supergroup", title="Ремонт <офис>"), src("S2", quote="a & b")],
    )
    html = answer_html(a, MSK)
    assert '1. <a href="https://t.me/c/123/45">Ремонт &lt;офис&gt;, 05.10</a>' in html
    assert "2. 05.10, Петя: «a &amp; b»" in html


def test_render_person_source_without_quote() -> None:
    html = answer_html(ans("Это Петя [S1].", [src("S1", quote="")]), MSK)
    assert html.endswith("1. 05.10, Петя")


def test_hits_html_reason_and_limit() -> None:
    hits = [make_hit(i, text=f"место {i}") for i in range(7)]
    hits[1] = make_hit(1, text="<личка>", chat_kind="private", chat_title="Петя")
    html = hits_html(hits, MSK, "Модель сейчас недоступна")
    lines = html.splitlines()
    assert lines[0] == "Модель сейчас недоступна. Вот что нашла:"
    assert len(lines) == 6
    assert lines[1] == '1. <a href="https://t.me/c/123/45">Ремонт, 05.10</a>: «место 0»'
    assert lines[2] == "2. 05.10, Петя: «&lt;личка&gt;»"


def test_hits_html_nothing() -> None:
    assert hits_html([], MSK, "Дневной лимит на модель исчерпан") == (
        "Дневной лимит на модель исчерпан. Ничего не нашла."
    )


def test_markers_shared_parser() -> None:
    from diane.agent.markers import find_refs, refs_in

    assert refs_in("[S1–S3]") == ["S1", "S2", "S3"]
    assert refs_in("[S1-S3]") == ["S1", "S2", "S3"]
    assert refs_in("[S4 — 5]") == ["S4", "S5"]
    assert refs_in("[см. S2, S1]") == ["S2", "S1"]
    assert refs_in("[S9-S2]") == ["S9"] and len(refs_in("[S1-S500]")) == 1
    assert find_refs("а [S2][S1] б [S2, S3] [MS4] [важно]") == ["S2", "S1", "S3"]


def test_render_ranges_and_free_form_markers() -> None:
    sources = [src("S1"), src("S2", title="Вася"), src("S3", title="Аня")]
    a = ans("Было так [S1–S3]. Ещё [см. S2] и [S7-S8].", sources)
    body = answer_html(a, MSK).split("<b>Источники</b>")[0]
    assert body.strip() == "Было так [1, 2, 3]. Ещё [2] и."
    assert "S" not in body


def test_render_unknown_marker_keeps_line_break() -> None:
    body = answer_html(ans("Первое.\n[S9] Второе [S1].", [src("S1")]), MSK)
    assert body.split("<b>Источники</b>")[0].strip() == "Первое.\n Второе [1]."


def test_render_clip_keeps_text_after_open_bracket() -> None:
    text = "[важно: начало ответа " + "слово " * 1000
    html = answer_html(ans(text, []), MSK, limit=3900)
    assert html.startswith("[важно: начало") and len(html) > 3800
    # метка попадает на место обрезки: её хвост «[S1» вырезается целиком
    text = "слово " * 642 + "[S1, S2] конец " * 300
    html = answer_html(ans(text, [src("S1")]), MSK, limit=3900)
    body = html.split("<b>Источники</b>")[0]
    assert "[S" not in body and body.rstrip().endswith("…")


def test_render_too_many_sources_shows_rest() -> None:
    sources = [src(f"S{n}", title=f"чат {n}") for n in range(1, 16)]
    text = "Вот [S15] и " + " ".join(f"[S{n}]" for n in range(1, 15))
    html = answer_html(ans(text, sources), MSK)
    body, tail = html.split("<b>Источники</b>")
    assert body.startswith("Вот [1] и")
    assert "1. 05.10, чат 15" in tail and "12. 05.10, чат 11" in tail
    assert "13." not in tail and tail.rstrip().endswith("…и ещё 3")


def test_plain_numbers_markers_like_html() -> None:
    a = ans(
        "Решили <b>[S2]</b> и [S9]. Ещё [S1, S2].\nДальше [S7]",
        [src("S1", title="Вася"), src("S2"), src("S4")],
    )
    text, cited = answer_plain(a)
    assert text == "Решили <b>[1]</b> и. Ещё [2, 1].\nДальше"
    assert [(n, s.ref) for n, s in cited] == [(1, "S2"), (2, "S1"), (3, "S4")]
    html = answer_html(a, MSK)
    assert html.startswith("Решили &lt;b&gt;[1]&lt;/b&gt; и. Ещё [2, 1].")


def test_plain_no_sources() -> None:
    assert answer_plain(ans("  Ничего не нашла [S1].  ", [])) == ("Ничего не нашла.", [])
