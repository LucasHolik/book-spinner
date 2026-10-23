"""The book library: everything the app knows and does, behind a small interface.

    lib = Library(path)
    lib.snapshot()              -> {"spinner": [...], "history": [...]}
    lib.add(title, author)      -> book dict (raises DuplicateBook)
    lib.import_goodreads(text)  -> ImportSummary
    lib.pick(exclude_id)        -> a random book from the spinner (changes nothing)
    lib.keep(book_id)           -> she's reading it: moves it to history
    lib.put_back(book_id)       -> moves a book from history back onto the spinner
    lib.remove(book_id)         -> deletes a book from either list
    lib.cover(book_id)          -> cover image URL ("" if none), cached
    lib.close()                 -> the app is quitting: abandon pending cover lookups

Callers never deal with storage, duplicate detection, Goodreads quirks or
cover lookups — those all live in here. Every method is thread-safe and
every change is saved to disk immediately.
"""

from __future__ import annotations

import json
import os
import random
import re
import tempfile
import threading
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Callable

from . import covers, goodreads

PICKED = "picked"
READ_ON_GOODREADS = "read-on-goodreads"


class LibraryError(Exception):
    """A problem worth showing to the user as-is."""


class DuplicateBook(LibraryError):
    pass


@dataclass
class Book:
    title: str
    author: str = ""
    series: str = ""
    isbn: str = ""
    isbn13: str = ""
    goodreads_id: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    added_on: str = field(default_factory=lambda: date.today().isoformat())
    cover_url: str | None = None  # None = not looked up yet, "" = no cover exists
    picked_on: str = ""  # while in history: date picked / read ("" if unknown)
    reason: str = ""  # PICKED or READ_ON_GOODREADS while in history

    @classmethod
    def from_dict(cls, data: dict) -> Book:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(frozen=True)
class ImportSummary:
    added: int = 0  # new books put on the spinner
    marked_read: int = 0  # read on Goodreads, saved to history so they never come up
    already_known: int = 0  # to-read books already on the spinner or picked before
    other_shelves: int = 0  # currently-reading or custom shelves, left alone


class Library:
    def __init__(
        self,
        path: Path,
        rng: random.Random | None = None,
        cover_finder: Callable[..., str] = covers.find_cover_url,
    ):
        self._path = Path(path)
        self._rng = rng or random.SystemRandom()
        self._find_cover = cover_finder
        self._lock = threading.RLock()
        self._spinner: list[Book] = []
        self._history: list[Book] = []  # most recent first
        self._load()

    # ----- reading -----------------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "spinner": [asdict(b) for b in self._spinner],
                "history": [asdict(b) for b in self._history],
            }

    # ----- changing ----------------------------------------------------------

    def add(self, title: str, author: str = "") -> dict:
        title, series = goodreads.split_series(title)
        author = " ".join(author.split())
        if not title:
            raise LibraryError("Please type a book title.")
        candidate = Book(title=title, author=author, series=series)
        with self._lock:
            if existing := self._find(candidate, self._spinner):
                raise DuplicateBook(f"“{existing.title}” is already on the wheel.")
            if existing := self._find(candidate, self._history):
                verb = "picked" if existing.reason == PICKED else "marked as read on Goodreads"
                when = f" on {_friendly_date(existing.picked_on)}" if existing.picked_on else ""
                raise DuplicateBook(f"“{existing.title}” was already {verb}{when}.")
            self._spinner.append(candidate)
            self._save()
            return asdict(candidate)

    def import_goodreads(self, csv_text: str) -> ImportSummary:
        try:
            records = goodreads.parse(csv_text)
        except goodreads.NotAGoodreadsExport as exc:
            raise LibraryError(str(exc)) from exc
        if not records:
            raise LibraryError("That Goodreads export doesn't contain any books.")

        counts = dict(added=0, marked_read=0, already_known=0, other_shelves=0)
        with self._lock:
            for rec in records:
                book = Book(
                    title=rec.title,
                    author=rec.author,
                    series=rec.series,
                    isbn=rec.isbn,
                    isbn13=rec.isbn13,
                    goodreads_id=rec.goodreads_id,
                )
                on_spinner = self._find(book, self._spinner)
                in_history = self._find(book, self._history)
                if rec.shelf == goodreads.TO_READ:
                    if on_spinner or in_history:
                        _fill_gaps(on_spinner or in_history, book)
                        counts["already_known"] += 1
                    else:
                        self._spinner.append(book)
                        counts["added"] += 1
                elif rec.shelf == goodreads.READ:
                    if in_history:
                        _fill_gaps(in_history, book)
                        continue
                    if on_spinner:
                        self._spinner.remove(on_spinner)
                        _fill_gaps(on_spinner, book)
                        book = on_spinner
                    self._to_history(book, READ_ON_GOODREADS, on=rec.date_read)
                    counts["marked_read"] += 1
                else:
                    counts["other_shelves"] += 1
            self._save()
        return ImportSummary(**counts)

    def pick(self, exclude_id: str | None = None) -> dict:
        """Choose a book at random. Nothing moves until keep() is called."""
        with self._lock:
            if not self._spinner:
                raise LibraryError("There are no books on the wheel yet.")
            choices = [b for b in self._spinner if b.id != exclude_id]
            if not choices:
                raise LibraryError("That’s the only book on the wheel!")
            return asdict(self._rng.choice(choices))

    def keep(self, book_id: str) -> dict:
        """She's chosen to read this one: move it off the wheel into history."""
        with self._lock:
            book = _by_id(self._spinner, book_id)
            if book is None:
                raise LibraryError("That book isn't on the wheel any more.")
            self._spinner.remove(book)
            self._to_history(book, PICKED)
            self._save()
            return asdict(book)

    def put_back(self, book_id: str) -> dict:
        with self._lock:
            book = _by_id(self._history, book_id)
            if book is None:
                raise LibraryError("That book isn't in the already-picked list.")
            self._history.remove(book)
            book.picked_on = book.reason = ""
            self._spinner.append(book)
            self._save()
            return asdict(book)

    def remove(self, book_id: str) -> None:
        with self._lock:
            for shelf in (self._spinner, self._history):
                if book := _by_id(shelf, book_id):
                    shelf.remove(book)
                    self._save()
                    return
            raise LibraryError("That book isn't in the library any more.")

    def cover(self, book_id: str) -> str:
        with self._lock:
            book = _by_id(self._spinner, book_id) or _by_id(self._history, book_id)
            if book is None:
                return ""
            if book.cover_url is not None:
                return book.cover_url
            query = dict(title=book.title, author=book.author, isbn=book.isbn, isbn13=book.isbn13)
        # Network lookup happens outside the lock so the UI stays responsive.
        try:
            url = self._find_cover(**query)
        except covers.CoverLookupFailed:
            return ""  # offline or flaky: don't cache, try again next time
        with self._lock:
            book.cover_url = url
            self._save()
        return url

    def close(self) -> None:
        # Everything is already saved; only cover lookups can still be running.
        covers.cancel_pending()

    # ----- internals ---------------------------------------------------------

    def _to_history(self, book: Book, reason: str, on: str | None = None) -> None:
        book.picked_on = date.today().isoformat() if on is None else on
        book.reason = reason
        self._history.insert(0, book)

    def _find(self, book: Book, shelf: list[Book]) -> Book | None:
        return next((b for b in shelf if _same_book(b, book)), None)

    def _load(self) -> None:
        # A save cut short (by a force quit, say) leaves its temp file behind.
        for stray in self._path.parent.glob(f".{self._path.name}.*.tmp"):
            stray.unlink(missing_ok=True)
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Never overwrite her list: keep the damaged file aside and start fresh.
            self._path.replace(self._path.with_suffix(".damaged.json"))
            return
        self._spinner = [Book.from_dict(b) for b in data.get("spinner", [])]
        self._history = [Book.from_dict(b) for b in data.get("history", [])]

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, **self.snapshot()}
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self._path)


# ----- matching ------------------------------------------------------------------


def _same_book(a: Book, b: Book) -> bool:
    for attr in ("goodreads_id", "isbn13", "isbn"):
        if getattr(a, attr) and getattr(a, attr) == getattr(b, attr):
            return True
    return _same_title(a.title, b.title) and _same_author(a.author, b.author)


def _same_title(a: str, b: str) -> bool:
    if _norm(a) == _norm(b):
        return True
    # "Circe" typed by hand vs "Circe: A Novel" from Goodreads.
    main_a, has_sub_a = _main_title(a)
    main_b, has_sub_b = _main_title(b)
    return (has_sub_a != has_sub_b) and main_a == main_b


def _main_title(title: str) -> tuple[str, bool]:
    main, sep, _ = title.partition(":")
    return _norm(main), bool(sep)


def _same_author(a: str, b: str) -> bool:
    # A missing author never blocks a match, and "Tolkien" matches "J.R.R. Tolkien".
    words_a, words_b = set(_norm(a).split()), set(_norm(b).split())
    if not words_a or not words_b:
        return True
    return words_a <= words_b or words_b <= words_a


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold().replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = re.sub(r"[\W_]+", " ", text).split()
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def _fill_gaps(target: Book, source: Book) -> None:
    for attr in ("author", "series", "isbn", "isbn13", "goodreads_id"):
        if not getattr(target, attr) and getattr(source, attr):
            setattr(target, attr, getattr(source, attr))


def _by_id(shelf: list[Book], book_id: str) -> Book | None:
    return next((b for b in shelf if b.id == book_id), None)


def _friendly_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}"
