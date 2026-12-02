from __future__ import annotations

import re

from django.test import Client

from onechapter.ingest.extract import ExtractedBook
from onechapter.ingest.seneca import (
    LETTER_NUMBERS,
    MAX_DAILY_CHARS,
    book_part_for_letter,
    int_to_roman,
    parse_letter_number,
)
from onechapter.ingest.split import split_extracted
from onechapter.telegram_format import format_chapter_messages


def _synthetic_seneca_text(*, include_homoglyphs: bool = True, include_back_matter: bool = True) -> str:
    parts: list[str] = [
        "Луций Анней Сенека",
        "",
        "Нравственные Письма к Луцилию",
        "",
    ]
    for num in LETTER_NUMBERS:
        roman = int_to_roman(num)
        if include_homoglyphs and num in {10, 90, 100, 110, 124}:
            # Inject Cyrillic Х and С homoglyphs as seen in Russian MOBI editions
            roman_hdr = roman.replace("X", "Х").replace("C", "С")
        else:
            roman_hdr = roman

        parts.extend([f"Письмо {roman_hdr}", "", "Сенека приветствует Луцилия!", ""])

        if num == 28:
            parts.extend(
                [
                    '(1) Ты полагаешь, будто ни с кем такого не бывало. Пусть бы, как говорит наш Вергилий '
                    '"Столько же книжных ларей ты мог бы купить дешевле!" Но тот все же упорно считал, что знания '
                    'домочадцев - это его знания. (8) Тот же Сателлий стал подзадоривать Сабина. (9) Получи теперь '
                    'то, что я должен. Будь здоров... "города и берег исчезли"[96], - за тобою везде последуют твои пороки. '
                    '(2) От себя не убежишь! Надо сбросить с души ее груз, а до того ни одно место тебе не понравится. '
                    '- (3) "Но как же странствия?" - Важно, каким ты приезжаешь, а не куда приезжаешь. Будь здоров.',
                    "",
                ]
            )
            continue

        if num == 4:
            # One single >4,000-char paragraph with inline (1)..(6) section markers
            secs = [
                f"({s}) Размышление {s} из четвертого письма о спокойствии духа, страхе смерти и мере желаний.[{s}] "
                + ("Подробное рассуждение о том, как укрепить дух против превратностей фортуны. " * 8)
                for s in range(1, 7)
            ]
            parts.extend([" ".join(secs).strip() + " Будь здоров.", ""])
            continue

        if num == 114:
            parts.extend(
                [
                    '(1) Ты спрашиваешь о порче речи и нравов.[480] Так и писал [Меценат, "О моем образе жизни"] '
                    '(2) причудливо и запутанно, изобличая слабость духа, (3) хотя и не без таланта. Будь здоров.',
                    "",
                ]
            )
            continue

        parts.extend(
            [
                f"(1) Первый раздел письма {num} к Луцилию о ценности времени и внутреннем покое.[{num}] "
                + ("Удержишь сегодняшний день - меньше будешь зависеть от завтрашнего. " * 4)
                + f" (2) Второй раздел письма {num}, (3) где мысль продолжается без разрыва фразы. Будь здоров.",
                "",
            ]
        )

    if include_back_matter:
        parts.extend(
            [
                "Приложение",
                "",
                "С. А. Ошеров. Сенека. От Рима к миру",
                "",
                ("Вступительная и заключительная научная статья о мировоззрении Сенеки. " * 10).strip(),
                "",
                "Примечания",
                "",
                "1",
                "Справочное примечание составителя комментариев.",
            ]
        )
    return "\n".join(parts)


def test_parse_letter_number_normalizes_cyrillic_homoglyphs():
    assert parse_letter_number("I") == 1
    assert parse_letter_number("Х") == 10  # Cyrillic Х
    assert parse_letter_number("ХС") == 90  # Cyrillic Х + С
    assert parse_letter_number("СХ") == 110  # Cyrillic С + Х
    assert parse_letter_number("СXXIV") == 124  # Cyrillic С + Latin XXIV
    assert parse_letter_number("42") == 42
    assert parse_letter_number("125") is None
    assert parse_letter_number("IIII") is None


def test_seneca_profile_splits_124_letters_cleans_noise_repairs_letter_28_and_paragraphizes():
    book = ExtractedBook(
        filename="_lutcij_annej_seneka_nravstvennie_pisma_k_lutciliyu_608e1d58.mobi",
        text=_synthetic_seneca_text(),
        title="Нравственные письма к Луцилию",
        author="Луций Анней Сенека",
        language="ru",
    )
    result = split_extracted(book)

    assert result.profile == "seneca"
    assert result.slug == "pisma-k-lutsiliyu"
    assert result.title == "Нравственные письма к Луцилию"
    assert result.author == "Луций Анней Сенека"
    assert result.language == "ru"
    assert result.skipped == []

    # All 124 letters represented (Letter 4 splits into 2 parts -> 125 chapters total)
    assert len(result.chapters) == 125
    assert result.chapters[0].title == "Письмо 1 (I)"
    assert result.chapters[0].part == "Книга I"
    assert result.chapters[-1].title == "Письмо 124 (CXXIV)"
    assert result.chapters[-1].part == "Книга XX"

    # Letter 4 giant wall of text was paragraphized at (1)..(6) and split into 2 balanced parts
    letter4_parts = [ch for ch in result.chapters if ch.title.startswith("Письмо 4 (IV)")]
    assert len(letter4_parts) == 2
    assert letter4_parts[0].title == "Письмо 4 (IV) (часть 1/2)"
    assert letter4_parts[1].title == "Письмо 4 (IV) (часть 2/2)"
    for part in letter4_parts:
        assert "\n\n" in part.body
        assert len(part.body) <= MAX_DAILY_CHARS

    # Letter 28 source splice is cleanly repaired
    ch28 = [ch for ch in result.chapters if ch.title == "Письмо 28 (XXVIII)"][0]
    assert ch28.part == book_part_for_letter(28) == "Книга III"
    assert "Столько же книжных ларей" not in ch28.body
    assert 'как говорит наш Вергилий, "города и берег исчезли"' in ch28.body
    assert '\n\n- "Но как же странствия?"' in ch28.body

    # Letter 114 preserves editorial prose bracket while stripping [480]
    ch114 = [ch for ch in result.chapters if ch.title == "Письмо 114 (CXIV)"][0]
    assert '[Меценат, "О моем образе жизни"]' in ch114.body
    assert "[480]" not in ch114.body

    # Mid-sentence (3) in normal letters does NOT split a sentence across paragraphs, and (N) tags are stripped
    ch1 = result.chapters[0]
    assert "Второй раздел письма 1, где мысль продолжается" in ch1.body

    full_body = "\n\n".join(ch.body for ch in result.chapters)
    assert "Ошеров" not in full_body
    assert "Справочное примечание" not in full_body
    assert not re.search(r"\[\d+\]", full_body)
    assert not re.search(r"\(\d{1,2}\)", full_body)

    # Every daily unit fits in a single Telegram message
    for idx, ch in enumerate(result.chapters):
        nxt = result.chapters[idx + 1].title if idx + 1 < len(result.chapters) else None
        msgs = format_chapter_messages(
            day=idx + 1,
            total=len(result.chapters),
            title=ch.title,
            part=ch.part,
            body=ch.body,
            next_title=nxt,
            book_title=result.title,
        )
        assert len(msgs) == 1, f"Day {idx + 1} ({ch.title}) overflowed Telegram limit"


def test_ingest_seneca_stores_canonical_slug_and_russian_lang(data_dir, tmp_path):
    from onechapter.library import bootstrap, ingest_file

    bootstrap()
    sample = tmp_path / "seneka-pisma-k-lutsiliyu-sample.txt"
    sample.write_text(_synthetic_seneca_text(), encoding="utf-8")
    ingested = ingest_file(sample)

    assert ingested["slug"] == "pisma-k-lutsiliyu"
    assert ingested["title"] == "Нравственные письма к Луцилию"
    assert ingested["author"] == "Луций Анней Сенека"
    assert ingested["language"] == "ru"
    assert ingested["profile"] == "seneca"
    assert ingested["chapter_count"] == 125

    client = Client()
    start_resp = client.post("/book/pisma-k-lutsiliyu/start", follow=True)
    assert start_resp.status_code == 200
    html = start_resp.content.decode("utf-8")
    assert '<article class="chapter" lang="ru">' in html
    assert "Письмо 1 (I)" in html
