"""Метки источников в ответе агента: `[S3]`, `[S1, S3]`, `[S1][S3]`, `[S1–S3]`, `[см. S2]`.

Одни правила для цикла (какие источники процитированы) и рендера (метки → номера).
Метка — квадратные скобки в одной строке, внутри хотя бы одно `S` с числом. Подряд идущие
группы скобок — одна метка. Диапазон `S1–S3` (дефис или тире) раскрывается в S1, S2, S3.
"""

import re

# Пробелы перед меткой (без перевода строки) — часть совпадения: метка без известных
# источников исчезает вместе с ними, строки не склеиваются.
MARKER = re.compile(r"([ \t]*)((?:\[[^\[\]\n]*\bS\d+[^\[\]\n]*\])+)")
# Незаконченная метка в конце обрезанного текста: «… [S1, S», «… [S1–». Обычную
# незакрытую скобку с текстом («[важно: …») не трогает.
TAIL = re.compile(r"[ \t]*\[[\sS\d,;–—-]*$")
_TOKEN = re.compile(r"\bS(\d+)(?:\s*[-–—]\s*S?(\d+))?")
RANGE_MAX = 20


def refs_in(marker: str) -> list[str]:
    """Метки внутри скобок по порядку, без повторов; диапазон раскрыт (до 20 меток)."""
    out: list[str] = []
    for m in _TOKEN.finditer(marker):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        if end < start or end - start >= RANGE_MAX:
            end = start
        for n in range(start, end + 1):
            ref = f"S{n}"
            if ref not in out:
                out.append(ref)
    return out


def find_refs(text: str) -> list[str]:
    """Все метки текста в порядке появления, без повторов."""
    out: list[str] = []
    for m in MARKER.finditer(text):
        for ref in refs_in(m.group(2)):
            if ref not in out:
                out.append(ref)
    return out
