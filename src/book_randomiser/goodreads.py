"""Parse a Goodreads "Export Library" CSV into plain records.

Goodreads has no public API any more, but every account can export its
library from My Books -> Import and export -> Export Library. This module
knows the quirks of that file so the rest of the app never has to.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

TO_READ = "to-read"
READ = "read"
CURRENTLY_READING = "currently-reading"

# "The Hunger Games (The Hunger Games, #1)" -> title + series
_SERIES_RE = re.compile(r"^(?P<title>.*?)\s*\((?P<series>[^()]*#\s*[\d.\-–]+[^()]*)\)\s*$")
# "The Hunger Games, #1" / "Discworld #2.5" / "Dune #1-3" -> name + number
_NUMBER_RE = re.compile(r"^(?P<name>.*?)[\s,]*#\s*(?P<number>\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?)")


@dataclass(frozen=True)
class GoodreadsRecord:
    title: str
    author: str
    series: str
    isbn: str
    isbn13: str
    goodreads_id: str
    shelf: str  # the "Exclusive Shelf": to-read, read, currently-reading, or custom
    date_read: str  # ISO date, or "" if Goodreads doesn't know


class NotAGoodreadsExport(ValueError):
    pass


def parse(csv_text: str) -> list[GoodreadsRecord]:
    """Return every book in the export. Raises NotAGoodreadsExport for other files."""
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("﻿")))
    headers = {h.strip() for h in (reader.fieldnames or [])}
    if not {"Title", "Author", "Exclusive Shelf"} <= headers:
        raise NotAGoodreadsExport(
            "That file doesn't look like a Goodreads library export "
            "(expected Title, Author and Exclusive Shelf columns)."
        )

    records = []
    for row in reader:
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        raw_title = row.get("Title", "")
        if not raw_title:
            continue
        title, series = split_series(raw_title)
        records.append(
            GoodreadsRecord(
                title=title,
                author=" ".join(row.get("Author", "").split()),
                series=series,
                isbn=_clean_isbn(row.get("ISBN", "")),
                isbn13=_clean_isbn(row.get("ISBN13", "")),
                goodreads_id=row.get("Book Id", ""),
                shelf=row.get("Exclusive Shelf", "").lower(),
                date_read=_clean_date(row.get("Date Read", "")),
            )
        )
    return records


def split_series(raw_title: str) -> tuple[str, str]:
    match = _SERIES_RE.match(raw_title.strip())
    if not match or not match.group("title"):
        return raw_title.strip(), ""
    return match.group("title").strip(), match.group("series").strip()


def series_position(series: str) -> tuple[str, str, float | None]:
    """Split a series into (name, number, order): "The Hunger Games, #1" -> ("The Hunger Games", "1", 1.0).

    A book in several series ("Discworld, #1; Rincewind #1") counts as part of
    the first. Novellas sort between books ("#2.5"), omnibuses by their first
    book ("#1-3"). order is None if there's no number to go by.
    """
    first = series.split(";")[0].strip()
    match = _NUMBER_RE.match(first)
    if not match:
        return first, "", None
    number = match.group("number")
    return match.group("name").strip(), number, float(re.match(r"\d+(?:\.\d+)?", number).group())


def _clean_date(value: str) -> str:
    # Goodreads writes dates as 2020/01/02.
    match = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", value)
    return "-".join(f"{int(p):02d}" for p in match.groups()) if match else ""


def _clean_isbn(value: str) -> str:
    # Goodreads writes ISBNs as ="0439023483" so spreadsheets keep leading zeros.
    return re.sub(r"[^0-9Xx]", "", value).upper()
