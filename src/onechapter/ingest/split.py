from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from onechapter.ingest import art_of_war, gosudar, meditations, seneca, tarasov
from onechapter.ingest.extract import (
    MAX_METADATA_CHARS,
    ExtractedBook,
    UploadValidationError,
    _soup_to_paragraphs,
    safe_html_soup,
)
from onechapter.ingest.tarasov import PARTS, SKIP_AFTER_TITLES
from onechapter.ingest.textutil import (
    normalize_title,
    paragraphize,
    squeeze,
    title_regex,
    word_count,
)

MIN_CHAPTER_WORDS = 20
MAX_SPLIT_CHAPTERS = 2_000
MAX_DAILY_CHAPTER_CHARS = 3_600
MAX_SPLIT_PART_CHARS = 3_400
_DP_MAX_PARAGRAPHS = 250

PART_SUFFIX_RE = re.compile(
    r"\s*\((?:часть|part)\s+(\d+)/(\d+)\)\s*$",
    re.IGNORECASE,
)
_SENTENCE_BREAK_RE = re.compile(r'(?<=[.!?…»"])\s+')
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")


@dataclass
class ChapterDraft:
    index: int
    title: str
    body: str
    part: str | None = None
    source: str = "generic"
    notes: list[str] = field(default_factory=list)

    @property
    def words(self) -> int:
        return word_count(self.body)


@dataclass
class SplitResult:
    title: str
    author: str | None
    profile: str
    chapters: list[ChapterDraft]
    skipped: list[str] = field(default_factory=list)
    language: str | None = None
    slug: str | None = None


PART_HEADING = re.compile(
    r"^\s*(глава\s+(первая|вторая|третья|четвертая|четвёртая|пятая|[0-9ivxlcdm]+)|chapter\s+[0-9ivxlcdm]+)\b",
    re.IGNORECASE,
)
GENERIC_HEADING = re.compile(
    r"^(#{1,3}\s+.+|глава\s+.+|chapter\s+[ivxlcdm0-9]+[.:].+)$",
    re.IGNORECASE,
)
BARE_CHAPTER_NUM_RE = re.compile(
    r"^(?:глава|chapter)\s+[ivxlcdm0-9]+\.?\s*$",
    re.IGNORECASE,
)
BACK_MATTER_HEADING_RE = re.compile(
    r"^\s*(?:примечания|комментарии)\s*$",
    re.IGNORECASE,
)


def _clamp(value: str | None, fallback: str = "") -> str:
    cleaned = squeeze(value or "") or fallback
    return cleaned[:MAX_METADATA_CHARS]


def _clamp_opt(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = squeeze(value)
    return cleaned[:MAX_METADATA_CHARS] if cleaned else None


def _enforce_max_chapters(result: SplitResult) -> SplitResult:
    if len(result.chapters) > MAX_SPLIT_CHAPTERS:
        raise UploadValidationError(
            f"That file split into too many sections ({len(result.chapters)} chapters).",
            code="unsafe",
        )
    return result


def parse_part_title(title: str) -> tuple[str, int | None, int | None]:
    """Return (base_title, part_num, total_parts) if title has a '(часть X/Y)' or '(Part X/Y)' suffix."""
    match = PART_SUFFIX_RE.search(title or "")
    if not match:
        return (title or "").strip(), None, None
    base = (title[: match.start()]).strip()
    return base, int(match.group(1)), int(match.group(2))


def _format_part_title(title: str, part_num: int, total_parts: int, *, language: str | None) -> str:
    is_ru = bool((language or "").lower().startswith("ru") or _CYRILLIC_RE.search(title))
    suffix = f" (часть {part_num}/{total_parts})" if is_ru else f" (Part {part_num}/{total_parts})"
    cleaned = squeeze(title) or f"Section {part_num}"
    max_base = max(1, MAX_METADATA_CHARS - len(suffix))
    if len(cleaned) > max_base:
        cleaned = cleaned[:max_base].rstrip()
    return f"{cleaned}{suffix}"


def _split_oversized_paragraph(para: str, max_chars: int) -> list[str]:
    """Split a single paragraph exceeding max_chars along sentence (or word) boundaries."""
    cleaned = para.strip()
    if len(cleaned) <= max_chars:
        return [cleaned] if cleaned else []

    raw_sentences = [s.strip() for s in _SENTENCE_BREAK_RE.split(cleaned) if s.strip()]
    units: list[str] = []
    for sent in raw_sentences:
        if len(sent) <= max_chars:
            units.append(sent)
            continue
        words = sent.split()
        cur_words: list[str] = []
        cur_len = 0
        for w in words:
            add = len(w) + (1 if cur_words else 0)
            if cur_words and cur_len + add > max_chars:
                units.append(" ".join(cur_words))
                cur_words = [w]
                cur_len = len(w)
            else:
                cur_words.append(w)
                cur_len += add
        if cur_words:
            units.append(" ".join(cur_words))

    if len(units) <= 1:
        return [cleaned[i : i + max_chars].strip() for i in range(0, len(cleaned), max_chars) if cleaned[i : i + max_chars].strip()]

    total = sum(len(u) for u in units) + max(0, len(units) - 1)
    k = max(2, math.ceil(total / max_chars))
    target = total / k
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for idx, unit in enumerate(units):
        add = len(unit) + (1 if cur else 0)
        rem_parts = k - len(chunks) - 1
        rem_units = len(units) - idx
        if cur and (
            cur_len + add > max_chars
            or (rem_parts > 0 and cur_len + add / 2 > target and rem_units > rem_parts)
        ):
            chunks.append(" ".join(cur))
            cur = [unit]
            cur_len = len(unit)
        else:
            cur.append(unit)
            cur_len += add
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def _partition_paragraphs_dp(paras: list[str], max_part_chars: int) -> list[str]:
    """Partition paragraphs into the minimum number of balanced parts <= max_part_chars."""
    n = len(paras)
    if n <= 1:
        return paras
    pref = [0] * (n + 1)
    for i, p in enumerate(paras):
        pref[i + 1] = pref[i] + len(p)

    def span_len(i: int, j: int) -> int:
        return (pref[j] - pref[i]) + 2 * (j - i - 1)

    total = span_len(0, n)
    k_min = max(2, math.ceil(total / max_part_chars))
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
                    if seg_len > max_part_chars and (end - start) > 1:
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
            cuts: list[tuple[int, int]] = []
            cur = n
            for parts_used in range(k, 0, -1):
                st = prev[parts_used][cur]
                cuts.append((st, cur))
                cur = st
            cuts.reverse()
            return ["\n\n".join(paras[st:en]) for st, en in cuts]
    return paras


def _partition_paragraphs_greedy(paras: list[str], max_part_chars: int) -> list[str]:
    """Linear-time balanced paragraph partition fallback for chapters with many paragraphs."""
    n = len(paras)
    if n <= 1:
        return paras
    total = sum(len(p) for p in paras) + 2 * (n - 1)
    k = max(2, math.ceil(total / max_part_chars))
    while k <= n:
        target = total / k
        parts: list[str] = []
        cur: list[str] = []
        cur_len = 0
        for idx, p in enumerate(paras):
            add = len(p) + (2 if cur else 0)
            rem_parts = k - len(parts) - 1
            rem_paras = n - idx
            if cur and (
                cur_len + add > max_part_chars
                or (rem_parts > 0 and cur_len + add / 2 > target and rem_paras > rem_parts)
            ):
                parts.append("\n\n".join(cur))
                cur = [p]
                cur_len = len(p)
            else:
                cur.append(p)
                cur_len += add
        if cur:
            parts.append("\n\n".join(cur))
        if len(parts) <= k and all(
            len(part) <= max_part_chars or "\n\n" not in part for part in parts
        ):
            return parts
        k += 1
    return paras


def split_chapter_body(
    body: str,
    *,
    max_chapter_chars: int = MAX_DAILY_CHAPTER_CHARS,
    max_part_chars: int = MAX_SPLIT_PART_CHARS,
) -> list[str]:
    """Keep short/medium chapters intact; split large chapters into balanced daily parts."""
    cleaned = body.strip()
    if not cleaned or len(cleaned) <= max_chapter_chars:
        return [cleaned] if cleaned else []

    raw_paras = [p.strip() for p in re.split(r"\n\n+", cleaned) if p.strip()]
    units: list[str] = []
    for para in raw_paras:
        if len(para) > max_part_chars:
            units.extend(_split_oversized_paragraph(para, max_part_chars))
        else:
            units.append(para)

    if len(units) <= 1:
        return [cleaned]
    if len(units) <= _DP_MAX_PARAGRAPHS:
        return _partition_paragraphs_dp(units, max_part_chars)
    return _partition_paragraphs_greedy(units, max_part_chars)


def split_long_chapters(
    result: SplitResult,
    *,
    max_chapter_chars: int | None = MAX_DAILY_CHAPTER_CHARS,
    max_part_chars: int | None = None,
) -> SplitResult:
    """Split only oversized chapters across consecutive days while keeping normal chapters intact."""
    if max_chapter_chars is None or max_chapter_chars <= 0:
        return result
    effective_max_part = (
        max_part_chars
        if max_part_chars is not None and max_part_chars > 0
        else min(MAX_SPLIT_PART_CHARS, max_chapter_chars)
    )
    expanded: list[ChapterDraft] = []
    for ch in result.chapters:
        parts = split_chapter_body(
            ch.body,
            max_chapter_chars=max_chapter_chars,
            max_part_chars=effective_max_part,
        )
        if len(parts) <= 1:
            expanded.append(
                ChapterDraft(
                    index=len(expanded),
                    title=ch.title,
                    body=ch.body,
                    part=ch.part,
                    source=ch.source,
                    notes=list(ch.notes),
                )
            )
            continue
        total_parts = len(parts)
        for part_num, part_body in enumerate(parts, start=1):
            expanded.append(
                ChapterDraft(
                    index=len(expanded),
                    title=_format_part_title(
                        ch.title,
                        part_num,
                        total_parts,
                        language=result.language,
                    ),
                    body=part_body,
                    part=ch.part,
                    source=ch.source,
                    notes=list(ch.notes) if part_num == 1 else [],
                )
            )
    return SplitResult(
        title=result.title,
        author=result.author,
        profile=result.profile,
        chapters=expanded,
        skipped=list(result.skipped),
        language=result.language,
        slug=result.slug,
    )


def split_extracted(
    book: ExtractedBook,
    *,
    max_chapter_chars: int | None = MAX_DAILY_CHAPTER_CHARS,
) -> SplitResult:
    if tarasov.looks_like_tarasov(book.filename, book.text):
        result = split_tarasov(book)
        if len(result.chapters) >= 20:
            return _enforce_max_chapters(
                split_long_chapters(result, max_chapter_chars=max_chapter_chars)
            )
    if gosudar.looks_like_gosudar(
        book.filename,
        book.text,
        title=book.title,
        author=book.author,
    ):
        result = split_gosudar(book)
        if len(result.chapters) >= 20:
            return _enforce_max_chapters(
                split_long_chapters(result, max_chapter_chars=max_chapter_chars)
            )
    if art_of_war.looks_like_art_of_war(
        book.filename,
        book.text,
        title=book.title,
        author=book.author,
    ):
        result = split_art_of_war(book)
        if len(result.chapters) >= 10:
            return _enforce_max_chapters(
                split_long_chapters(result, max_chapter_chars=max_chapter_chars)
            )
    if meditations.looks_like_meditations(
        book.filename,
        book.text,
        title=book.title,
        author=book.author,
    ):
        result = split_meditations(book)
        if len(result.chapters) >= 12:
            # Meditations already groups atomic entries into ~2,000-char daily units;
            # keep single-message entries like Book I #16 (3,778 chars) intact by default.
            effective_max = (
                max(max_chapter_chars, meditations.ATOMIC_ENTRY_MAX_CHARS)
                if max_chapter_chars == MAX_DAILY_CHAPTER_CHARS
                else max_chapter_chars
            )
            return _enforce_max_chapters(
                split_long_chapters(result, max_chapter_chars=effective_max)
            )
    if seneca.looks_like_seneca(
        book.filename,
        book.text,
        title=book.title,
        author=book.author,
    ):
        result = split_seneca(book)
        if len(result.chapters) >= 20:
            if max_chapter_chars == MAX_DAILY_CHAPTER_CHARS:
                return _enforce_max_chapters(
                    split_long_chapters(
                        result,
                        max_chapter_chars=seneca.MAX_DAILY_CHARS,
                        max_part_chars=seneca.MAX_SPLIT_PART_CHARS,
                    )
                )
            return _enforce_max_chapters(
                split_long_chapters(result, max_chapter_chars=max_chapter_chars)
            )
    return _enforce_max_chapters(
        split_long_chapters(split_generic(book), max_chapter_chars=max_chapter_chars)
    )


def _match_section(
    text: str, section: tarasov.KnownSection, cursor: int
) -> re.Match[str] | None:
    matches = [
        m
        for candidate in section.titles
        if (m := title_regex(candidate).search(text, cursor)) is not None
    ]
    if not matches:
        return None
    return min(matches, key=lambda m: (m.start(), -m.end()))


def split_tarasov(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    found: list[tuple[int, int, tarasov.KnownSection]] = []
    cursor = 0
    skipped: list[str] = []
    for section in tarasov.SECTIONS:
        match = _match_section(text, section, cursor)
        if not match:
            skipped.append(section.title)
            continue
        found.append((match.start(), match.end(), section))
        cursor = match.end()

    # Stop before publisher back-matter if present.
    end_at = len(text)
    for skip_title in SKIP_AFTER_TITLES:
        m = title_regex(skip_title).search(text, found[-1][1] if found else 0)
        if m:
            end_at = min(end_at, m.start())
            break

    chapters: list[ChapterDraft] = []
    for i, (_start, title_end, section) in enumerate(found):
        next_start = found[i + 1][0] if i + 1 < len(found) else end_at
        body = paragraphize(text[title_end:next_start])
        body = _strip_leading_part_banner(body)
        if _looks_like_toc(body):
            continue
        if word_count(body) < MIN_CHAPTER_WORDS:
            skipped.append(f"{section.title} (too short)")
            continue
        chapters.append(
            ChapterDraft(
                index=len(chapters),
                title=_clamp(section.title, f"Section {len(chapters) + 1}"),
                body=body,
                part=_clamp_opt(PARTS[section.part_id]),
                source="tarasov",
            )
        )

    title = book.title or "Технология жизни. Книга для героев"
    if "тар" not in (title or "").lower() and "технолог" not in title.lower():
        title = "Технология жизни. Книга для героев"
    return SplitResult(
        title=_clamp(title, "Технология жизни. Книга для героев"),
        author=_clamp_opt(book.author or "Владимир Тарасов"),
        profile="tarasov",
        chapters=chapters,
        skipped=skipped,
        language="ru",
        slug="tehnologiya-zhizni",
    )


def _consume_subtitle_lines(lines: list[str], after_idx: int) -> tuple[str, int]:
    """Collect 1-3 subtitle lines immediately following a bare 'ГЛАВА N' / 'CHAPTER N' line."""
    j = after_idx
    while j < len(lines) and not lines[j].strip():
        j += 1
    subtitle_bits: list[str] = []
    while j < len(lines):
        stripped = lines[j].strip()
        if not stripped:
            break
        if gosudar.CHAPTER_HEADING_RE.match(stripped) or re.match(r"^chapter\s+", stripped, re.I):
            break
        if stripped.startswith("[") and stripped.endswith("]"):
            break
        letters = [c for c in stripped if c.isalpha()]
        is_all_caps = bool(letters) and all(c.isupper() for c in letters)
        if len(stripped) > 160 or len(stripped.split()) > 24:
            break
        if not is_all_caps and stripped.endswith(".") and subtitle_bits:
            break
        if not is_all_caps and stripped.endswith(".") and len(stripped) > 95:
            break
        subtitle_bits.append(stripped)
        j += 1
        if len(subtitle_bits) >= 3:
            break
    return " ".join(subtitle_bits), j


def _find_back_matter_line(lines: list[str], start_line: int, titles: tuple[str, ...]) -> int:
    norm_targets = {normalize_title(t) for t in titles if normalize_title(t)}
    for idx in range(start_line, len(lines)):
        stripped = lines[idx].strip()
        if not stripped or len(stripped) > 60:
            continue
        norm = normalize_title(stripped)
        if norm in norm_targets:
            prev_blank = idx == 0 or not lines[idx - 1].strip()
            if prev_blank:
                return idx
    return len(lines)


def split_gosudar(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    lines = text.split("\n")
    skipped: list[str] = []

    raw_candidates: list[tuple[int, int, str, str]] = []
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        m = gosudar.CHAPTER_HEADING_RE.match(stripped) if stripped else None
        if not m:
            idx += 1
            continue
        roman = gosudar.parse_chapter_numeral(m.group(1))
        if not roman:
            idx += 1
            continue
        inline_sub = (m.group(2) or "").strip()
        if inline_sub:
            subtitle_raw = inline_sub
            body_start = idx + 1
        else:
            subtitle_raw, body_start = _consume_subtitle_lines(lines, idx + 1)
        raw_candidates.append((idx, body_start, roman, subtitle_raw))
        idx = max(idx + 1, body_start)

    valid_chapters: list[tuple[int, int, int, str, str]] = []
    for c_i, (head_line, body_start, roman, subtitle_raw) in enumerate(raw_candidates):
        next_head = (
            raw_candidates[c_i + 1][0]
            if c_i + 1 < len(raw_candidates)
            else _find_back_matter_line(lines, body_start, gosudar.SKIP_AFTER_TITLES)
        )
        for scan_i in range(body_start, next_head):
            s = lines[scan_i].strip()
            if s and len(s) <= 100 and (
                gosudar.DEDICATION_HEADING_RE.match(s)
                or gosudar.FRONT_EDITORIAL_HEADING_RE.match(s)
            ):
                prev_blank = scan_i == 0 or not lines[scan_i - 1].strip()
                if prev_blank:
                    next_head = scan_i
                    break
        probe_body = paragraphize("\n".join(lines[body_start:next_head]))
        if word_count(probe_body) < 25 or _looks_like_toc(probe_body):
            continue
        valid_chapters.append((head_line, body_start, next_head, roman, subtitle_raw))

    # Select a strictly increasing line-order chain of chapters I..XXVI.
    candidates_by_roman: dict[str, list[tuple[int, int, int, str, str]]] = {}
    for entry in valid_chapters:
        candidates_by_roman.setdefault(entry[3], []).append(entry)

    ordered_entries: list[tuple[int, int, int, str, str]] = []
    cursor_line = -1
    for r in gosudar.ROMAN_NUMERALS:
        options = [e for e in candidates_by_roman.get(r, []) if e[0] > cursor_line]
        if not options:
            skipped.append(f"Глава {r}")
            continue
        chosen = options[0]
        ordered_entries.append(chosen)
        cursor_line = chosen[0]

    chapters: list[ChapterDraft] = []
    if ordered_entries:
        first_ch_line = ordered_entries[0][0]
        last_body_start = ordered_entries[-1][1]
        back_cutoff = _find_back_matter_line(lines, last_body_start, gosudar.SKIP_AFTER_TITLES)
        stripped_endnotes = back_cutoff < len(lines)

        # Locate the Dedication before Chapter I, ignoring TOC lines or editorial prefaces.
        ded_candidates: list[tuple[int, str]] = []
        for line_i in range(0, first_ch_line):
            s = lines[line_i].strip()
            if s and gosudar.DEDICATION_HEADING_RE.match(s):
                ded_candidates.append((line_i, s))

        for ded_line, ded_heading in reversed(ded_candidates):
            ded_end = first_ch_line
            for scan_i in range(ded_line + 1, first_ch_line):
                s = lines[scan_i].strip()
                if s and gosudar.FRONT_EDITORIAL_HEADING_RE.match(s) and len(s) <= 80:
                    prev_blank = scan_i == 0 or not lines[scan_i - 1].strip()
                    if prev_blank:
                        ded_end = scan_i
                        break
            ded_prose = gosudar.clean_prose_body(
                "\n".join(lines[ded_line + 1 : ded_end]),
                strip_endnote_refs=stripped_endnotes,
            )
            if word_count(ded_prose) >= 60 and not _looks_like_toc(ded_prose):
                if "лоренцо" in ded_heading.lower():
                    ded_body = f"{gosudar.CANONICAL_SALUTATION}\n\n{ded_prose}"
                else:
                    ded_body = ded_prose
                chapters.append(
                    ChapterDraft(
                        index=0,
                        title=_clamp(gosudar.CANONICAL_DEDICATION_TITLE, "Посвящение"),
                        body=ded_body,
                        part=_clamp_opt(gosudar.CANONICAL_PART),
                        source="prince_ru",
                    )
                )
                break
        else:
            skipped.append(gosudar.CANONICAL_DEDICATION_TITLE)

        for e_i, (_head_line, body_start, _probe_end, roman, subtitle_raw) in enumerate(
            ordered_entries
        ):
            ch_end = (
                ordered_entries[e_i + 1][0]
                if e_i + 1 < len(ordered_entries)
                else back_cutoff
            )
            body = gosudar.clean_prose_body(
                "\n".join(lines[body_start:ch_end]),
                strip_endnote_refs=stripped_endnotes,
            )
            if word_count(body) < 25:
                skipped.append(f"Глава {roman} (too short)")
                continue
            subtitle = gosudar.format_russian_subtitle(subtitle_raw)
            full_title = f"Глава {roman}. {subtitle}" if subtitle else f"Глава {roman}"
            chapters.append(
                ChapterDraft(
                    index=len(chapters),
                    title=_clamp(full_title, f"Глава {roman}"),
                    body=body,
                    part=_clamp_opt(gosudar.CANONICAL_PART),
                    source="prince_ru",
                )
            )

    return SplitResult(
        title=_clamp(gosudar.CANONICAL_TITLE, "Государь"),
        author=_clamp_opt(gosudar.CANONICAL_AUTHOR),
        profile="prince",
        chapters=chapters,
        skipped=skipped,
        language="ru",
        slug=gosudar.CANONICAL_SLUG,
    )


def _find_art_of_war_back_cutoff(lines: list[str], start_line: int) -> int:
    cutoff = _find_back_matter_line(lines, start_line, art_of_war.SKIP_AFTER_TITLES)
    for idx in range(start_line, cutoff):
        stripped = lines[idx].strip()
        if not stripped:
            continue
        prev_blank = idx == 0 or not lines[idx - 1].strip()
        if not prev_blank:
            continue
        if art_of_war.COMMENTARY_START_RE.match(stripped):
            return idx
        m = art_of_war.CHAPTER_HEADING_RE.match(stripped)
        if m:
            num = art_of_war.parse_chapter_number(m.group(1))
            if num == 1 or not art_of_war.is_plausible_inline_subtitle(m.group(2) or ""):
                return idx
    return cutoff


def split_art_of_war(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    lines = text.split("\n")
    skipped: list[str] = []

    raw_candidates: list[tuple[int, int, int, str]] = []
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        m = art_of_war.CHAPTER_HEADING_RE.match(stripped) if stripped else None
        if not m:
            idx += 1
            continue
        num = art_of_war.parse_chapter_number(m.group(1))
        if not num:
            idx += 1
            continue
        inline_sub = (m.group(2) or "").strip()
        if inline_sub:
            if not art_of_war.is_plausible_inline_subtitle(inline_sub):
                idx += 1
                continue
            subtitle_raw = inline_sub
            body_start = idx + 1
        else:
            subtitle_raw, body_start = _consume_subtitle_lines(lines, idx + 1)
        raw_candidates.append((idx, body_start, num, subtitle_raw))
        idx = max(idx + 1, body_start)

    valid_chapters: list[tuple[int, int, int, int, str]] = []
    for c_i, (head_line, body_start, num, subtitle_raw) in enumerate(raw_candidates):
        next_head = (
            raw_candidates[c_i + 1][0]
            if c_i + 1 < len(raw_candidates)
            else _find_art_of_war_back_cutoff(lines, body_start)
        )
        probe_body = paragraphize("\n".join(lines[body_start:next_head]))
        if word_count(probe_body) < 25 or _looks_like_toc(probe_body):
            continue
        valid_chapters.append((head_line, body_start, next_head, num, subtitle_raw))

    candidates_by_num: dict[int, list[tuple[int, int, int, int, str]]] = {}
    for entry in valid_chapters:
        candidates_by_num.setdefault(entry[3], []).append(entry)

    ordered_entries: list[tuple[int, int, int, int, str]] = []
    cursor_line = -1
    for num in art_of_war.CHAPTER_NUMBERS:
        options = [e for e in candidates_by_num.get(num, []) if e[0] > cursor_line]
        if not options:
            skipped.append(f"Глава {num}")
            continue
        chosen = options[0]
        ordered_entries.append(chosen)
        cursor_line = chosen[0]

    chapters: list[ChapterDraft] = []
    if ordered_entries:
        last_body_start = ordered_entries[-1][1]
        back_cutoff = _find_art_of_war_back_cutoff(lines, last_body_start)
        stripped_notes = back_cutoff < len(lines)

        for e_i, (_head_line, body_start, _probe_end, num, subtitle_raw) in enumerate(
            ordered_entries
        ):
            ch_end = (
                ordered_entries[e_i + 1][0]
                if e_i + 1 < len(ordered_entries)
                else back_cutoff
            )
            body = art_of_war.clean_prose_body(
                "\n".join(lines[body_start:ch_end]),
                strip_note_refs=stripped_notes,
            )
            if word_count(body) < 25:
                skipped.append(f"Глава {num} (too short)")
                continue
            subtitle = art_of_war.clean_subtitle(subtitle_raw)
            full_title = f"Глава {num}. {subtitle}" if subtitle else f"Глава {num}"
            chapters.append(
                ChapterDraft(
                    index=len(chapters),
                    title=_clamp(full_title, f"Глава {num}"),
                    body=body,
                    part=_clamp_opt(art_of_war.CANONICAL_PART),
                    source="art_of_war_ru",
                )
            )

    return SplitResult(
        title=_clamp(art_of_war.CANONICAL_TITLE, "Искусство войны"),
        author=_clamp_opt(art_of_war.CANONICAL_AUTHOR),
        profile="art_of_war",
        chapters=chapters,
        skipped=skipped,
        language="ru",
        slug=art_of_war.CANONICAL_SLUG,
    )


def split_meditations(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    lines = text.split("\n")
    skipped: list[str] = []

    raw_candidates: list[tuple[int, int, str, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        parsed = meditations.parse_book_heading(stripped)
        if parsed:
            bnum, roman, canon_part = parsed
            raw_candidates.append((idx, bnum, roman, canon_part))

    valid_books: list[tuple[int, int, int, str, str]] = []
    for c_i, (head_line, bnum, roman, canon_part) in enumerate(raw_candidates):
        body_start = head_line + 1
        next_head = (
            raw_candidates[c_i + 1][0]
            if c_i + 1 < len(raw_candidates)
            else _find_back_matter_line(lines, body_start, meditations.SKIP_AFTER_TITLES)
        )
        probe_body = paragraphize("\n".join(lines[body_start:next_head]))
        if word_count(probe_body) < 25 or _looks_like_toc(probe_body):
            continue
        valid_books.append((head_line, body_start, bnum, roman, canon_part))

    candidates_by_num: dict[int, list[tuple[int, int, int, str, str]]] = {}
    for entry in valid_books:
        candidates_by_num.setdefault(entry[2], []).append(entry)

    ordered_books: list[tuple[int, int, int, str, str]] = []
    cursor_line = -1
    for bnum, roman, canon_part, _tokens in meditations.BOOK_DEFS:
        options = [e for e in candidates_by_num.get(bnum, []) if e[0] > cursor_line]
        if not options:
            skipped.append(canon_part)
            continue
        chosen = options[0]
        ordered_books.append(chosen)
        cursor_line = chosen[0]

    chapters: list[ChapterDraft] = []
    if ordered_books:
        last_body_start = ordered_books[-1][1]
        back_cutoff = _find_back_matter_line(
            lines, last_body_start, meditations.SKIP_AFTER_TITLES
        )

        for b_i, (_head_line, body_start, _bnum, roman, canon_part) in enumerate(
            ordered_books
        ):
            book_end = (
                ordered_books[b_i + 1][0]
                if b_i + 1 < len(ordered_books)
                else back_cutoff
            )
            book_lines = [l.strip() for l in lines[body_start:book_end] if l.strip()]

            epigraph_lines: list[str] = []
            raw_entries: list[tuple[int, int, list[str]]] = []
            for cl in book_lines:
                m_comb = meditations.COMBINED_ENTRY_RE.match(cl)
                if m_comb:
                    s_num, e_num = int(m_comb.group(1)), int(m_comb.group(2))
                    raw_entries.append((s_num, e_num, [cl]))
                    continue
                m_single = meditations.ENTRY_START_RE.match(cl)
                if m_single:
                    num = int(m_single.group(1))
                    raw_entries.append((num, num, [cl]))
                    continue
                if not raw_entries:
                    epigraph_lines.append(cl)
                else:
                    raw_entries[-1][2].append(cl)

            formatted_entries: list[tuple[int, int, str]] = []
            for s_num, e_num, paras in raw_entries:
                formatted = meditations.format_entry_paragraphs(paras, strip_note_refs=True)
                if formatted:
                    formatted_entries.append((s_num, e_num, formatted))

            if not formatted_entries:
                fallback_body = meditations.format_entry_paragraphs(
                    book_lines, strip_note_refs=True
                )
                if word_count(fallback_body) >= MIN_CHAPTER_WORDS:
                    chapters.append(
                        ChapterDraft(
                            index=len(chapters),
                            title=_clamp(f"Книга {roman}", canon_part),
                            body=fallback_body,
                            part=_clamp_opt(canon_part),
                            source="meditations_ru",
                        )
                    )
                continue

            if epigraph_lines:
                epigraph = meditations.format_entry_paragraphs(
                    epigraph_lines, strip_note_refs=True
                )
                if epigraph:
                    s0, e0, body0 = formatted_entries[0]
                    formatted_entries[0] = (s0, e0, f"{epigraph}\n\n{body0}")

            groups = meditations.partition_entries_balanced(
                formatted_entries,
                max_chars=meditations.MAX_GROUP_CHARS,
                target_chars=meditations.TARGET_DAILY_CHARS,
            )
            for grp in groups:
                first_n = grp[0][0]
                last_n = grp[-1][1]
                title = meditations.format_group_title(roman, first_n, last_n)
                body = "\n\n".join(item[2] for item in grp)
                if word_count(body) < MIN_CHAPTER_WORDS:
                    skipped.append(f"{title} (too short)")
                    continue
                chapters.append(
                    ChapterDraft(
                        index=len(chapters),
                        title=_clamp(title, f"Книга {roman}"),
                        body=body,
                        part=_clamp_opt(canon_part),
                        source="meditations_ru",
                    )
                )

    return SplitResult(
        title=_clamp(meditations.CANONICAL_TITLE, "Размышления"),
        author=_clamp_opt(meditations.CANONICAL_AUTHOR),
        profile="meditations",
        chapters=chapters,
        skipped=skipped,
        language="ru",
        slug=meditations.CANONICAL_SLUG,
    )


def split_seneca(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    lines = text.split("\n")
    skipped: list[str] = []

    raw_candidates: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        m = seneca.LETTER_HEADING_RE.match(stripped)
        if not m:
            continue
        num = seneca.parse_letter_number(m.group(1))
        if num is not None:
            raw_candidates.append((idx, num))

    valid_letters: list[tuple[int, int, int]] = []
    for c_i, (head_line, num) in enumerate(raw_candidates):
        body_start = head_line + 1
        next_head = (
            raw_candidates[c_i + 1][0]
            if c_i + 1 < len(raw_candidates)
            else _find_back_matter_line(lines, body_start, seneca.SKIP_AFTER_TITLES)
        )
        probe_body = paragraphize("\n".join(lines[body_start:next_head]))
        if word_count(probe_body) < 25 or _looks_like_toc(probe_body):
            continue
        valid_letters.append((head_line, body_start, num))

    candidates_by_num: dict[int, list[tuple[int, int, int]]] = {}
    for entry in valid_letters:
        candidates_by_num.setdefault(entry[2], []).append(entry)

    ordered_entries: list[tuple[int, int, int]] = []
    cursor_line = -1
    for num in seneca.LETTER_NUMBERS:
        options = [e for e in candidates_by_num.get(num, []) if e[0] > cursor_line]
        if not options:
            skipped.append(f"Письмо {num}")
            continue
        chosen = options[0]
        ordered_entries.append(chosen)
        cursor_line = chosen[0]

    chapters: list[ChapterDraft] = []
    if ordered_entries:
        last_body_start = ordered_entries[-1][1]
        back_cutoff = _find_back_matter_line(
            lines, last_body_start, seneca.SKIP_AFTER_TITLES
        )

        for e_i, (_head_line, body_start, num) in enumerate(ordered_entries):
            ch_end = (
                ordered_entries[e_i + 1][0]
                if e_i + 1 < len(ordered_entries)
                else back_cutoff
            )
            body = seneca.clean_letter_body(
                "\n".join(lines[body_start:ch_end]),
                letter_num=num,
                strip_note_refs=True,
                paragraphize_sections=True,
                strip_section_numbers=True,
            )
            if word_count(body) < 25:
                skipped.append(f"Письмо {num} (too short)")
                continue
            title = seneca.format_letter_title(num)
            part = seneca.book_part_for_letter(num)
            chapters.append(
                ChapterDraft(
                    index=len(chapters),
                    title=_clamp(title, f"Письмо {num}"),
                    body=body,
                    part=_clamp_opt(part),
                    source="seneca_ru",
                )
            )

    return SplitResult(
        title=_clamp(seneca.CANONICAL_TITLE, "Нравственные письма к Луцилию"),
        author=_clamp_opt(seneca.CANONICAL_AUTHOR),
        profile="seneca",
        chapters=chapters,
        skipped=skipped,
        language="ru",
        slug=seneca.CANONICAL_SLUG,
    )


def split_generic(book: ExtractedBook) -> SplitResult:
    text = paragraphize(book.text)
    if book.html:
        soup = safe_html_soup(book.html)
        headings = soup.find_all(["h1", "h2", "h3"])
        if len(headings) >= 4:
            html_split = _split_html_headings(book, soup)
            if html_split.chapters:
                return html_split

    chapters = _split_text_headings(text)
    if len(chapters) < 4:
        chapters = _split_short_title_blocks(text)
    if len(chapters) < 2:
        if text and word_count(text) >= MIN_CHAPTER_WORDS:
            chapters = [
                ChapterDraft(
                    index=0,
                    title=_clamp(book.title, "Untitled"),
                    body=text,
                    source="whole-file",
                )
            ]
        else:
            chapters = []
    return SplitResult(
        title=_clamp(book.title or book.filename, "Book"),
        author=_clamp_opt(book.author),
        profile="generic",
        chapters=chapters,
        language=book.language,
    )


def _split_html_headings(book: ExtractedBook, soup) -> SplitResult:
    from bs4 import Tag

    chapters: list[ChapterDraft] = []
    current_title = book.title or "Opening"
    current_part = None
    fragment_parts: list[str] = []

    def flush() -> None:
        if not fragment_parts:
            return
        frag_soup = safe_html_soup("".join(fragment_parts))
        body = _soup_to_paragraphs(frag_soup)
        if word_count(body) < MIN_CHAPTER_WORDS or _looks_like_toc(body):
            return
        if BACK_MATTER_HEADING_RE.match(current_title.strip()):
            return
        chapters.append(
            ChapterDraft(
                index=len(chapters),
                title=_clamp(current_title.strip(), f"Section {len(chapters) + 1}"),
                body=body,
                part=_clamp_opt(current_part),
                source="html-heading",
            )
        )

    for tag in soup.find_all(["script", "style", "nav"]):
        tag.decompose()
    root = soup.body or soup

    def _walk(node) -> None:
        nonlocal current_title, current_part, fragment_parts
        for child in getattr(node, "children", []):
            if isinstance(child, Tag) and child.name in {"h1", "h2", "h3"}:
                flush()
                fragment_parts = []
                heading = child.get_text(" ", strip=True)
                if PART_HEADING.match(heading):
                    current_part = heading
                    current_title = heading
                else:
                    current_title = heading
            elif isinstance(child, Tag) and child.find(["h1", "h2", "h3"]):
                _walk(child)
            else:
                fragment_parts.append(str(child))

    _walk(root)
    flush()
    if len(chapters) < 3:
        return SplitResult(
            title=_clamp(book.title or book.filename, "Book"),
            author=_clamp_opt(book.author),
            profile="generic",
            chapters=_split_text_headings(book.text),
            language=book.language,
        )
    return SplitResult(
        title=_clamp(book.title or book.filename, "Book"),
        author=_clamp_opt(book.author),
        profile="generic",
        chapters=chapters,
        language=book.language,
    )


def _split_text_headings(text: str) -> list[ChapterDraft]:
    lines = text.split("\n")
    end_limit = _find_back_matter_line(lines, 0, ("Примечания", "Комментарии"))
    lines = lines[:end_limit]
    starts: list[tuple[int, int, str]] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue
        if BARE_CHAPTER_NUM_RE.match(stripped):
            subtitle, body_start = _consume_subtitle_lines(lines, i + 1)
            head = stripped.rstrip(".")
            full_title = f"{head}. {subtitle}" if subtitle else stripped
            starts.append((i, body_start, full_title))
            i = max(i + 1, body_start)
            continue
        if GENERIC_HEADING.match(stripped):
            clean_head = re.sub(r"^#+\s*", "", stripped)
            starts.append((i, i + 1, clean_head))
        i += 1
    return _slices_from_line_starts(lines, starts)


def _split_short_title_blocks(text: str) -> list[ChapterDraft]:
    """Split on isolated short title lines — the Tarasov-without-profile fallback."""
    lines = text.split("\n")
    starts: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or len(stripped) > 90:
            continue
        if stripped.endswith((".", "?", "!", ";", ":")):
            continue
        if len(stripped.split()) > 16:
            continue
        prev_blank = i == 0 or not lines[i - 1].strip()
        nxt = next((lines[j] for j in range(i + 1, min(i + 4, len(lines))) if lines[j].strip()), "")
        if prev_blank and nxt and len(nxt) > 40:
            starts.append((i, i + 1, stripped))
    return _slices_from_line_starts(lines, starts)


def _slices_from_line_starts(
    lines: list[str],
    starts: list[tuple[int, int, str]],
) -> list[ChapterDraft]:
    if not starts:
        return []
    chapters: list[ChapterDraft] = []
    part = None
    for i, (_line_no, body_start, title) in enumerate(starts):
        if PART_HEADING.match(title) and not BARE_CHAPTER_NUM_RE.match(title.split(".")[0]):
            part = title
        end = starts[i + 1][0] if i + 1 < len(starts) else len(lines)
        body_lines = lines[body_start:end]
        body = paragraphize("\n".join(body_lines))
        if word_count(body) < MIN_CHAPTER_WORDS:
            continue
        if _looks_like_toc(body):
            continue
        clean_title = re.sub(r"^#+\s*", "", title)
        chapters.append(
            ChapterDraft(
                index=len(chapters),
                title=_clamp(clean_title, f"Section {len(chapters) + 1}"),
                body=body,
                part=_clamp_opt(part),
                source="text-heading",
            )
        )
    return chapters


def _looks_like_toc(body: str) -> bool:
    titles = [s.title for s in tarasov.SECTIONS]
    hits = sum(1 for t in titles if normalize_title(t) and normalize_title(t) in normalize_title(body))
    if hits >= 8 and word_count(body) < 400:
        return True
    lines = [ln.strip() for ln in body.split("\n") if ln.strip()]
    if len(lines) >= 12:
        short = sum(1 for ln in lines if len(ln) < 70 and not ln.endswith("."))
        if short / len(lines) > 0.8:
            return True
    return False


def _strip_leading_part_banner(body: str) -> str:
    lines = body.split("\n")
    while lines and PART_HEADING.match(lines[0].strip()):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
        if lines and len(lines[0].strip()) < 90 and not lines[0].strip().endswith("."):
            lines.pop(0)
    tail_window = max(0, len(lines) - 12)
    for idx in range(tail_window, len(lines)):
        if PART_HEADING.match(lines[idx].strip()):
            lines = lines[:idx]
            break
    return paragraphize("\n".join(lines))
