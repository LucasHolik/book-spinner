"""The book library: everything the app knows and does, behind a small interface.

    lib = Library(path)
    lib.snapshot()              -> {"spinner": [...], "history": [...]}, each book a dict
                                   with UI keys added; each series gathered in order
    lib.add(title, author)      -> book dict (raises DuplicateBook)
    lib.import_goodreads(text)  -> ImportSummary
    lib.pick(exclude_id)        -> a random book from the wheel (changes nothing)
    lib.keep(book_id)           -> she's reading it: moves it to history
    lib.put_back(book_id)       -> moves a book from history back onto the spinner
    lib.remove(book_id)         -> deletes a book from either list
    lib.cover(book_id)          -> cover image URL ("" if none), cached
    lib.fetch_covers()          -> starts finding covers and blurbs for every book not yet looked up
    lib.fetch_covers(book_id)   -> looks that one book up again (e.g. a removed cover)
    lib.fetch_covers(recheck_missing=True) -> also asks again about books with no cover
    lib.fetch_covers(recheck_blurbs=True)  -> also asks again about books with no blurb
    lib.stop_fetching_covers()  -> drops the rest of the queue (lookups under way finish)
    lib.cover_progress()        -> {"running", "stopping", "queued", "working", "finished",
                                    "removed", "not_looked_up", "no_cover"}
    lib.remove_cover(book_id)   -> takes a cover off; only fetch_covers(book_id) brings it back
    lib.close()                 -> the app is quitting: abandon pending cover lookups

Only the next book of each series is on the wheel: the lowest-numbered one
on the spinner. The rest wait their turn on the spinner list.

Each book's blurb ("" if none, None until looked up) is found by the same lookup
as its cover and comes with it in every book dict. The two are independent: a
lookup keeps whichever it finds, and every book dict says how each stands
("cover_status", "blurb_status").

Callers never deal with storage, duplicate detection, Goodreads quirks, series
order or cover lookups — those all live in here. Every method is thread-safe and
every change is saved to disk immediately. Cover fetching runs on background
threads; poll cover_progress() to watch it.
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
from collections import deque
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Callable

from . import covers, goodreads

PICKED = "picked"
READ_ON_GOODREADS = "read-on-goodreads"
READING_ON_GOODREADS = "reading-on-goodreads"

# Goodreads shelves whose books go straight to history, and why.
_HISTORY_SHELVES = {
    goodreads.READ: READ_ON_GOODREADS,
    goodreads.CURRENTLY_READING: READING_ON_GOODREADS,
}
_HISTORY_VERBS = {
    PICKED: "picked",
    READ_ON_GOODREADS: "marked as read on Goodreads",
    READING_ON_GOODREADS: "marked as currently reading on Goodreads",
}

# How a cover lookup ended, as reported by cover_progress().
COVER_FOUND = "found"
COVER_NONE = "none"  # Open Library has no cover for it
COVER_FAILED = "failed"  # network trouble: it stays un-looked-up so the next fetch retries
# How a book's cover and blurb stand, as "cover_status" and "blurb_status" in its dicts.
FOUND = "found"
NONE_FOUND = "none"  # looked up, Open Library has none
NOT_LOOKED_UP = "not_looked_up"
REMOVED = "removed"  # covers only: she took it off
COVER_WORKERS = 3  # matches covers.py's own limit on concurrent requests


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
    reason: str = ""  # PICKED, READ_ON_GOODREADS or READING_ON_GOODREADS while in history
    cover_removed: bool = False  # she took the cover off; cover_url is "" until re-fetched
    blurb: str | None = None  # None = not looked up yet, "" = Open Library has none

    @classmethod
    def from_dict(cls, data: dict) -> Book:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class _CoverJob:
    queue: deque = field(default_factory=deque)  # book ids waiting their turn
    working: dict = field(default_factory=dict)  # book id -> Book being looked up
    finished: list = field(default_factory=list)  # (Book, outcome), most recent first
    workers: int = 0  # threads still running; the job is running while > 0
    stopping: bool = False


@dataclass(frozen=True)
class ImportSummary:
    added: int = 0  # new books put on the spinner
    marked_read: int = 0  # read on Goodreads, saved to history so they never come up
    marked_reading: int = 0  # currently reading on Goodreads, saved to history too
    already_known: int = 0  # to-read books already on the spinner or picked before
    other_shelves: int = 0  # custom shelves (e.g. a DNF shelf), left alone


class Library:
    def __init__(
        self,
        path: Path,
        rng: random.Random | None = None,
        cover_finder: Callable[..., covers.Found | str] = covers.find_book,
    ):
        """cover_finder(title=, author=, isbn=, isbn13=) returns a covers.Found, or
        just a cover URL if it has no blurbs; it raises covers.CoverLookupFailed
        on network trouble."""
        self._path = Path(path)
        self._rng = rng or random.SystemRandom()
        self._find_cover = cover_finder
        self._lock = threading.RLock()
        self._spinner: list[Book] = []
        self._history: list[Book] = []  # most recent first
        self._covers = _CoverJob()
        self._load()

    # ----- reading -----------------------------------------------------------

    def snapshot(self) -> dict:
        """Both shelves as plain dicts, in stored order (history most recent first),
        except that each series' books sit together, in series order, where
        the first of them is.

        Each book also carries keys for the UI, so it never has to know the
        matching or series rules:
        - "sort_title": compare these to sort A–Z, ignoring case, accents,
          punctuation and a leading "The"/"A"/"An".
        - "search_text": title, author and series folded the same way, articles kept.
        - "series_name", "series_number": "" if not in a series. The name is
          the same for every book in a series.
        - "series_sort": the series name folded like sort_title ("" if none).
        - "on_wheel": False for spinner books waiting for an earlier book in
          their series, and for every history book.
        - "cover_status": FOUND, NONE_FOUND, NOT_LOOKED_UP or REMOVED.
        - "blurb_status": FOUND, NONE_FOUND or NOT_LOOKED_UP.
        """
        with self._lock:
            on_wheel = {b.id for b in self._wheel()}
            names = _series_names(self._spinner + self._history)
            return {
                shelf: [_for_ui(b, b.id in on_wheel, names) for b in _in_series_order(books)]
                for shelf, books in self._shelves().items()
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
                verb = _HISTORY_VERBS.get(existing.reason, "picked")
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

        counts = dict(added=0, marked_read=0, marked_reading=0, already_known=0, other_shelves=0)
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
                elif reason := _HISTORY_SHELVES.get(rec.shelf):
                    count = "marked_read" if reason == READ_ON_GOODREADS else "marked_reading"
                    if in_history:
                        _fill_gaps(in_history, book)
                        if in_history.reason == READING_ON_GOODREADS and reason == READ_ON_GOODREADS:
                            # She's finished it since the last import.
                            in_history.reason, in_history.picked_on = reason, rec.date_read
                            counts[count] += 1
                        continue
                    if on_spinner:
                        self._spinner.remove(on_spinner)
                        _fill_gaps(on_spinner, book)
                        book = on_spinner
                    self._to_history(book, reason, on=rec.date_read)
                    counts[count] += 1
                else:
                    counts["other_shelves"] += 1
            self._save()
        return ImportSummary(**counts)

    def pick(self, exclude_id: str | None = None) -> dict:
        """Choose a book at random from the wheel. Nothing moves until keep() is called."""
        with self._lock:
            if not self._spinner:
                raise LibraryError("There are no books on the wheel yet.")
            choices = [b for b in self._wheel() if b.id != exclude_id]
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

    # ----- covers ------------------------------------------------------------

    def cover(self, book_id: str) -> str:
        """Look up one book's cover now (if not already known) and return its URL."""
        with self._lock:
            book = self._book(book_id)
            if book is None:
                return ""
            if book.cover_url is not None:
                return book.cover_url
        self._look_up_cover(book)
        return book.cover_url or ""

    def fetch_covers(
        self, book_id: str | None = None, recheck_missing: bool = False, recheck_blurbs: bool = False
    ) -> dict:
        """Start fetching covers in the background and return the progress.

        With no book_id: queue every book whose cover or blurb hasn't been
        looked up, wheel books first. Calling it while a fetch is running just adds any
        books that have turned up since. Books with a removed cover are left alone.
        recheck_missing also queues books Open Library had no cover for last
        time, in case one has been added since; recheck_blurbs does the same
        for books it had no blurb for. Whatever a book already has is kept.

        With a book_id: look that book's cover and blurb up again, even if
        they were found, or the cover removed, before. It jumps to the front of the queue.
        """
        with self._lock:
            job = self._covers
            job.stopping = False
            if book_id is None:
                if not job.workers:
                    job.finished.clear()
                waiting = set(job.queue) | set(job.working)
                for book in self._spinner + self._history:
                    if book.id in waiting:
                        continue
                    if recheck_missing and book.cover_url == "" and not book.cover_removed:
                        book.cover_url = None  # back to "not looked up" until it's asked again
                    if recheck_blurbs and book.blurb == "" and not book.cover_removed:
                        book.blurb = None
                    if _needs_lookup(book):
                        job.queue.append(book.id)
                if recheck_missing or recheck_blurbs:
                    self._save()
            else:
                book = self._book(book_id)
                if book is None:
                    raise LibraryError("That book isn't in the library any more.")
                if book.id not in job.working:
                    book.cover_url, book.cover_removed, book.blurb = None, False, None
                    self._save()
                    if book.id in job.queue:
                        job.queue.remove(book.id)
                    job.queue.appendleft(book.id)
                    job.finished = [(b, outcome) for b, outcome in job.finished if b is not book]
            for _ in range(min(COVER_WORKERS - job.workers, len(job.queue))):
                job.workers += 1
                threading.Thread(target=self._cover_worker, daemon=True).start()
            return self.cover_progress()

    def stop_fetching_covers(self) -> dict:
        """Drop everything still queued. Lookups already under way finish by themselves."""
        with self._lock:
            job = self._covers
            job.queue.clear()
            job.stopping = bool(job.workers)
            return self.cover_progress()

    def cover_progress(self) -> dict:
        """What the cover fetch is doing: books queued, being looked up, and finished.

        Each book is {"id", "title", "author", "cover_url", "cover_removed",
        "cover_status", "blurb_status"} (statuses as in snapshot(), read live);
        finished ones also have "outcome" (COVER_FOUND, COVER_NONE or
        COVER_FAILED: whether a cover was found, or the lookup failed). The finished list is kept until the next full fetch
        starts. "removed" lists every book whose cover she took off.
        "not_looked_up" counts the books a new fetch would add: cover or blurb
        never looked up, failed, or stopped short. "no_cover" counts the books Open Library
        had no cover for (not removed ones), which recheck_missing would add.
        """
        with self._lock:
            job = self._covers
            queued = [b for b in map(self._book, job.queue) if b]
            busy = set(job.queue) | set(job.working)
            return {
                "running": job.workers > 0,
                "stopping": job.stopping,
                "queued": [_cover_info(b) for b in queued],
                "working": [_cover_info(b) for b in job.working.values()],
                "finished": [{**_cover_info(b), "outcome": outcome} for b, outcome in job.finished],
                "removed": [_cover_info(b) for b in self._spinner + self._history if b.cover_removed],
                "not_looked_up": sum(
                    _needs_lookup(b) and b.id not in busy for b in self._spinner + self._history
                ),
                "no_cover": sum(
                    b.cover_url == "" and not b.cover_removed for b in self._spinner + self._history
                ),
            }

    def remove_cover(self, book_id: str) -> dict:
        """Take a book's cover off. Fetching skips it until fetch_covers(book_id)."""
        with self._lock:
            book = self._book(book_id)
            if book is None:
                raise LibraryError("That book isn't in the library any more.")
            book.cover_url, book.cover_removed = "", True
            self._save()
            return asdict(book)

    def close(self) -> None:
        # Everything is already saved; only cover lookups can still be running.
        with self._lock:
            self._covers.queue.clear()
        covers.cancel_pending()

    # ----- internals ---------------------------------------------------------

    def _book(self, book_id: str) -> Book | None:
        return _by_id(self._spinner, book_id) or _by_id(self._history, book_id)

    def _look_up_cover(self, book: Book) -> str:
        """Ask the cover finder about one book, save what's still missing and say how it went."""
        with self._lock:
            query = dict(title=book.title, author=book.author, isbn=book.isbn, isbn13=book.isbn13)
        # Network lookup happens outside the lock so the UI stays responsive.
        try:
            found = self._find_cover(**query)
        except covers.CoverLookupFailed:
            return COVER_FAILED  # offline or flaky: don't cache, try again next time
        if isinstance(found, str):  # a finder with covers only
            found = covers.Found(cover_url=found)
        with self._lock:
            # Fill in a missing cover, unless she removed it while we were looking.
            if not book.cover_url and not book.cover_removed:
                book.cover_url = found.cover_url
            if book.blurb is None:
                book.blurb = found.blurb
            self._save()
            return COVER_FOUND if found.cover_url or book.cover_url else COVER_NONE

    def _cover_worker(self) -> None:
        job = self._covers
        while True:
            with self._lock:
                book = None
                while job.queue and book is None:
                    candidate = self._book(job.queue.popleft())
                    # Skip books removed, or looked up, since they were queued.
                    if candidate and _needs_lookup(candidate):
                        book = candidate
                if book is None:
                    job.workers -= 1
                    job.stopping = job.stopping and job.workers > 0
                    return
                job.working[book.id] = book
            try:
                outcome = self._look_up_cover(book)
            except Exception:  # a bug in a cover finder mustn't wedge the queue
                outcome = COVER_FAILED
            with self._lock:
                del job.working[book.id]
                job.finished.insert(0, (book, outcome))

    def _to_history(self, book: Book, reason: str, on: str | None = None) -> None:
        book.picked_on = date.today().isoformat() if on is None else on
        book.reason = reason
        self._history.insert(0, book)

    def _wheel(self) -> list[Book]:
        """Spinner books that can come up: all but those waiting for an earlier one in their series."""
        first: dict[str, Book] = {}
        for book in self._spinner:
            key, order = _series_key(book), _series_order(book)
            if key and order is not None and (key not in first or order < _series_order(first[key])):
                first[key] = book
        return [
            b
            for b in self._spinner
            if _series_order(b) is None or first.get(_series_key(b)) is b
        ]

    def _shelves(self) -> dict[str, list[Book]]:
        return {"spinner": self._spinner, "history": self._history}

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
        data = {"version": 1, **{shelf: [asdict(b) for b in books] for shelf, books in self._shelves().items()}}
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
    words = _fold(text).split()
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def _fold(text: str) -> str:
    """Lower case, no accents, "&" as "and", punctuation as single spaces."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def _for_ui(book: Book, on_wheel: bool, names: dict[str, str]) -> dict:
    name = names.get(_series_key(book), "")
    return {
        **asdict(book),
        "sort_title": _norm(book.title),
        "search_text": _fold(f"{book.title} {book.author} {book.series}"),
        "series_name": name,
        "series_number": goodreads.series_position(book.series)[1] if book.series else "",
        "series_sort": _norm(name),
        "on_wheel": on_wheel,
        **_statuses(book),
    }


def _fill_gaps(target: Book, source: Book) -> None:
    for attr in ("author", "series", "isbn", "isbn13", "goodreads_id"):
        if not getattr(target, attr) and getattr(source, attr):
            setattr(target, attr, getattr(source, attr))


# ----- series --------------------------------------------------------------------


def _series_key(book: Book) -> str:
    # "The Hunger Games" and "Hunger Games" are the same series.
    return _norm(goodreads.series_position(book.series)[0]) if book.series else ""


def _series_order(book: Book) -> float | None:
    return goodreads.series_position(book.series)[2] if book.series else None


def _in_series_order(shelf: list[Book]) -> list[Book]:
    """The shelf with each series gathered at its first book's place, in series order."""
    groups: dict[str, list[Book]] = {}
    runs: list[list[Book]] = []
    for book in shelf:
        key = _series_key(book)
        if not key:
            runs.append([book])
        elif key in groups:
            groups[key].append(book)
        else:
            groups[key] = [book]
            runs.append(groups[key])
    return [b for run in runs for b in sorted(run, key=_by_number)]


def _by_number(book: Book) -> tuple[bool, float]:
    # Unnumbered books go after the numbered ones; sorted() keeps ties in shelf order.
    order = _series_order(book)
    return order is None, order or 0.0


def _series_names(books: list[Book]) -> dict[str, str]:
    """Series key -> the name to show, so every book in a series shows the same one."""
    names: dict[str, str] = {}
    for book in books:
        if key := _series_key(book):
            names.setdefault(key, goodreads.series_position(book.series)[0])
    return names


def _needs_lookup(book: Book) -> bool:
    # A removed cover means she thought it was the wrong book, so its blurb waits too.
    return book.cover_url is None or (book.blurb is None and not book.cover_removed)


def _cover_info(book: Book) -> dict:
    return {
        "id": book.id,
        "title": book.title,
        "author": book.author,
        "cover_url": book.cover_url or "",
        "cover_removed": book.cover_removed,
        **_statuses(book),
    }


def _statuses(book: Book) -> dict:
    if book.cover_removed:
        cover = REMOVED
    elif book.cover_url is None:
        cover = NOT_LOOKED_UP
    else:
        cover = FOUND if book.cover_url else NONE_FOUND
    blurb = NOT_LOOKED_UP if book.blurb is None else FOUND if book.blurb else NONE_FOUND
    return {"cover_status": cover, "blurb_status": blurb}


def _by_id(shelf: list[Book], book_id: str) -> Book | None:
    return next((b for b in shelf if b.id == book_id), None)


def _friendly_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}"
