from __future__ import annotations

from datetime import timedelta

from onechapter.ingest.extract import ExtractedBook
from onechapter.ingest.gosudar import ROMAN_NUMERALS
from onechapter.ingest.split import (
    MAX_DAILY_CHAPTER_CHARS,
    MAX_SPLIT_PART_CHARS,
    ChapterDraft,
    SplitResult,
    parse_part_title,
    split_chapter_body,
    split_extracted,
    split_long_chapters,
)
from onechapter.telegram_format import format_chapter_messages


def test_split_long_chapters_keeps_short_chapters_intact_and_splits_only_large_ones():
    short_body = ("Короткий абзац текста о медленном чтении. " * 20).strip()
    assert len(short_body) <= MAX_DAILY_CHAPTER_CHARS

    # 10 paragraphs x ~1,100 chars each (~11,000 chars total) -> should split into 4 balanced parts
    long_paras = [
        f"Абзац {i}. " + ("Подробное рассуждение о природе власти и сохранении государства. " * 16).strip()
        for i in range(1, 11)
    ]
    long_body = "\n\n".join(long_paras)
    assert len(long_body) > 10_000

    raw = SplitResult(
        title="Государь",
        author="Никколо Макиавелли",
        profile="prince",
        language="ru",
        slug="gosudar",
        chapters=[
            ChapterDraft(index=0, title="Глава I. Короткая глава", body=short_body, part="Государь"),
            ChapterDraft(index=1, title="Глава III. О смешанных государствах", body=long_body, part="Государь"),
            ChapterDraft(index=2, title="Глава V. Еще одна короткая", body=short_body, part="Государь"),
        ],
    )

    result = split_long_chapters(raw)

    # First and last chapters stay untouched; only Глава III splits
    assert result.chapters[0].title == "Глава I. Короткая глава"
    assert result.chapters[0].body == short_body
    assert result.chapters[-1].title == "Глава V. Еще одна короткая"
    assert result.chapters[-1].body == short_body

    mid = result.chapters[1:-1]
    assert len(mid) == 4
    assert [ch.index for ch in result.chapters] == list(range(len(result.chapters)))
    for idx, ch in enumerate(mid, start=1):
        assert ch.title == f"Глава III. О смешанных государствах (часть {idx}/{len(mid)})"
        assert ch.part == "Государь"
        assert len(ch.body) <= MAX_SPLIT_PART_CHARS
        base, pnum, ptotal = parse_part_title(ch.title)
        assert base == "Глава III. О смешанных государствах"
        assert (pnum, ptotal) == (idx, len(mid))
        msgs = format_chapter_messages(
            day=ch.index + 1,
            total=len(result.chapters),
            title=ch.title,
            part=ch.part,
            body=ch.body,
            next_title=result.chapters[ch.index + 1].title,
            book_title=result.title,
        )
        assert len(msgs) == 1

    # Exact text fidelity across split parts
    assert "\n\n".join(ch.body for ch in mid) == long_body


def test_split_long_chapters_uses_english_part_label_for_non_cyrillic_books():
    paras = [
        f"Paragraph {i}. " + ("A thoughtful reflection on strategy, patience, and statecraft. " * 18).strip()
        for i in range(1, 7)
    ]
    raw = SplitResult(
        title="The Prince",
        author="Niccolo Machiavelli",
        profile="prince",
        language="en",
        chapters=[ChapterDraft(index=0, title="Chapter III. Mixed Principalities", body="\n\n".join(paras))],
    )

    result = split_long_chapters(raw)
    assert len(result.chapters) >= 2
    assert result.chapters[0].title == f"Chapter III. Mixed Principalities (Part 1/{len(result.chapters)})"
    assert result.chapters[-1].title == f"Chapter III. Mixed Principalities (Part {len(result.chapters)}/{len(result.chapters)})"
    assert all(len(ch.body) <= MAX_SPLIT_PART_CHARS for ch in result.chapters)


def test_split_chapter_body_splits_single_oversized_paragraph_at_sentences():
    sentences = [
        f"Sentence {i} discusses why concise daily reading sticks better than marathons."
        for i in range(1, 100)
    ]
    wall = " ".join(sentences)
    assert len(wall) > 7_000
    assert "\n\n" not in wall

    parts = split_chapter_body(wall)
    assert len(parts) >= 3
    assert all(len(p) <= MAX_SPLIT_PART_CHARS for p in parts)
    assert all(p.endswith(".") for p in parts)
    assert " ".join(parts) == wall


def test_split_extracted_splits_only_oversized_gosudar_chapter():
    lines: list[str] = [
        "Никколо Макиавелли",
        "",
        "Государь",
        "",
        "Никколо Макиавелли - его светлости Лоренцо деи Медичи",
        "",
        ("Вступительный абзац посвящения правителю Флоренции о долгом опыте изучения истории. " * 6).strip(),
        "",
    ]
    for roman in ROMAN_NUMERALS:
        lines.extend([f"ГЛАВА {roman}", "", f"ЗАГОЛОВОК ГЛАВЫ {roman}", ""])
        if roman == "III":
            for p_i in range(1, 9):
                lines.append(
                    f"Абзац {p_i} большой главы III. "
                    + ("Подробный разбор смешанных государств и поведения нового государя. " * 18).strip()
                )
                lines.append("")
        else:
            lines.append((f"Короткий абзац рассуждения для главы {roman} о законах и доблести. " * 6).strip())
            lines.append("")

    book = ExtractedBook(
        filename="nikkolo_makiavelli-gosudar.txt",
        text="\n".join(lines),
        title="Государь",
        author="Никколо Макиавелли",
        language="ru",
    )
    result = split_extracted(book)

    assert result.profile == "prince"
    assert result.slug == "gosudar"
    # 26 intact chapters + Chapter III split into 3-4 parts
    assert len(result.chapters) >= 29
    ch3_parts = [ch for ch in result.chapters if ch.title.startswith("Глава III.")]
    assert len(ch3_parts) >= 3
    assert all("(часть " in ch.title for ch in ch3_parts)
    other_chapters = [ch for ch in result.chapters if not ch.title.startswith("Глава III.")]
    assert len(other_chapters) == 26
    assert all("(часть " not in ch.title for ch in other_chapters)


def test_reprocess_splitting_long_chapters_preserves_reflections_and_realigns_plans(data_dir):
    from onechapter.db import init_db
    from onechapter.library import (
        add_reflection,
        get_chapter,
        get_or_create_telegram_reader,
        get_plan,
        record_delivery,
        reflections_for,
        start_book,
        state_for_plan,
        upsert_book_from_split,
    )
    from onechapter.reader.models import Plan
    from onechapter.reading import today_in

    init_db()

    # Initial 4-chapter unsplit book (e.g. old production state before long-chapter splitting)
    initial_split = SplitResult(
        title="Государь",
        author="Никколо Макиавелли",
        profile="prince",
        language="ru",
        slug="gosudar",
        chapters=[
            ChapterDraft(index=0, title="Посвящение", body="Короткое посвящение правителю.", part="Государь"),
            ChapterDraft(index=1, title="Глава I. О государствах", body="Короткая первая глава.", part="Государь"),
            ChapterDraft(
                index=2,
                title="Глава III. О смешанных государствах",
                body="Часть первая текста.\n\nЧасть вторая текста.\n\nЧасть третья текста.",
                part="Государь",
            ),
            ChapterDraft(index=3, title="Глава IV. О царстве Дария", body="Четвертая глава.", part="Государь"),
        ],
    )
    book = upsert_book_from_split(None, initial_split, slug="gosudar", filename="gosudar.mobi", language="ru")
    ch2_before = get_chapter(None, book.id, 2)

    # Reader A: already received today's full Chapter III (pos 2) via Telegram -> tomorrow should get Chapter IV!
    reader_a = get_or_create_telegram_reader(1001, "Reader A")
    state_a = start_book(None, reader_a.id, book.id)
    plan_a = Plan.objects.get(id=state_a.plan_id)
    today_a = today_in(reader_a.timezone)
    plan_a.started_on = today_a - timedelta(days=2)  # elapsed=2 -> pos 2 (Глава III)
    plan_a.save(update_fields=["started_on"])
    record_delivery(None, plan_a.id, today_a, 2, "telegram")
    add_reflection(None, plan_a.id, 2, "Важная мысль из третьей главы", source_channel="telegram")

    # Reader B: also on pos 2 (Глава III), but has NOT received today's delivery yet -> today should deliver part 1/3!
    reader_b = get_or_create_telegram_reader(1002, "Reader B")
    state_b = start_book(None, reader_b.id, book.id)
    plan_b = Plan.objects.get(id=state_b.plan_id)
    today_b = today_in(reader_b.timezone)
    plan_b.started_on = today_b - timedelta(days=2)  # elapsed=2 -> pos 2 (Глава III)
    plan_b.save(update_fields=["started_on"])

    # Reader C: already finished the 4-chapter book -> should remain finished after expansion!
    reader_c = get_or_create_telegram_reader(1003, "Reader C")
    state_c = start_book(None, reader_c.id, book.id)
    plan_c = Plan.objects.get(id=state_c.plan_id)
    today_c = today_in(reader_c.timezone)
    plan_c.started_on = today_c - timedelta(days=3)  # elapsed=3 -> finished
    plan_c.save(update_fields=["started_on"])

    # Reprocess splits Chapter III (old pos 2) into 3 parts (new pos 2, 3, 4), pushing Chapter IV to pos 5
    expanded_split = SplitResult(
        title="Государь",
        author="Никколо Макиавелли",
        profile="prince",
        language="ru",
        slug="gosudar",
        chapters=[
            ChapterDraft(index=0, title="Посвящение", body="Короткое посвящение правителю.", part="Государь"),
            ChapterDraft(index=1, title="Глава I. О государствах", body="Короткая первая глава.", part="Государь"),
            ChapterDraft(
                index=2,
                title="Глава III. О смешанных государствах (часть 1/3)",
                body="Часть первая текста.",
                part="Государь",
            ),
            ChapterDraft(
                index=3,
                title="Глава III. О смешанных государствах (часть 2/3)",
                body="Часть вторая текста.",
                part="Государь",
            ),
            ChapterDraft(
                index=4,
                title="Глава III. О смешанных государствах (часть 3/3)",
                body="Часть третья текста.",
                part="Государь",
            ),
            ChapterDraft(index=5, title="Глава IV. О царстве Дария", body="Четвертая глава.", part="Государь"),
        ],
    )
    upsert_book_from_split(
        None,
        expanded_split,
        slug="gosudar",
        filename="gosudar.mobi",
        language="ru",
        allow_replace=True,
    )

    # Part 1/3 inherited old Chapter III's ID and reflections
    ch2_after = get_chapter(None, book.id, 2)
    assert ch2_after.id == ch2_before.id
    assert ch2_after.title == "Глава III. О смешанных государствах (часть 1/3)"
    notes_a = reflections_for(None, plan_a.id, 2)
    assert len(notes_a) == 1
    assert notes_a[0].body == "Важная мысль из третьей главы"

    # Reader A (already got Глава III today): unlocked through pos 4 (часть 3/3), so tomorrow is pos 5 (Глава IV)
    new_state_a = state_for_plan(None, get_plan(None, reader_a.id, book.id))
    assert new_state_a.unlocked_through == 4
    assert get_chapter(None, book.id, new_state_a.unlocked_through + 1).title == "Глава IV. О царстве Дария"

    # Reader B (hasn't gotten Глава III yet today): unlocked through pos 2 (часть 1/3)
    new_state_b = state_for_plan(None, get_plan(None, reader_b.id, book.id))
    assert new_state_b.unlocked_through == 2
    assert get_chapter(None, book.id, new_state_b.today_position).title == (
        "Глава III. О смешанных государствах (часть 1/3)"
    )

    # Reader C (already finished): stays finished
    new_state_c = state_for_plan(None, get_plan(None, reader_c.id, book.id))
    assert new_state_c.finished is True
    assert new_state_c.unlocked_through == 5
