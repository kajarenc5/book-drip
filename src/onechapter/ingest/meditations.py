"""Profile metadata and entry-grouping rules for Marcus Aurelius's Размышления (Russian Meditations).

Marcus Aurelius's Meditations consists of 12 Books (Первая книга – Двенадцатая книга /
Книга I–XII) made up of ~486 short numbered private entries. Russian scholarly editions
(notably A. K. Gavrilov's 1992 translation) include translator prefaces at the front,
geographical epigraphs at the start of Books II and III, verse quotations in Book VII
(#50–51), and combined entry lines (e.g., Book VIII `4. 5.`).

This profile strips editorial front/back matter, keeps Book boundaries strict and every
numbered entry atomic (grouping consecutive entries into balanced ~2,000-char daily
readings titled with canonical entry ranges like `Книга II · 1–3`), and guarantees
single-message delivery on Telegram.
"""

from __future__ import annotations

import math
import re

from onechapter.ingest.textutil import fold, squeeze

CANONICAL_SLUG = "razmyshleniya"
CANONICAL_TITLE = "Размышления"
CANONICAL_AUTHOR = "Марк Аврелий"

TARGET_DAILY_CHARS = 2_000
MAX_GROUP_CHARS = 3_000
ATOMIC_ENTRY_MAX_CHARS = 3_800

AUTHOR_HINTS = (
    "марк аврелии",
    "марк аврелий",
    "аврелии антонин",
    "аврелий антонин",
    "mark_avrelij",
    "mark-avrelij",
    "mark avrelij",
    "marcus aurelius",
)
TITLE_HINTS = (
    "размышления",
    "размышлении",
    "наедине с собои",
    "наедине с собой",
    "к самому себе",
    "razmishleniya",
    "razmyshleniya",
    "naedine",
)

BOOK_DEFS: tuple[tuple[int, str, str, tuple[str, ...]], ...] = (
    (1, "I", "Первая книга", ("первая", "1", "i")),
    (2, "II", "Вторая книга", ("вторая", "2", "ii")),
    (3, "III", "Третья книга", ("третья", "3", "iii")),
    (4, "IV", "Четвертая книга", ("четвертая", "4", "iv")),
    (5, "V", "Пятая книга", ("пятая", "5", "v")),
    (6, "VI", "Шестая книга", ("шестая", "6", "vi")),
    (7, "VII", "Седьмая книга", ("седьмая", "7", "vii")),
    (8, "VIII", "Восьмая книга", ("восьмая", "8", "viii")),
    (9, "IX", "Девятая книга", ("девятая", "9", "ix")),
    (10, "X", "Десятая книга", ("десятая", "10", "x")),
    (11, "XI", "Одиннадцатая книга", ("одиннадцатая", "11", "xi")),
    (12, "XII", "Двенадцатая книга", ("двенадцатая", "12", "xii")),
)

_CYR_TO_LAT_ROMAN = str.maketrans({"С": "C", "с": "c", "Х": "X", "х": "x", "І": "I", "і": "i"})

_TOKEN_TO_BOOK: dict[str, tuple[int, str, str]] = {}
for _num, _roman, _canon, _tokens in BOOK_DEFS:
    for _tok in _tokens:
        _TOKEN_TO_BOOK[_tok] = (_num, _roman, _canon)

# Matches "Первая книга", "Четвёртая книга", "Книга I", "Книга первая", "Книга 12", etc.
BOOK_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"(?P<ord>первая|вторая|третья|четвертая|четвёртая|пятая|шестая|седьмая|восьмая|девятая|десятая|одиннадцатая|двенадцатая)\s+книга"
    r"|книга\s+(?P<after>первая|вторая|третья|четвертая|четвёртая|пятая|шестая|седьмая|восьмая|девятая|десятая|одиннадцатая|двенадцатая|[ivxхi]+|\d{1,2})"
    r")\.?\s*$",
    re.IGNORECASE,
)

ENTRY_START_RE = re.compile(r"^(\d{1,3})\.(?:\s+(.*))?$")
COMBINED_ENTRY_RE = re.compile(r"^(\d{1,3})\.\s+(\d{1,3})\.(?:\s+(.*))?$")

SKIP_AFTER_TITLES: tuple[str, ...] = (
    "Примечания",
    "Комментарии",
    "Послесловие",
    "Приложения",
    "Приложение",
    "Указатель имен",
    "Именной указатель",
    "Библиография",
    "Словарь",
    "Содержание",
    "Оглавление",
    "Об авторе",
    "Римский император Марк Аврелий Антонин",
)

_ORNAMENT_LINE_RE = re.compile(r"^[\s*\-—–•·~_]+$")
_NOTE_MARKER_RE = re.compile(r"\s*\[(?:\d+|\*+)\]")


def parse_book_heading(line: str) -> tuple[int, str, str] | None:
    """Return (book_num, roman, canonical_part_name) if line is a Meditations book heading."""
    cleaned = fold(line).strip()
    m = BOOK_HEADING_RE.match(cleaned)
    if not m:
        return None
    raw_token = (m.group("ord") or m.group("after") or "").strip().lower()
    if raw_token in _TOKEN_TO_BOOK:
        return _TOKEN_TO_BOOK[raw_token]
    return _TOKEN_TO_BOOK.get(raw_token.translate(_CYR_TO_LAT_ROMAN))


def looks_like_meditations(
    filename: str,
    text: str,
    *,
    title: str | None = None,
    author: str | None = None,
) -> bool:
    header_blob = fold(f"{filename}\n{title or ''}\n{author or ''}\n{text[:10000]}").lower()
    if not any(hint in header_blob for hint in AUTHOR_HINTS):
        return False
    if not any(hint in header_blob for hint in TITLE_HINTS):
        return False
    found_books: set[int] = set()
    for line in text.splitlines():
        parsed = parse_book_heading(line)
        if parsed:
            found_books.add(parsed[0])
    return len(found_books) >= 8


def clean_entry_text(text: str, *, strip_note_refs: bool = True) -> str:
    cleaned = text.strip()
    if strip_note_refs:
        cleaned = _NOTE_MARKER_RE.sub("", cleaned)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    return cleaned.strip()


def format_entry_paragraphs(paras: list[str], *, strip_note_refs: bool = True) -> str:
    """Format a numbered entry's paragraphs, preserving compact stanza breaks for verse quotes."""
    cleaned = [
        clean_entry_text(p, strip_note_refs=strip_note_refs)
        for p in paras
        if p.strip() and not _ORNAMENT_LINE_RE.match(p)
    ]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]

    # Join consecutive short verse lines (e.g., Book VII #50–51 Euripides quotes) with single
    # newlines while keeping standard double-newline breaks around prose paragraphs.
    out_parts: list[str] = [cleaned[0]]
    for idx in range(1, len(cleaned)):
        prev_line = cleaned[idx - 1]
        cur_line = cleaned[idx]
        if len(prev_line) <= 65 and len(cur_line) <= 65:
            out_parts.append("\n" + cur_line)
        else:
            out_parts.append("\n\n" + cur_line)
    return "".join(out_parts)


def partition_entries_balanced(
    entries: list[tuple[int, int, str]],
    *,
    max_chars: int = MAX_GROUP_CHARS,
    target_chars: int = TARGET_DAILY_CHARS,
) -> list[list[tuple[int, int, str]]]:
    """Group consecutive atomic entries into balanced daily units via dynamic programming."""
    n = len(entries)
    if n <= 1:
        return [entries] if entries else []

    pref = [0] * (n + 1)
    for i, (_s, _e, body) in enumerate(entries):
        pref[i + 1] = pref[i] + len(body)

    def span_len(i: int, j: int) -> int:
        return (pref[j] - pref[i]) + 2 * (j - i - 1)

    total = span_len(0, n)
    if total <= max_chars:
        return [entries]

    k_min = max(2, round(total / target_chars), math.ceil(total / max_chars))
    k_min = min(k_min, n)
    inf = float("inf")

    for k in range(k_min, n + 1):
        target = total / k
        dp = [[inf] * (n + 1) for _ in range(k + 1)]
        prev = [[-1] * (n + 1) for _ in range(k + 1)]
        dp[0][0] = 0.0
        for parts_used in range(1, k + 1):
            max_end = n - (k - parts_used)
            for end in range(parts_used, max_end + 1):
                best = inf
                best_start = -1
                for start in range(end - 1, parts_used - 2, -1):
                    seg_len = span_len(start, end)
                    if seg_len > max_chars and (end - start) > 1:
                        break
                    prev_cost = dp[parts_used - 1][start]
                    if prev_cost == inf:
                        continue
                    cost = prev_cost + (seg_len - target) ** 2
                    if cost < best:
                        best = cost
                        best_start = start
                dp[parts_used][end] = best
                prev[parts_used][end] = best_start
        if dp[k][n] < inf:
            groups: list[list[tuple[int, int, str]]] = []
            cur = n
            for parts_used in range(k, 0, -1):
                st = prev[parts_used][cur]
                groups.append(entries[st:cur])
                cur = st
            groups.reverse()
            return groups

    return [[e] for e in entries]


def format_group_title(roman: str, first_num: int, last_num: int) -> str:
    rng = f"{first_num}" if first_num == last_num else f"{first_num}–{last_num}"
    return squeeze(f"Книга {roman} · {rng}")
