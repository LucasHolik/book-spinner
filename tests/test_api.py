import random
import threading
import time

from book_randomiser.api import Api
from book_randomiser.library import Library


def make_api(tmp_path, cover_finder=lambda **_: "https://example.test/c.jpg"):
    return Api(Library(tmp_path / "library.json", rng=random.Random(1), cover_finder=cover_finder))


def wait_until_idle(api, timeout=5):
    deadline = time.monotonic() + timeout
    while api.cover_progress()["progress"]["running"]:
        assert time.monotonic() < deadline, "cover fetch never finished"
        time.sleep(0.01)


def test_fetch_covers_replies_with_state_and_progress(tmp_path):
    api = make_api(tmp_path)
    api.add("Circe")
    res = api.fetch_covers()
    assert res["ok"] and "state" in res
    assert {"running", "stopping", "queued", "working", "finished"} <= set(res["progress"])
    wait_until_idle(api)
    assert api.state()["state"]["spinner"][0]["cover_url"] == "https://example.test/c.jpg"


def test_cover_progress_is_light_and_skips_the_state(tmp_path):
    res = make_api(tmp_path).cover_progress()
    assert res["ok"] and "state" not in res
    assert res["progress"]["running"] is False


def test_stop_fetching_covers_replies_with_progress(tmp_path):
    release = threading.Event()
    def held(**_):
        assert release.wait(5), "test never released the cover lookups"
        return ""

    api = make_api(tmp_path, cover_finder=held)
    for n in range(6):
        api.add(f"Book {n}")
    api.fetch_covers()
    res = api.stop_fetching_covers()
    assert res["ok"] and res["progress"]["queued"] == []
    release.set()
    wait_until_idle(api)


def test_remove_cover_replies_with_updated_state(tmp_path):
    api = make_api(tmp_path)
    book = api.add("Circe")["book"]
    api.fetch_covers()
    wait_until_idle(api)
    res = api.remove_cover(book["id"])
    assert res["ok"] and res["state"]["spinner"][0]["cover_url"] == ""


def test_errors_come_back_as_messages(tmp_path):
    res = make_api(tmp_path).remove_cover("nope")
    assert res == {"ok": False, "error": "That book isn't in the library any more."}


def test_fetch_covers_can_refetch_one_removed_cover(tmp_path):
    api = make_api(tmp_path)
    book = api.add("Circe")["book"]
    api.remove_cover(book["id"])
    assert [b["id"] for b in api.cover_progress()["progress"]["removed"]] == [book["id"]]
    res = api.fetch_covers(book["id"])
    assert res["ok"] and res["progress"]["removed"] == []
    wait_until_idle(api)
    assert api.state()["state"]["spinner"][0]["cover_url"] == "https://example.test/c.jpg"


def test_fetch_covers_can_recheck_books_with_no_cover(tmp_path):
    api = make_api(tmp_path, cover_finder=lambda **_: "")
    api.add("Circe")
    api.fetch_covers()
    wait_until_idle(api)
    assert api.cover_progress()["progress"]["no_cover"] == 1
    res = api.fetch_covers(None, True)
    assert res["ok"] and [b["title"] for b in res["progress"]["queued"] + res["progress"]["working"]] == ["Circe"]
    wait_until_idle(api)


def test_state_includes_sort_and_search_keys(tmp_path):
    api = make_api(tmp_path)
    api.add("The Hobbit", "Tolkien")
    [book] = api.state()["state"]["spinner"]
    assert book["sort_title"] == "hobbit"
    assert book["search_text"] == "the hobbit tolkien"


def test_fetch_covers_can_recheck_books_with_no_blurb(tmp_path):
    api = make_api(tmp_path)
    api.add("Circe")
    api.fetch_covers()
    wait_until_idle(api)
    assert api.state()["state"]["spinner"][0]["blurb_status"] == "none"
    res = api.fetch_covers(None, False, True)
    assert res["ok"] and [b["title"] for b in res["progress"]["queued"] + res["progress"]["working"]] == ["Circe"]
    wait_until_idle(api)
