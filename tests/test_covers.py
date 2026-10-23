import http.client
import threading
import time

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
