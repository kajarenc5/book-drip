from __future__ import annotations

from django.test import Client

from onechapter.ingest.extract import ExtractedBook
from onechapter.ingest.meditations import BOOK_DEFS, parse_book_heading
from onechapter.ingest.split import split_extracted
from onechapter.telegram_format import format_chapter_messages


def _synthetic_meditations_text(
    *,
    heading_style: str = "ordinal",
    include_prefaces: bool = True,
    include_back_matter: bool = True,
) -> str:
    parts: list[str] = [
        "Марк Аврелий Антонин",
        "",
        "Размышления",
        "",
    ]
    if include_prefaces:
        parts.extend(
            [
                "Предисловие к первому изданию",
                "",
                ("В настоящем издании читателю предлагается новый перевод Размышлений Марка Аврелия. " * 6).strip(),
                "",
                "Предисловие ко второму изданию",
                "",
                ("Текст перевода был сверен и поправлен по замечаниям рецензентов. " * 5).strip(),
                "",
                "А. Гаврилов Петербург, июнь 1992 г.",
                "",
            ]
        )

    for bnum, roman, canon_part, _tokens in BOOK_DEFS:
        if heading_style == "roman":
            heading = f"Книга {roman}"
        elif heading_style == "arabic":
            heading = f"Книга {bnum}"
        else:
            heading = canon_part
        parts.extend([heading, ""])
        if bnum == 2:
            parts.extend(["Писано в области квадов близ Грана.", ""])
        elif bnum == 3:
            parts.extend(["Писано в Карнунте.", ""])

        for entry_num in range(1, 9):
            if bnum == 7 and entry_num == 5:
                parts.extend(
                    [
                        "5.",
                        "... И то, что землей рождено,",
                        "В нее же уйдет, а эфира дитя",
                        "Вернется обратно в небесный предел",
                        (
                            "или так: распадение переплетений атомов и какое-то такое расточение "
                            "бесчувственных стихий в общем потоке природы."
                        ),
                        "",
                    ]
                )
                continue
            if bnum == 8 and entry_num == 4:
                parts.extend(
                    [
                        "4. 5. Что они будут делать все то же, хоть разорвись. Во-первых, уйди от смятения, "
                        "потому что все по природе целого и скоро пройдет, как прошло для Адриана и Августа.",
                        "",
                    ]
                )
                continue
            if bnum == 8 and entry_num == 5:
                continue
            if bnum == 1 and entry_num == 8:
                # Oversized single entry (~3,750 chars) that still fits in one Telegram message
                long_entry = (
                    "8. От отца нестроптивость, неколебимое пребывание в том, что было обдумано и решено. "
                    + ("Выслушивание тех, кто может предложить нечто на общую пользу, и выносливость. " * 47)
                ).strip()
                parts.extend([long_entry, ""])
                continue
            parts.extend(
                [
                    (
                        f"{entry_num}. Синтетическая запись {entry_num} из книги {roman} "
                        f"о разуме, спокойствии, долге и согласии с природой целого.[1] " * 5
                    ).strip(),
                    "",
                ]
            )

    if include_back_matter:
        parts.extend(
            [
                "Примечания",
                "",
                "1. Экзегетический комментарий переводчика к греческому тексту.",
            ]
        )
    return "\n".join(parts)


def test_parse_book_heading_supports_all_russian_ordinals_and_numerals():
    # Ensures Cyrillic 'с' inside шестая/седьмая/восьмая/десятая is never corrupted.
    for bnum, roman, canon_part, _tokens in BOOK_DEFS:
        assert parse_book_heading(canon_part) == (bnum, roman, canon_part)
        assert parse_book_heading(f"Книга {roman}") == (bnum, roman, canon_part)
        assert parse_book_heading(f"Книга {bnum}") == (bnum, roman, canon_part)
    assert parse_book_heading("Четвёртая книга") == (4, "IV", "Четвертая книга")
    assert parse_book_heading("Книга ХII") == (12, "XII", "Двенадцатая книга")


def test_meditations_profile_groups_entries_strips_prefaces_and_preserves_epigraphs_and_verse():
    book = ExtractedBook(
        filename="mark_avrelij_antonin-razmishleniya-1489919138.mobi",
        text=_synthetic_meditations_text(),
        title="Размышления",
        author="Марк Аврелий",
        language="ru",
    )
    result = split_extracted(book)

    assert result.profile == "meditations"
    assert result.slug == "razmyshleniya"
    assert result.title == "Размышления"
    assert result.author == "Марк Аврелий"
    assert result.language == "ru"
    assert result.skipped == []
    assert len(result.chapters) >= 12

    full_body = "\n\n".join(ch.body for ch in result.chapters)
    assert "Предисловие" not in full_body
    assert "Гаврилов" not in full_body
    assert "Экзегетический комментарий" not in full_body
    assert "[1]" not in full_body

    # Epigraphs preserved at the start of Books II and III
    book2_chapters = [ch for ch in result.chapters if ch.part == "Вторая книга"]
    book3_chapters = [ch for ch in result.chapters if ch.part == "Третья книга"]
    assert book2_chapters and book2_chapters[0].body.startswith("Писано в области квадов близ Грана.")
    assert book3_chapters and book3_chapters[0].body.startswith("Писано в Карнунте.")

    # Book I entry #8 (~3,700 chars) stays atomic and fits in 1 Telegram message
    entry_1_8 = [ch for ch in result.chapters if ch.title == "Книга I · 8"]
    assert len(entry_1_8) == 1
    assert 3_600 < len(entry_1_8[0].body) <= 3_800

    # Book VII verse stanza preserves single newlines between short lines
    book7_text = "\n\n".join(ch.body for ch in result.chapters if ch.part == "Седьмая книга")
    assert "... И то, что землей рождено,\nВ нее же уйдет, а эфира дитя\nВернется обратно в небесный предел\n\nили так:" in book7_text

    # Every daily unit fits cleanly in one Telegram message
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


def test_meditations_profile_handles_roman_book_headings():
    book = ExtractedBook(
        filename="marcus-aurelius-naedine.fb2",
        text=_synthetic_meditations_text(heading_style="roman", include_prefaces=False),
        title="Наедине с собой",
        author="Марк Аврелий",
        language="ru",
    )
    result = split_extracted(book)
    assert result.profile == "meditations"
    assert result.slug == "razmyshleniya"
    assert result.skipped == []
    assert {ch.part for ch in result.chapters} == {canon for _, _, canon, _ in BOOK_DEFS}


def test_ingest_meditations_stores_canonical_slug_and_russian_lang(data_dir, tmp_path):
    from onechapter.library import bootstrap, ingest_file

    bootstrap()
    sample = tmp_path / "mark_avrelij_antonin-razmishleniya-sample.txt"
    sample.write_text(_synthetic_meditations_text(), encoding="utf-8")
    ingested = ingest_file(sample)

    assert ingested["slug"] == "razmyshleniya"
    assert ingested["title"] == "Размышления"
    assert ingested["author"] == "Марк Аврелий"
    assert ingested["language"] == "ru"
    assert ingested["profile"] == "meditations"
    assert ingested["chapter_count"] >= 12

    client = Client()
    start_resp = client.post("/book/razmyshleniya/start", follow=True)
    assert start_resp.status_code == 200
    html = start_resp.content.decode("utf-8")
    assert '<article class="chapter" lang="ru">' in html
    assert "Книга I · " in html
