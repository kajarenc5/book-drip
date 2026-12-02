"""Profile metadata and cleaning rules for Seneca's Нравственные письма к Луцилию.

Seneca's Moral Letters to Lucilius consists of 124 canonical epistles (Письмо I–CXXIV)
historically arranged across 20 Books (Книга I–XX). Russian editions (notably S. A. Osherov's
Literaturnye Pamyatniki translation) frequently exhibit:
- Cyrillic homoglyphs (`С`, `Х`, `І`) mixed into Roman numeral headers (`Письмо СХ`, `Письмо ХС`).
- Lengthy back matter (`Приложение` / scholarly essay + `Примечания` with 500+ endnotes)
  and inline numeric footnote references (`[1]`..`[539]`).
- Canonical Latin section markers `(1)`, `(2)`, `(3)` embedded inline inside multi-thousand-char
  paragraphs (up to ~6,000 chars per wall of text).
- A known copy-paste splice defect in widespread MOBI editions of Letter XXVIII, where the closing
  ~800 chars of Letter XXVII were accidentally pasted mid-sentence into Letter XXVIII paragraph (1).

This profile isolates Letters 1–124, strips back matter and footnote refs (preserving editorial
prose brackets), repairs the known Letter XXVIII splice if present, converts sentence-boundary
`(N)` markers into clean paragraph breaks and removes the editorial `(N)` tags, assigns canonical
book parts (`Книга I`..`Книга XX`), and splits long letters at Telegram-safe balanced limits
(`3,300` / `3,100` chars) so every daily reading fits in one clean message.
"""

from __future__ import annotations

import re

from onechapter.ingest.textutil import fold

CANONICAL_SLUG = "pisma-k-lutsiliyu"
CANONICAL_TITLE = "Нравственные письма к Луцилию"
CANONICAL_AUTHOR = "Луций Анней Сенека"

MAX_DAILY_CHARS = 3_300
MAX_SPLIT_PART_CHARS = 3_100

LETTER_NUMBERS: tuple[int, ...] = tuple(range(1, 125))

AUTHOR_HINTS = (
    "сенека",
    "луции аннеи",
    "луций анней",
    "seneka",
    "seneca",
)
TITLE_HINTS = (
    "нравственные письма",
    "письма к луцилию",
    "к луцилию",
    "nravstvennie_pisma",
    "nravstvennye-pisma",
    "pisma_k_lutciliyu",
    "pisma-k-lutsiliyu",
)

# Canonical 20-book division of Seneca's 124 Moral Letters.
SENECA_BOOKS: tuple[tuple[int, int, str], ...] = (
    (1, 12, "Книга I"),
    (13, 21, "Книга II"),
    (22, 29, "Книга III"),
    (30, 41, "Книга IV"),
    (42, 52, "Книга V"),
    (53, 62, "Книга VI"),
    (63, 69, "Книга VII"),
    (70, 74, "Книга VIII"),
    (75, 80, "Книга IX"),
    (81, 83, "Книга X"),
    (84, 88, "Книги XI–XIII"),
    (89, 92, "Книга XIV"),
    (93, 95, "Книга XV"),
    (96, 100, "Книга XVI"),
    (101, 109, "Книги XVII–XVIII"),
    (110, 117, "Книга XIX"),
    (118, 124, "Книга XX"),
)

_CYR_TO_LAT_ROMAN = str.maketrans(
    {
        "С": "C",
        "с": "c",
        "Х": "X",
        "х": "x",
        "І": "I",
        "і": "i",
        "М": "M",
        "м": "m",
    }
)

LETTER_HEADING_RE = re.compile(
    r"^\s*письмо\s+([ivxlcdmсхім]+|\d{1,3})\.?\s*$",
    re.IGNORECASE,
)

SKIP_AFTER_TITLES: tuple[str, ...] = (
    "Приложение",
    "Приложения",
    "Примечания",
    "Комментарии",
    "Послесловие",
    "Указатель имен",
    "Именной указатель",
    "Библиография",
    "Словарь",
    "Содержание",
    "Оглавление",
    "Об авторе",
)

_ORNAMENT_LINE_RE = re.compile(r"^[\s*\-—–•·~_]+$")
_NOTE_MARKER_RE = re.compile(r"\s*\[(?:\d+|\*+)\]")

# Known source corruption in widespread Russian MOBI editions of Osherov's translation:
# ~800 chars from the end of Letter XXVII pasted mid-sentence into Letter XXVIII (1)
# between "как говорит наш Вергилий" and '"города и берег исчезли"'.
_LETTER_28_SPLICE_RE = re.compile(
    r'(как\s+говорит\s+наш\s+Вергилий),?\s+'
    r'["«]Столько\s+же\s+книжных\s+ларей.*?Будь\s+здоров(?:\.\.\.|…)\s*'
    r'(["«]города\s+и\s+берег\s+исчезли["»])',
    re.DOTALL,
)

# Canonical section numbers in Seneca range from (1) to (74).
_SECTION_NUM_MAX = 75
_BREAK_DASH_SECTION_RE = re.compile(
    r'(?<=[.!?…»"])\s+[-—–]\s+(?=\((\d{1,2})\)\s)'
)
_BREAK_SECTION_RE = re.compile(
    r'(?<=[.!?…»"])\s+(?=\((\d{1,2})\)\s)'
)
_LEADING_SECTION_RE = re.compile(
    r"(?:^|(?<=\n)|(?<=-\s)|(?<=—\s))\((\d{1,2})\)\s+"
)
_INLINE_SECTION_RE = re.compile(
    r"\s*\((\d{1,2})\)(?=\s|[.,;:])"
)


def int_to_roman(num: int) -> str:
    pairs = (
        (100, "C"),
        (90, "XC"),
        (50, "L"),
        (40, "XL"),
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    )
    out: list[str] = []
    rem = num
    for value, symbol in pairs:
        while rem >= value:
            out.append(symbol)
            rem -= value
    return "".join(out)


def parse_letter_number(raw: str) -> int | None:
    token = raw.strip().translate(_CYR_TO_LAT_ROMAN).upper()
    if not token:
        return None
    if token.isdigit():
        num = int(token)
        return num if 1 <= num <= 124 else None
    if not re.fullmatch(r"[IVXLCDM]+", token):
        return None
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    prev = 0
    for ch in reversed(token):
        val = vals[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    if 1 <= total <= 124 and int_to_roman(total) == token:
        return total
    return None


def book_part_for_letter(num: int) -> str:
    for lo, hi, label in SENECA_BOOKS:
        if lo <= num <= hi:
            return label
    return CANONICAL_TITLE


def format_letter_title(num: int) -> str:
    return f"Письмо {num} ({int_to_roman(num)})"


def looks_like_seneca(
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
    found: set[int] = set()
    for line in text.splitlines():
        m = LETTER_HEADING_RE.match(line.strip())
        if m:
            num = parse_letter_number(m.group(1))
            if num is not None:
                found.add(num)
    return len(found) >= 20


def repair_known_letter_28_splice(text: str) -> str:
    """Remove the known Letter XXVII copy-paste splice inside Letter XXVIII if present."""
    return _LETTER_28_SPLICE_RE.sub(r"\1, \2", text)


def _strip_section_tag(match: re.Match[str]) -> str:
    num = int(match.group(1))
    if 1 <= num <= _SECTION_NUM_MAX:
        return ""
    return match.group(0)


def clean_letter_body(
    body: str,
    *,
    letter_num: int | None = None,
    strip_note_refs: bool = True,
    paragraphize_sections: bool = True,
    strip_section_numbers: bool = True,
) -> str:
    lines = body.split("\n")
    while lines and (not lines[0].strip() or _ORNAMENT_LINE_RE.match(lines[0])):
        lines.pop(0)
    while lines and (not lines[-1].strip() or _ORNAMENT_LINE_RE.match(lines[-1])):
        lines.pop()

    kept: list[str] = []
    for line in lines:
        if _ORNAMENT_LINE_RE.match(line) and line.strip():
            continue
        kept.append(line.rstrip())
    text = "\n".join(kept)

    if letter_num == 28:
        text = repair_known_letter_28_splice(text)

    if strip_note_refs:
        text = _NOTE_MARKER_RE.sub("", text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)

    if paragraphize_sections:
        text = _BREAK_DASH_SECTION_RE.sub(
            lambda m: "\n\n- " if 1 <= int(m.group(1)) <= _SECTION_NUM_MAX else m.group(0),
            text,
        )
        text = _BREAK_SECTION_RE.sub(
            lambda m: "\n\n" if 1 <= int(m.group(1)) <= _SECTION_NUM_MAX else m.group(0),
            text,
        )

    if strip_section_numbers:
        text = _LEADING_SECTION_RE.sub(_strip_section_tag, text)
        text = _INLINE_SECTION_RE.sub(_strip_section_tag, text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)

    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
