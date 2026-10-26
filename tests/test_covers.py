import http.client
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.parse

import pytest

from book_randomiser import covers


@pytest.fixture(autouse=True)
def app_open():
    covers._closing.clear()
    yield
    covers._closing.clear()


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    """No pacing or back-off pauses unless a test asks for them, so the suite stays fast."""
    monkeypatch.setattr(covers, "_open_library_pacer", covers._Pacer(0))
    monkeypatch.setattr(covers, "_isbn_cover_pacer", covers._Pacer(0))
    monkeypatch.setattr(covers, "_RETRY_WAITS", (0, 0))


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

    waiting = [threading.Thread(target=lookup) for _ in range(6)]  # more than the 3 slots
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

    waiting = [threading.Thread(target=lookup) for _ in range(6)]  # more than the 3 slots
    for t in waiting:
        t.start()
    deadline = time.monotonic() + 2
    while len(asked) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    covers.cancel_pending()
    for t in waiting:
        t.join(timeout=2)
    server_reply.set()  # the 3 in flight finish and free their slots for the 3 waiting
    time.sleep(0.3)
    assert len(asked) == 3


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


# ----- finding the cover and blurb separately -----------------------------------------


def fake_searches(monkeypatch, by_title, by_isbn=None, works=None):
    """Answer title searches with by_title, ISBN searches from by_isbn, and work pages from works."""
    asked = []

    def urlopen(request, timeout=None):
        url = request.full_url
        asked.append(url)
        if url.startswith("https://openlibrary.org/search.json"):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            docs = (by_isbn or {}).get(query["isbn"][0], []) if "isbn" in query else by_title
            return FakeResponse(json.dumps({"docs": docs}).encode())
        if url.startswith("https://openlibrary.org/works/"):
            key = url.removeprefix("https://openlibrary.org").removesuffix(".json")
            if key not in (works or {}):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return FakeResponse(json.dumps(works[key]).encode())
        if url.startswith("https://covers.openlibrary.org/b/isbn/"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        raise AssertionError(f"unexpected request: {url}")

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    return asked


def test_find_book_gets_the_blurb_from_the_isbns_work_when_the_top_match_has_none(monkeypatch):
    fake_searches(
        monkeypatch,
        by_title=[{"key": "/works/EMPTY", "title": "A Man Called Ove", "cover_i": 7}],
        by_isbn={"9781476738024": [{"key": "/works/OVE", "title": "En man som heter Ove"}]},
        works={"/works/EMPTY": {}, "/works/OVE": {"description": "Meet Ove."}},
    )
    found = covers.find_book("A Man Called Ove", "Fredrik Backman", isbn13="9781476738024")
    assert found == covers.Found(cover_url="https://covers.openlibrary.org/b/id/7-M.jpg", blurb="Meet Ove.")


def test_find_book_gets_a_blurb_even_when_no_cover_exists(monkeypatch):
    fake_searches(
        monkeypatch,
        by_title=[{"key": "/works/OL1W", "title": "The Midnight Train"}],
        works={"/works/OL1W": {"description": "Where would you stop?"}},
    )
    assert covers.find_book("The Midnight Train") == covers.Found(blurb="Where would you stop?")


def test_find_book_gets_the_cover_and_blurb_from_different_matches(monkeypatch):
    fake_searches(
        monkeypatch,
        by_title=[
            {"key": "/works/A", "title": "Circe"},
            {"key": "/works/B", "title": "Circe: A Novel", "cover_i": 9},
        ],
        works={"/works/A": {"description": "A witch on an island."}, "/works/B": {}},
    )
    found = covers.find_book("Circe", "Madeline Miller")
    assert found == covers.Found(cover_url="https://covers.openlibrary.org/b/id/9-M.jpg", blurb="A witch on an island.")


def test_find_book_ignores_other_search_results_with_a_different_title(monkeypatch):
    asked = fake_searches(
        monkeypatch,
        by_title=[
            {"key": "/works/A", "title": "Circe"},
            {"key": "/works/SUMMARY", "title": "Summary of Circe", "cover_i": 3},
        ],
        works={"/works/A": {}, "/works/SUMMARY": {"description": "A study guide."}},
    )
    assert covers.find_book("Circe") == covers.Found()
    assert not any("SUMMARY" in url for url in asked)


def test_find_book_stops_asking_for_blurbs_once_one_is_found(monkeypatch):
    docs = [{"key": f"/works/W{n}", "title": "Circe"} for n in range(5)]
    works = {f"/works/W{n}": {"description": f"Blurb {n}."} for n in range(1, 5)} | {"/works/W0": {}}
    asked = fake_searches(monkeypatch, by_title=docs, works=works)
    assert covers.find_book("Circe").blurb == "Blurb 1."
    assert [url for url in asked if "/works/" in url] == [
        "https://openlibrary.org/works/W0.json",
        "https://openlibrary.org/works/W1.json",
    ]


def test_find_book_gives_up_on_a_blurb_after_a_few_works(monkeypatch):
    docs = [{"key": f"/works/W{n}", "title": "Circe"} for n in range(6)]
    asked = fake_searches(monkeypatch, by_title=docs, works={f"/works/W{n}": {} for n in range(6)})
    assert covers.find_book("Circe").blurb == ""
    assert len([url for url in asked if "/works/" in url]) == 3


def test_find_book_without_an_isbn_does_not_search_by_isbn(monkeypatch):
    asked = fake_searches(monkeypatch, by_title=[])
    covers.find_book("Circe", "Madeline Miller")
    assert not any("isbn" in url for url in asked)


def test_find_book_searches_by_isbn_10_when_there_is_no_isbn_13(monkeypatch):
    fake_searches(
        monkeypatch,
        by_title=[],
        by_isbn={"0316556343": [{"key": "/works/OL1W", "title": "Circe", "cover_i": 5}]},
        works={"/works/OL1W": {"description": "A witch on an island."}},
    )
    found = covers.find_book("Circe", isbn="0316556343")
    assert found == covers.Found(cover_url="https://covers.openlibrary.org/b/id/5-M.jpg", blurb="A witch on an island.")


def test_find_book_asks_about_a_work_once_even_when_both_searches_find_it(monkeypatch):
    doc = {"key": "/works/OL1W", "title": "Circe"}
    asked = fake_searches(monkeypatch, by_title=[doc], by_isbn={"9780316556347": [doc]}, works={"/works/OL1W": {}})
    assert covers.find_book("Circe", isbn13="9780316556347") == covers.Found()
    assert [url for url in asked if "/works/" in url] == ["https://openlibrary.org/works/OL1W.json"]


def test_bold_text_running_over_several_lines_is_unmarked(monkeypatch):
    description = "**NATIONAL BESTSELLER\nWINNER of a prize**\n\nA journey through Taiwan."
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": description}})
    assert covers.find_book("Two Trees Make a Forest").blurb == (
        "NATIONAL BESTSELLER\nWINNER of a prize\n\nA journey through Taiwan."
    )


def test_bold_markers_in_different_paragraphs_are_left_alone(monkeypatch):
    description = "Rated **five\n\nstars** by readers."
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": description}})
    assert covers.find_book("Circe").blurb == "Rated **five\n\nstars** by readers."


# ----- pacing and trying again ---------------------------------------------------------


def timed(monkeypatch):
    """Note when each request (to the urlopen already faked) starts: [(url, time), …]."""
    started = []
    answer = covers.urllib.request.urlopen

    def urlopen(request, timeout=None):
        started.append((request.full_url, time.monotonic()))
        return answer(request, timeout)

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    return started


def failing_first(monkeypatch, *errors):
    """Raise these errors for the first requests, then answer as the urlopen already faked."""
    errors = list(errors)
    answer = covers.urllib.request.urlopen

    def urlopen(request, timeout=None):
        if errors:
            raise errors.pop(0)
        return answer(request, timeout)

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)


def http_error(code, headers=None):
    return urllib.error.HTTPError("https://openlibrary.org/search.json", code, "Trouble", headers or {}, None)


def in_threads(lookup, count):
    results = []
    threads = [threading.Thread(target=lambda: results.append(lookup())) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    return results


def test_open_library_requests_are_spaced_out_across_lookups_running_together(monkeypatch):
    monkeypatch.setattr(covers, "_open_library_pacer", covers._Pacer(0.05))
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": "Blurb."}})
    started = timed(monkeypatch)
    results = in_threads(lambda: covers.find_book("Circe"), 3)
    assert results == [covers.Found("https://covers.openlibrary.org/b/id/42-M.jpg", "Blurb.")] * 3
    times = sorted(t for _, t in started)
    assert len(times) == 6  # a search and a work page each
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) > 0.03  # 0.05 apart, give or take the thread waking a little late
    assert times[-1] - times[0] > 0.2


def test_isbn_cover_checks_are_paced_separately_from_other_requests(monkeypatch):
    monkeypatch.setattr(covers, "_open_library_pacer", covers._Pacer(0.2))
    monkeypatch.setattr(covers, "_isbn_cover_pacer", covers._Pacer(0.2))
    fake_open_library(monkeypatch)  # neither ISBN has a cover
    started = timed(monkeypatch)
    covers.find_cover_url("Circe", isbn="0316556343", isbn13="9780316556347")
    [(isbn13, t1), (isbn10, t2), (search, t3)] = started
    assert "/b/isbn/9780316556347" in isbn13 and "/b/isbn/0316556343" in isbn10 and "search.json" in search
    assert t2 - t1 > 0.15  # the second ISBN check waits its turn
    assert t3 - t2 < 0.1  # but the search doesn't wait behind it


@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError("reset by peer"),
        TimeoutError("_ssl.c: The handshake operation timed out"),
        http.client.RemoteDisconnected("closed"),
        http_error(429),
        http_error(500),
        http_error(502),
        http_error(503),
        http_error(504),
    ],
)
def test_passing_trouble_is_tried_again(monkeypatch, error):
    asked = fake_open_library(monkeypatch, works={"/works/OL1W": {"description": "Blurb."}})
    failing_first(monkeypatch, error)
    assert covers.find_book("Circe") == covers.Found("https://covers.openlibrary.org/b/id/42-M.jpg", "Blurb.")
    assert [url.split("?")[0] for url in asked] == [
        "https://openlibrary.org/search.json",
        "https://openlibrary.org/works/OL1W.json",
    ]


@pytest.mark.parametrize(
    "errors, pauses",
    [
        ([ConnectionResetError(), ConnectionResetError()], [3, 8]),  # longer each time
        ([http_error(429, {"Retry-After": "7"})], [7]),
        ([http_error(503, {"Retry-After": "1.5"})], [1.5]),
        ([http_error(429, {"Retry-After": "3600"})], [30]),  # but not for ever
        ([http_error(503, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})], [3]),
    ],
)
def test_pauses_grow_and_follow_retry_after(monkeypatch, errors, pauses):
    monkeypatch.setattr(covers, "_RETRY_WAITS", (3, 8))
    asked_pauses = []
    monkeypatch.setattr(covers, "_pause", asked_pauses.append)
    fake_open_library(monkeypatch)
    failing_first(monkeypatch, *errors)
    assert covers.find_book("Circe").cover_url == "https://covers.openlibrary.org/b/id/42-M.jpg"
    assert [p for p in asked_pauses if p] == pauses


@pytest.mark.parametrize("error", [ConnectionResetError("reset by peer"), http_error(503)])
def test_lasting_trouble_fails_after_three_tries(monkeypatch, error):
    asked = []

    def urlopen(request, timeout=None):
        asked.append(request.full_url)
        raise error

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_book("Circe")
    assert len(asked) == 3 and len(set(asked)) == 1


@pytest.mark.parametrize(
    "error",
    [
        http_error(403),
        urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided")),  # offline
    ],
)
def test_trouble_that_wont_pass_soon_is_not_tried_again(monkeypatch, error):
    asked = []

    def urlopen(request, timeout=None):
        asked.append(request.full_url)
        raise error

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    with pytest.raises(covers.CoverLookupFailed):
        covers.find_book("Circe")
    assert len(asked) == 1


def test_missing_pages_are_not_asked_for_again(monkeypatch):
    asked = fake_open_library(monkeypatch, works={})  # the work page and ISBN cover answer 404
    assert covers.find_book("Circe", isbn13="9780316556347") == covers.Found(
        cover_url="https://covers.openlibrary.org/b/id/42-M.jpg"
    )
    assert len(asked) == len(set(asked))


def test_busy_isbn_covers_are_not_tried_again_but_fall_back_to_the_search(monkeypatch):
    asked = fake_open_library(monkeypatch)
    failing_first(monkeypatch, urllib.error.HTTPError("https://covers.openlibrary.org/b/isbn/", 503, "Busy", {}, None))
    assert covers.find_cover_url("Circe", isbn13="9780316556347") == "https://covers.openlibrary.org/b/id/42-M.jpg"
    assert [url.split("?")[0] for url in asked] == ["https://openlibrary.org/search.json"]


def lookup_thread(monkeypatch):
    """Note the background thread that makes the requests (to the urlopen already faked)."""
    threads = []
    answer = covers.urllib.request.urlopen

    def urlopen(request, timeout=None):
        threads.append(threading.current_thread())
        return answer(request, timeout)

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    return threads


def assert_closing_ends_the_lookup(threads):
    caller = threading.Thread(target=lambda: pytest.raises(covers.CoverLookupFailed, covers.find_book, "Circe"))
    caller.start()
    deadline = time.monotonic() + 2
    while not threads and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)  # now waiting for its next go
    covers.cancel_pending()
    caller.join(timeout=1)
    threads[0].join(timeout=1)
    assert not caller.is_alive() and not threads[0].is_alive()
    assert len(threads) == 1  # never went online again


def test_a_lookup_waiting_for_its_turn_gives_up_when_the_app_closes(monkeypatch):
    monkeypatch.setattr(covers, "_open_library_pacer", covers._Pacer(30))
    fake_open_library(monkeypatch, works={"/works/OL1W": {"description": "Blurb."}})
    assert_closing_ends_the_lookup(lookup_thread(monkeypatch))


def test_a_lookup_pausing_before_trying_again_gives_up_when_the_app_closes(monkeypatch):
    monkeypatch.setattr(covers, "_RETRY_WAITS", (30, 30))

    def urlopen(request, timeout=None):
        raise ConnectionResetError("reset by peer")

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    assert_closing_ends_the_lookup(lookup_thread(monkeypatch))


def test_only_three_lookups_run_at_once(monkeypatch):
    server_reply = threading.Event()
    lock = threading.Lock()
    in_flight = [0]
    most = [0]

    def slow_search(request, timeout=None):
        with lock:
            in_flight[0] += 1
            most[0] = max(most[0], in_flight[0])
        server_reply.wait(5)
        with lock:
            in_flight[0] -= 1
        return FakeResponse(json.dumps({"docs": []}).encode())

    monkeypatch.setattr(covers.urllib.request, "urlopen", slow_search)
    lookups = [threading.Thread(target=covers.find_book, args=("Circe",)) for _ in range(5)]
    for t in lookups:
        t.start()
    deadline = time.monotonic() + 2
    while in_flight[0] < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)  # give any others a chance to start too
    assert in_flight[0] == 3
    server_reply.set()
    for t in lookups:
        t.join(timeout=2)
    assert most[0] == 3
