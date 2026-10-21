"""The bridge the web UI calls as `window.pywebview.api.<method>()`.

Deliberately thin: each method forwards to the Library and replies with
{"ok": True, "state": <snapshot>, ...} or {"ok": False, "error": "<message>"},
so the UI only ever has one response shape to handle.
"""

from __future__ import annotations

import functools
from dataclasses import asdict
from pathlib import Path

import webview

from .library import Library, LibraryError


def _reply(method):
    @functools.wraps(method)
    def wrapper(self, *args):
        try:
            extra = method(self, *args) or {}
        except LibraryError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "state": self._lib.snapshot(), **extra}

    return wrapper


class Api:
    def __init__(self, library: Library):
        self._lib = library
        self._window: webview.Window | None = None

    def attach(self, window: webview.Window) -> None:
        self._window = window

    @_reply
    def state(self):
        pass

    @_reply
    def add(self, title, author=""):
        return {"book": self._lib.add(title, author)}

    @_reply
    def choose_goodreads_file(self):
        paths = self._window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Goodreads export (*.csv)", "All files (*.*)")
        )
        if not paths:
            return {"cancelled": True}
        try:
            text = Path(paths[0]).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise LibraryError(f"Couldn't read that file: {exc}") from exc
        return {"summary": asdict(self._lib.import_goodreads(text))}

    @_reply
    def import_goodreads_text(self, csv_text):
        return {"summary": asdict(self._lib.import_goodreads(csv_text))}

    @_reply
    def pick(self, exclude_id=None):
        return {"book": self._lib.pick(exclude_id)}

    @_reply
    def keep(self, book_id):
        return {"book": self._lib.keep(book_id)}

    @_reply
    def put_back(self, book_id):
        return {"book": self._lib.put_back(book_id)}

    @_reply
    def remove(self, book_id):
        self._lib.remove(book_id)

    def cover(self, book_id):
        # Called once per visible book; returns just the URL to keep it cheap.
        return self._lib.cover(book_id)
