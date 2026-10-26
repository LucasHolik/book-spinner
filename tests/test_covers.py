import http.client
import io
import json
import threading
import time
import urllib.error

import pytest

from book_randomiser import covers


@pytest.fixture(autouse=True)
def app_open():
    covers._closing.clear()
    yield
    covers._closing.clear()


def test_lookup_result_is_passed_back(monkeypatch):
    monkeypatch.setattr(covers, "_search", lambda title, author: f"https://example.test/{title}.jpg")
    assert covers.find_cover_url("Circe") == "https://example.test/Circe.jpg"


def test_network_errors_are_passed_back(monkeypatch):
    def offline(title, author):
        raise covers.CoverLookupFailed("no network")

    monkeypatch.setattr(covers, "_search", offline)
    with pytest.raises(covers.CoverLookupFailed, match="no network"):
        covers.find_cover_url("Circe")


def test_cancel_stops_lookups_stuck_on_a_slow_server(monkeypatch):
    server_reply = threading.Event()  # never set: the server never answers
    monkeypatch.setattr(covers, "_search", lambda title, author: server_reply.wait(30) and "")
    outcomes = []

    def lookup():
        try:
            covers.find_cover_url("Circe")
        except covers.CoverLookupFailed as exc:
            outcomes.append(str(exc))

    waiting = [threading.Thread(target=lookup) for _ in range(6)]  # more than the 4 slots
    for t in waiting:
        t.start()
    time.sleep(0.2)
    started = time.monotonic()
    covers.cancel_pending()
    for t in waiting:
        t.join(timeout=2)
    assert time.monotonic() - started < 1
    assert outcomes == ["the app is closing"] * 6
    server_reply.set()  # let the abandoned request threads finish


def test_no_new_lookups_after_cancel(monkeypatch):
    calls = []
    monkeypatch.setattr(covers, "_lookup", lambda *args: calls.append(args) or "")
    covers.cancel_pending()
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_cover_url("Circe")
    assert calls == []


@pytest.mark.parametrize(
    "error",
    [ConnectionResetError("reset by peer"), http.client.RemoteDisconnected("closed"), http.client.IncompleteRead(b"")],
)
def test_dropped_connections_count_as_network_trouble(monkeypatch, error):
    def urlopen(*args, **kwargs):
        raise error

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_cover_url("Circe", isbn13="9780316556347")
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_cover_url("Circe")


def test_isbn_check_trouble_falls_back_to_title_search(monkeypatch):
    # Open Library rate-limits its by-ISBN covers, answering 503 or 403 when busy.
    def isbn_busy(url):
        raise covers.CoverLookupFailed("HTTP Error 503: Service Unavailable")

    monkeypatch.setattr(covers, "_exists", isbn_busy)
    monkeypatch.setattr(covers, "_search", lambda title, author: "https://example.test/found.jpg")
    assert covers.find_cover_url("You Are Here", isbn13="9780063394056") == "https://example.test/found.jpg"


def test_lookup_fails_when_isbn_check_and_search_both_fail(monkeypatch):
    def trouble(*args):
        raise covers.CoverLookupFailed("no network")

    monkeypatch.setattr(covers, "_exists", trouble)
    monkeypatch.setattr(covers, "_search", trouble)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_cover_url("You Are Here", isbn13="9780063394056")


# ----- blurbs --------------------------------------------------------------------


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_open_library(monkeypatch, works=None, search_docs=None, isbn_covers=()):
    """Answer Open Library requests from the given data; record every URL asked for."""
    asked = []
    docs = [{"key": "/works/OL1W", "cover_i": 42}] if search_docs is None else search_docs

    def urlopen(request, timeout=None):
        url = request.full_url
        asked.append(url)
        if url.startswith("https://openlibrary.org/search.json"):
            return FakeResponse(json.dumps({"docs": docs}).encode())
        if url.startswith("https://openlibrary.org/works/"):
            key = url.removeprefix("https://openlibrary.org").removesuffix(".json")
            if works is None or key not in works:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return FakeResponse(json.dumps(works[key]).encode())
        if url.startswith("https://covers.openlibrary.org/b/isbn/"):
            if any(code in url for code in isbn_covers):
                return FakeResponse(b"")
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        raise AssertionError(f"unexpected request: {url}")

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    return asked


def test_find_book_returns_cover_and_blurb(monkeypatch):
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": "A witch on an island."}})
    assert covers.find_book("Circe", "Madeline Miller") == covers.Found(
        cover_url="https://covers.openlibrary.org/b/id/42-M.jpg", blurb="A witch on an island."
    )


def test_find_book_reads_descriptions_stored_as_text_objects(monkeypatch):
    works = {"/works/OL1W": {"description": {"type": "/type/text", "value": "A witch on an island."}}}
    fake_open_library(monkeypatch, works=works)
    assert covers.find_book("Circe").blurb == "A witch on an island."


def test_find_book_without_a_description_has_an_empty_blurb(monkeypatch):
    fake_open_library(monkeypatch, works={"/works/OL1W": {"title": "Circe"}})
    assert covers.find_book("Circe") == covers.Found(cover_url="https://covers.openlibrary.org/b/id/42-M.jpg")


def test_find_book_without_a_work_page_has_an_empty_blurb(monkeypatch):
    fake_open_library(monkeypatch, works={})  # the work page answers 404
    assert covers.find_book("Circe") == covers.Found(cover_url="https://covers.openlibrary.org/b/id/42-M.jpg")


def test_find_book_with_no_match_finds_nothing(monkeypatch):
    asked = fake_open_library(monkeypatch, search_docs=[])
    assert covers.find_book("A book nobody has heard of") == covers.Found()
    assert len(asked) == 1


def test_find_book_prefers_the_isbn_cover(monkeypatch):
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": "Blurb."}}, isbn_covers=["9780316556347"])
    found = covers.find_book("Circe", isbn13="9780316556347")
    assert found == covers.Found(cover_url="https://covers.openlibrary.org/b/isbn/9780316556347-M.jpg", blurb="Blurb.")


def test_find_book_network_trouble_fails_the_lookup(monkeypatch):
    def urlopen(*args, **kwargs):
        raise ConnectionResetError("reset by peer")

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_book("Circe")


def test_find_book_server_errors_fail_the_lookup(monkeypatch):
    def urlopen(request, timeout=None):
        if "/works/" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", {}, None)
        return FakeResponse(json.dumps({"docs": [{"key": "/works/OL1W"}]}).encode())

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_book("Circe")


def test_find_book_gives_up_once_the_app_is_closing(monkeypatch):
    asked = fake_open_library(monkeypatch)
    covers.cancel_pending()
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_book("Circe")
    assert asked == []


def test_lookups_waiting_their_turn_never_go_online_after_closing(monkeypatch):
    server_reply = threading.Event()
    asked = []

    def slow_search(request, timeout=None):
        asked.append(request.full_url)
        server_reply.wait(5)
        return FakeResponse(json.dumps({"docs": []}).encode())

    monkeypatch.setattr(covers.urllib.request, "urlopen", slow_search)

    def lookup():
        with pytest.raises(covers.CoverLookupFailed):
            covers.find_book("Circe")

    waiting = [threading.Thread(target=lookup) for _ in range(6)]  # more than the 4 slots
    for t in waiting:
        t.start()
    deadline = time.monotonic() + 2
    while len(asked) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    covers.cancel_pending()
    for t in waiting:
        t.join(timeout=2)
    server_reply.set()  # the 4 in flight finish and free their slots for the 2 waiting
    time.sleep(0.3)
    assert len(asked) == 4


@pytest.mark.parametrize(
    "description, blurb",
    [
        (
            "**From the *New York Times* bestselling author, an _intoxicating_ novel.**\r\n\r\n"
            "Piranesi's house is no ordinary   building.",
            "From the New York Times bestselling author, an intoxicating novel.\n\nPiranesi's house is no ordinary building.",
        ),
        (
            "A dystopian novel.\r\n\r\n----------\t\t\r\nAlso contained in:\t\t\r\n"
            "[Novels (Animal Farm / Nineteen Eighty-Four)](https://openlibrary.org/works/OL2W)",
            "A dystopian novel.",
        ),
        (
            "Told by [Bilbo](https://example.test/bilbo) ([source][1])\n\n\n\n[1]: https://example.test/source",
            "Told by Bilbo",
        ),
        ("First line\nsecond line\r\n\r\n\r\nNext paragraph", "First line\nsecond line\n\nNext paragraph"),
        ("Snake_case_words and 3 * 4 * 5 stay as they are.", "Snake_case_words and 3 * 4 * 5 stay as they are."),
        ("## About the book\nA witch on an island.", "About the book\nA witch on an island."),
        ("   \r\n  ", ""),
    ],
)
def test_blurbs_come_back_as_plain_text(monkeypatch, description, blurb):
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": description}})
    assert covers.find_book("Any book").blurb == blurb
