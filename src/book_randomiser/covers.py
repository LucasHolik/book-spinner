"""Find a cover image URL for a book using Open Library (free, no key needed)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

_USER_AGENT = "BookRandomiser/1.0 (personal desktop app)"
_TIMEOUT = 6
# Be polite to Open Library: the UI may ask for dozens of covers at once.
_slots = threading.BoundedSemaphore(4)
_closing = threading.Event()


class CoverLookupFailed(Exception):
    """Network trouble — worth retrying later (unlike 'no cover exists')."""


def find_cover_url(title: str, author: str = "", isbn: str = "", isbn13: str = "") -> str:
    """Return a cover URL, or "" if Open Library has no cover for this book.

    Raises CoverLookupFailed on network trouble, or straight away once
    cancel_pending() has been called.
    """
    if _closing.is_set():
        raise CoverLookupFailed("the app is closing")
    outcome: dict = {}
    done = threading.Event()

    def lookup():
        try:
            outcome["url"] = _lookup(title, author, isbn, isbn13)
        except Exception as exc:  # handed back to the caller below
            outcome["error"] = exc
        finally:
            done.set()

    # The request runs on a daemon thread, which Python can abandon mid-request,
    # so a slow server never keeps the app from quitting.
    threading.Thread(target=lookup, daemon=True).start()
    while not done.wait(0.1):
        if _closing.is_set():
            raise CoverLookupFailed("the app is closing")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["url"]


def cancel_pending() -> None:
    """The app is closing: make every waiting and future lookup give up now."""
    _closing.set()


def _lookup(title: str, author: str, isbn: str, isbn13: str) -> str:
    with _slots:
        if _closing.is_set():
            raise CoverLookupFailed("the app is closing")
        for code in (isbn13, isbn):
            if code:
                url = f"https://covers.openlibrary.org/b/isbn/{code}-M.jpg"
                if _exists(url + "?default=false"):
                    return url
        return _search(title, author)


def _search(title: str, author: str) -> str:
    params = {"title": title, "fields": "cover_i", "limit": "1"}
    if author:
        params["author"] = author
    url = "https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(_request(url), timeout=_TIMEOUT) as resp:
            docs = json.load(resp).get("docs", [])
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise CoverLookupFailed(str(exc)) from exc
    cover_id = docs[0].get("cover_i") if docs else None
    return f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg" if cover_id else ""


def _exists(url: str) -> bool:
    try:
        with urllib.request.urlopen(_request(url, method="HEAD"), timeout=_TIMEOUT) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise CoverLookupFailed(str(exc)) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise CoverLookupFailed(str(exc)) from exc


def _request(url: str, method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": _USER_AGENT})
