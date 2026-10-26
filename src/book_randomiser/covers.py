"""Find a book's cover and blurb using Open Library (free, no key needed).

    find_book(title, author, isbn, isbn13) -> Found(cover_url, blurb), "" for either if none
    find_cover_url(title, author, isbn, isbn13) -> just the cover URL
    cancel_pending()                        -> the app is closing: give up on every lookup

Both lookups raise CoverLookupFailed on network trouble. Blurbs come back as
plain text, paragraphs separated by blank lines, with Open Library's markdown,
links and "Also contained in" lists taken out.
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
        doc = _search_doc(title, author)
        blurb = _blurb(doc["key"]) if doc.get("key") else ""
        return Found(cover_url=_isbn_cover(isbn, isbn13) or _cover_from(doc), blurb=blurb)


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
    return _cover_from(_search_doc(title, author))


def _search_doc(title: str, author: str) -> dict:
    """Open Library's best match for the book: {"key": "/works/…", "cover_i": …}, or {}."""
    params = {"title": title, "fields": "key,cover_i", "limit": "1"}
    if author:
        params["author"] = author
    docs = _get_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", [])
    return docs[0] if docs else {}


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
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)  # **bold**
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
