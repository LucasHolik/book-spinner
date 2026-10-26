"""Find a book's cover and blurb using Open Library (free, no key needed).

    find_book(title, author, isbn, isbn13) -> Found(cover_url, blurb), "" for either if none
    find_cover_url(title, author, isbn, isbn13) -> just the cover URL
    cancel_pending()                        -> the app is closing: give up on every lookup

Both lookups raise CoverLookupFailed on network trouble. The cover and the
blurb are found separately: Open Library often has one for a book but not the
other, or keeps them on different records of the same book, so each comes from
the best match that has one. Blurbs come back as plain text, paragraphs
separated by blank lines, with Open Library's markdown, links and "Also
contained in" lists taken out.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, TypeVar

T = TypeVar("T")
_USER_AGENT = "BookRandomiser/1.0 (personal desktop app)"
_TIMEOUT = 6
_BLURB_TRIES = 3  # works asked for a description before giving up
# Be polite to Open Library: the UI may ask for dozens of covers at once.
_slots = threading.BoundedSemaphore(4)
_closing = threading.Event()
# URLError and TimeoutError are OSErrors; a dropped connection can also surface
# as a bare ConnectionResetError or an http.client error.
_NETWORK_ERRORS = (OSError, http.client.HTTPException)


class CoverLookupFailed(Exception):
    """Network trouble — worth retrying later (unlike 'no cover exists')."""


@dataclass(frozen=True)
class Found:
    cover_url: str = ""  # "" = Open Library has no cover
    blurb: str = ""  # "" = Open Library has no description


def find_book(title: str, author: str = "", isbn: str = "", isbn13: str = "") -> Found:
    """Return the book's cover URL and blurb ("" for whichever Open Library lacks).

    Raises CoverLookupFailed on network trouble, or straight away once
    cancel_pending() has been called.
    """
    return _in_background(lambda: _lookup_book(title, author, isbn, isbn13))


def find_cover_url(title: str, author: str = "", isbn: str = "", isbn13: str = "") -> str:
    """Return a cover URL, or "" if Open Library has no cover for this book.

    Raises CoverLookupFailed on network trouble, or straight away once
    cancel_pending() has been called.
    """
    return _in_background(lambda: _lookup(title, author, isbn, isbn13))


def _in_background(lookup: Callable[[], T]) -> T:
    if _closing.is_set():
        raise CoverLookupFailed("the app is closing")
    outcome: dict = {}
    done = threading.Event()

    def run():
        try:
            outcome["result"] = lookup()
        except Exception as exc:  # handed back to the caller below
            outcome["error"] = exc
        finally:
            done.set()

    # The request runs on a daemon thread, which Python can abandon mid-request,
    # so a slow server never keeps the app from quitting.
    threading.Thread(target=run, daemon=True).start()
    while not done.wait(0.1):
        if _closing.is_set():
            raise CoverLookupFailed("the app is closing")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def cancel_pending() -> None:
    """The app is closing: make every waiting and future lookup give up now."""
    _closing.set()


def _lookup(title: str, author: str, isbn: str, isbn13: str) -> str:
    with _slots:
        if _closing.is_set():
            raise CoverLookupFailed("the app is closing")
        return _isbn_cover(isbn, isbn13) or _search(title, author)


def _lookup_book(title: str, author: str, isbn: str, isbn13: str) -> Found:
    with _slots:
        if _closing.is_set():
            raise CoverLookupFailed("the app is closing")
        works = _candidates(title, author, isbn13 or isbn)
        # Each stops at the first match that has one, so a missing cover never costs the blurb.
        blurb = next(filter(None, (_blurb(w["key"]) for w in works[:_BLURB_TRIES])), "")
        cover = _isbn_cover(isbn, isbn13) or next(filter(None, map(_cover_from, works)), "")
        return Found(cover_url=cover, blurb=blurb)


def _candidates(title: str, author: str, isbn: str) -> list[dict]:
    """Open Library works that are probably this book, best first.

    The title search's top match comes first, then the
    work this ISBN belongs to (the title search sometimes misses it, or finds
    an empty duplicate), then other search results with the same title.
    """
    found = _search_docs({"title": title, **({"author": author} if author else {})}, limit=5)
    by_isbn = _search_docs({"isbn": isbn}, limit=1) if isbn else []
    same_title = [d for d in found[1:] if _main_title(d.get("title", "")) == _main_title(title)]
    works: dict[str, dict] = {}
    for doc in found[:1] + by_isbn + same_title:
        if doc.get("key"):
            works.setdefault(doc["key"], doc)
    return list(works.values())


def _main_title(title: str) -> str:
    """The part of a title before any subtitle, folded for comparing: "The Hobbit: …" -> "the hobbit"."""
    return " ".join(re.sub(r"[\W_]+", " ", title.partition(":")[0].casefold()).split())


def _isbn_cover(isbn: str, isbn13: str) -> str:
    """The cover for this exact edition, or "" if there isn't one (or Open Library is busy)."""
    for code in (isbn13, isbn):
        if code:
            url = f"https://covers.openlibrary.org/b/isbn/{code}-M.jpg"
            try:
                if _exists(url + "?default=false"):
                    return url
            except CoverLookupFailed:
                # By-ISBN covers are rate-limited and answer 503/403 when busy;
                # the title search isn't, so let it have a go.
                break
    return ""


def _search(title: str, author: str) -> str:
    docs = _search_docs({"title": title, **({"author": author} if author else {})}, limit=1)
    return _cover_from(docs[0]) if docs else ""


def _search_docs(query: dict, limit: int) -> list[dict]:
    """Open Library's best matches: [{"key": "/works/…", "title": …, "cover_i": …}, …]."""
    params = {**query, "fields": "key,title,cover_i", "limit": str(limit)}
    docs = _get_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", [])
    return [d for d in docs if isinstance(d, dict)]


def _cover_from(doc: dict) -> str:
    cover_id = doc.get("cover_i")
    return f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg" if cover_id else ""


def _blurb(work_key: str) -> str:
    description = _get_json(f"https://openlibrary.org{work_key}.json").get("description", "")
    if isinstance(description, dict):  # sometimes {"type": "/type/text", "value": "…"}
        description = description.get("value", "")
    return _clean_blurb(description) if isinstance(description, str) else ""


def _clean_blurb(text: str) -> str:
    """Open Library's description as plain text: no markdown, links or "Also contained in"."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # A line of dashes starts Open Library's "Also contained in:" / "See also" lists.
    text = re.split(r"^\s*-{3,}\s*$", text, maxsplit=1, flags=re.M)[0]
    text = re.sub(r"\(\s*\[source\]\[\d+\]\s*\)", "", text, flags=re.I)  # ([source][1])
    text = re.sub(r"^\s*\[\d+\]:.*$", "", text, flags=re.M)  # [1]: https://…
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [text](url)
    text = re.sub(r"\[([^\]]*)\]\[\d*\]", r"\1", text)  # [text][1]
    text = re.sub(r"(\*\*|__)(?=\S)((?:(?!\n\s*\n).)+?)(?<=\S)\1", r"\2", text, flags=re.S)  # **bold**, even over lines
    text = re.sub(r"\*(?=\S)(.+?)(?<=\S)\*", r"\1", text)  # *italic*
    text = re.sub(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)", r"\1", text)  # _italic_
    text = re.sub(r"^\s*#+\s*", "", text, flags=re.M)  # headings
    paragraphs = re.split(r"\n\s*\n", text)
    lines = ("\n".join(" ".join(line.split()) for line in p.split("\n") if line.strip()) for p in paragraphs)
    return "\n\n".join(p for p in lines if p)


def _get_json(url: str) -> dict:
    try:
        with urllib.request.urlopen(_request(url), timeout=_TIMEOUT) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise CoverLookupFailed(str(exc)) from exc
    except (*_NETWORK_ERRORS, ValueError) as exc:
        raise CoverLookupFailed(str(exc)) from exc
    return data if isinstance(data, dict) else {}


def _exists(url: str) -> bool:
    try:
        with urllib.request.urlopen(_request(url, method="HEAD"), timeout=_TIMEOUT) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise CoverLookupFailed(str(exc)) from exc
    except _NETWORK_ERRORS as exc:
        raise CoverLookupFailed(str(exc)) from exc


def _request(url: str, method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": _USER_AGENT})
