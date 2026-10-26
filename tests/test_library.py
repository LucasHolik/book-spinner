import json
import random
import threading
import time
from pathlib import Path

import pytest

from book_randomiser import covers
from book_randomiser.library import DuplicateBook, Library, LibraryError

EXPORT = (Path(__file__).parent / "fixtures" / "goodreads_library_export.csv").read_text()


def make_library(tmp_path, **kw):
    kw.setdefault("rng", random.Random(1))
    kw.setdefault("cover_finder", lambda **_: "")
    return Library(tmp_path / "library.json", **kw)


def titles(books):
    return sorted(b["title"] for b in books)


# ----- adding --------------------------------------------------------------------


def test_add_puts_book_on_spinner_and_saves(tmp_path):
    lib = make_library(tmp_path)
    lib.add("  Circe ", "Madeline   Miller")
    reopened = make_library(tmp_path)
    [book] = reopened.snapshot()["spinner"]
    assert (book["title"], book["author"]) == ("Circe", "Madeline Miller")


def test_add_rejects_blank_title(tmp_path):
    with pytest.raises(LibraryError):
        make_library(tmp_path).add("   ")


@pytest.mark.parametrize(
    "first, second",
    [
        (("Circe", "Madeline Miller"), ("circe", "")),
        (("The Secret History", "Donna Tartt"), ("Secret History", "Tartt")),
        (("Atomic Habits: An Easy & Proven Way", "James Clear"), ("Atomic Habits", "")),
        (("Pride & Prejudice", ""), ("Pride and Prejudice", "Jane Austen")),
        (("Les Misérables", "Victor Hugo"), ("Les Miserables", "Victor Hugo")),
    ],
)
def test_add_detects_duplicates_loosely(tmp_path, first, second):
    lib = make_library(tmp_path)
    lib.add(*first)
    with pytest.raises(DuplicateBook, match="already on the wheel"):
        lib.add(*second)


def test_same_title_different_author_is_not_a_duplicate(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Beloved", "Toni Morrison")
    lib.add("Beloved", "Someone Else")
    assert len(lib.snapshot()["spinner"]) == 2


def test_add_refuses_book_already_picked(tmp_path):
    lib = make_library(tmp_path)
    lib.keep(lib.add("Circe")["id"])
    with pytest.raises(DuplicateBook, match="already picked"):
        lib.add("Circe")


# ----- Goodreads import ------------------------------------------------------------


def test_import_sorts_shelves(tmp_path):
    lib = make_library(tmp_path)
    summary = lib.import_goodreads(EXPORT)
    assert (summary.added, summary.marked_read, summary.already_known, summary.other_shelves) == (3, 1, 0, 0)
    state = lib.snapshot()
    assert titles(state["spinner"]) == ["Circe", "Fahrenheit 451", "Normal People"]
    read = next(b for b in state["history"] if b["title"] == "The Hunger Games")
    assert read["title"] == "The Hunger Games"
    assert read["series"] == "The Hunger Games, #1"
    assert read["reason"] == "read-on-goodreads"
    assert read["isbn13"] == "9780439023481"
    assert read["picked_on"] == "2020-01-02"  # Goodreads' own "Date Read"


def test_reimport_adds_nothing_and_skips_picked_books(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(EXPORT)
    picked = lib.keep(lib.pick()["id"])
    summary = lib.import_goodreads(EXPORT)
    assert (summary.added, summary.marked_read, summary.already_known) == (0, 0, 3)
    assert picked["id"] not in {b["id"] for b in lib.snapshot()["spinner"]}


def test_import_fills_in_details_for_hand_typed_books(tmp_path):
    lib = make_library(tmp_path)
    lib.add("circe")
    summary = lib.import_goodreads(EXPORT)
    assert summary.already_known == 1
    circe = next(b for b in lib.snapshot()["spinner"] if b["title"] == "circe")
    assert circe["author"] == "Madeline Miller"
    assert circe["goodreads_id"] == "35031085"


def test_add_explains_book_was_read_on_goodreads(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(EXPORT)
    with pytest.raises(DuplicateBook, match="marked as read on Goodreads on 2 Jan 2020"):
        lib.add("hunger games", "Collins")


def test_import_moves_books_read_since_onto_history(tmp_path):
    lib = make_library(tmp_path)
    lib.add("The Hunger Games")
    lib.import_goodreads(EXPORT)
    state = lib.snapshot()
    assert "The Hunger Games" not in titles(state["spinner"])
    assert "The Hunger Games" in titles(state["history"])


def test_import_saves_currently_reading_books_to_history(tmp_path):
    lib = make_library(tmp_path)
    summary = lib.import_goodreads(EXPORT)
    assert summary.marked_reading == 1
    reading = next(b for b in lib.snapshot()["history"] if b["title"].startswith("Atomic Habits"))
    assert reading["reason"] == "reading-on-goodreads"
    assert reading["picked_on"] == ""  # Goodreads has no "Date Read" for it yet


def test_import_moves_books_started_since_off_the_wheel(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Atomic Habits", "James Clear")
    summary = lib.import_goodreads(EXPORT)
    assert summary.marked_reading == 1
    state = lib.snapshot()
    assert not any(b["title"] == "Atomic Habits" for b in state["spinner"])
    [reading] = [b for b in state["history"] if b["title"] == "Atomic Habits"]
    assert reading["reason"] == "reading-on-goodreads"


def test_import_marks_finished_books_read_on_reimport(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(EXPORT)
    finished = EXPORT.replace("currently-reading", "read")
    summary = lib.import_goodreads(finished)
    assert (summary.marked_read, summary.marked_reading) == (1, 0)
    history = lib.snapshot()["history"]
    assert len(history) == 2
    assert {b["reason"] for b in history} == {"read-on-goodreads"}


def test_import_leaves_out_custom_shelves(tmp_path):
    lib = make_library(tmp_path)
    summary = lib.import_goodreads(EXPORT.replace("currently-reading", "did-not-finish"))
    assert (summary.marked_reading, summary.other_shelves) == (0, 1)
    assert not any(b["title"].startswith("Atomic Habits") for b in lib.snapshot()["history"])


def test_add_explains_book_is_being_read_on_goodreads(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(EXPORT)
    with pytest.raises(DuplicateBook, match="currently reading on Goodreads"):
        lib.add("Atomic Habits", "James Clear")


def test_import_rejects_other_csv(tmp_path):
    with pytest.raises(LibraryError, match="Goodreads"):
        make_library(tmp_path).import_goodreads("name,age\nbob,3\n")


def test_import_handles_byte_order_mark(tmp_path):
    summary = make_library(tmp_path).import_goodreads("﻿" + EXPORT)
    assert summary.added == 3


# ----- picking ---------------------------------------------------------------------


def test_pick_changes_nothing(tmp_path):
    lib = make_library(tmp_path)
    for t in ("A book", "B book", "C book"):
        lib.add(t)
    before = lib.snapshot()
    book = lib.pick()
    assert book["title"] in titles(before["spinner"])
    assert lib.snapshot() == before
    assert make_library(tmp_path).snapshot() == before


def test_keep_moves_book_to_top_of_history(tmp_path):
    lib = make_library(tmp_path)
    for t in ("A book", "B book", "C book"):
        lib.add(t)
    first = lib.keep(lib.pick()["id"])
    second = lib.keep(lib.pick()["id"])
    state = lib.snapshot()
    assert [b["id"] for b in state["history"]] == [second["id"], first["id"]]
    assert state["history"][0]["reason"] == "picked"
    assert state["history"][0]["picked_on"]
    assert len(state["spinner"]) == 1


def test_keep_unknown_book_errors(tmp_path):
    lib = make_library(tmp_path)
    book = lib.keep(lib.add("Circe")["id"])
    with pytest.raises(LibraryError, match="isn't on the wheel"):
        lib.keep(book["id"])


def test_pick_is_random(tmp_path):
    seen = set()
    for seed in range(30):
        lib = Library(tmp_path / f"{seed}.json", rng=random.Random(seed), cover_finder=lambda **_: "")
        for t in ("One", "Two", "Three"):
            lib.add(t)
        seen.add(lib.pick()["title"])
    assert seen == {"One", "Two", "Three"}


def test_pick_from_empty_wheel_errors(tmp_path):
    with pytest.raises(LibraryError, match="no books"):
        make_library(tmp_path).pick()


def test_pick_can_exclude_the_book_she_rejected(tmp_path):
    lib = make_library(tmp_path)
    lib.add("One")
    lib.add("Two")
    for _ in range(20):
        first = lib.pick()
        assert lib.pick(exclude_id=first["id"])["id"] != first["id"]
    assert len(lib.snapshot()["spinner"]) == 2


def test_pick_excluding_the_only_book_errors(tmp_path):
    lib = make_library(tmp_path)
    book = lib.add("Only one")
    with pytest.raises(LibraryError, match="only book"):
        lib.pick(exclude_id=book["id"])


def test_put_back_returns_book_to_spinner(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(EXPORT)
    read = lib.snapshot()["history"][0]
    lib.put_back(read["id"])
    state = lib.snapshot()
    back = next(b for b in state["spinner"] if b["id"] == read["id"])
    assert back["picked_on"] == back["reason"] == ""
    assert read["id"] not in {b["id"] for b in state["history"]}


def test_remove_from_either_list(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Keep")
    lib.add("Bin me")
    lib.add("Picked")
    spinner = {b["title"]: b["id"] for b in lib.snapshot()["spinner"]}
    lib.remove(spinner["Bin me"])
    lib.remove(lib.keep(spinner["Picked"])["id"])
    with pytest.raises(LibraryError):
        lib.remove("nope")
    state = lib.snapshot()
    assert len(state["spinner"]) == 1 and state["history"] == []


# ----- sorting & searching ---------------------------------------------------------


def test_snapshot_gives_each_book_a_sort_title(tmp_path):
    lib = make_library(tmp_path)
    for title in ("the Secret History", "Émile", "A Little Life", "“Beloved”", "Circe"):
        lib.add(title)
    lib.keep(lib.add("An Unkindness of Ghosts")["id"])
    state = lib.snapshot()
    ordered = sorted(state["spinner"], key=lambda b: b["sort_title"])
    assert [b["title"] for b in ordered] == [
        "“Beloved”",
        "Circe",
        "Émile",
        "A Little Life",
        "the Secret History",
    ]
    assert state["history"][0]["sort_title"] == "unkindness of ghosts"


def test_snapshot_gives_each_book_folded_search_text(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Les Misérables (Les Mis, #1)", "Victor  Hugo")
    lib.add("The Hobbit", "J.R.R. Tolkien")
    lib.add("Pride & Prejudice")
    les_mis, hobbit, pride = lib.snapshot()["spinner"]
    assert les_mis["search_text"] == "les miserables victor hugo les mis 1"
    assert hobbit["search_text"] == "the hobbit j r r tolkien"
    assert pride["search_text"] == "pride and prejudice"


def test_sort_and_search_keys_are_not_saved(tmp_path):
    lib = make_library(tmp_path)
    lib.keep(lib.add("Circe")["id"])
    lib.add("Beloved")
    saved = json.loads((tmp_path / "library.json").read_text())
    assert len(saved["spinner"]) == len(saved["history"]) == 1
    for book in saved["spinner"] + saved["history"]:
        assert "sort_title" not in book and "search_text" not in book


# ----- covers & storage --------------------------------------------------------------


def test_cover_is_looked_up_once_and_cached(tmp_path):
    calls = []

    def finder(**query):
        calls.append(query)
        return "https://example.test/cover.jpg"

    lib = make_library(tmp_path, cover_finder=finder)
    book = lib.add("Circe", "Madeline Miller")
    assert lib.cover(book["id"]) == "https://example.test/cover.jpg"
    assert lib.cover(book["id"]) == "https://example.test/cover.jpg"
    assert len(calls) == 1
    assert make_library(tmp_path).snapshot()["spinner"][0]["cover_url"].endswith("cover.jpg")


def test_cover_failure_is_retried_later(tmp_path):
    def offline(**_):
        raise covers.CoverLookupFailed("no network")

    lib = make_library(tmp_path, cover_finder=offline)
    book = lib.add("Circe")
    assert lib.cover(book["id"]) == ""
    assert lib.snapshot()["spinner"][0]["cover_url"] is None


def test_damaged_save_file_is_kept_aside(tmp_path):
    (tmp_path / "library.json").write_text("{not json")
    lib = make_library(tmp_path)
    assert lib.snapshot() == {"spinner": [], "history": []}
    assert (tmp_path / "library.damaged.json").read_text() == "{not json"


def test_leftover_temp_files_are_cleaned_up(tmp_path):
    (tmp_path / ".library.json.abc123.tmp").write_text("{half a save")
    (tmp_path / "unrelated.tmp").write_text("not ours")
    make_library(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["unrelated.tmp"]


def test_save_file_is_plain_json(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Circe")
    data = json.loads((tmp_path / "library.json").read_text())
    assert data["version"] == 1 and data["spinner"][0]["title"] == "Circe"


# ----- fetching covers in the background -------------------------------------------


def wait_for_covers(lib, until=lambda p: not p["running"], timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        progress = lib.cover_progress()
        if until(progress):
            return progress
        time.sleep(0.01)
    raise AssertionError(f"cover fetch never settled: {lib.cover_progress()}")


def held_finder(release, url=""):
    """A cover finder whose lookups stay in flight until `release` is set."""

    def finder(**query):
        assert release.wait(5), "test never released the cover lookups"
        return url

    return finder


def fake_covers(**query):
    if query["title"].startswith("No cover"):
        return ""
    if query["title"].startswith("Offline"):
        raise covers.CoverLookupFailed("no network")
    return f"https://example.test/{query['title']}.jpg"


def test_nothing_is_fetched_until_asked(tmp_path):
    calls = []
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q) or "")
    lib.add("Circe")
    assert lib.cover_progress() == {
        "running": False,
        "stopping": False,
        "queued": [],
        "working": [],
        "finished": [],
        "removed": [],
        "not_looked_up": 1,
        "no_cover": 0,
    }
    assert calls == []


def test_fetch_covers_looks_up_every_book_and_reports_outcomes(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_covers)
    for title in ("Circe", "No cover here", "Offline book"):
        lib.add(title)
    lib.keep(lib.add("Picked one")["id"])
    started = lib.fetch_covers()
    assert started["running"]
    progress = wait_for_covers(lib)
    outcomes = {b["title"]: (b["outcome"], b["cover_url"]) for b in progress["finished"]}
    assert outcomes == {
        "Circe": ("found", "https://example.test/Circe.jpg"),
        "No cover here": ("none", ""),
        "Offline book": ("failed", ""),
        "Picked one": ("found", "https://example.test/Picked one.jpg"),
    }
    assert progress["queued"] == progress["working"] == []
    saved = {b["title"]: b["cover_url"] for b in make_library(tmp_path).snapshot()["spinner"]}
    assert saved == {"Circe": "https://example.test/Circe.jpg", "No cover here": "", "Offline book": None}


def test_fetch_covers_skips_books_already_looked_up_and_retries_failures(tmp_path):
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return fake_covers(**query)

    lib = make_library(tmp_path, cover_finder=finder)
    for title in ("Circe", "No cover here", "Offline book"):
        lib.add(title)
    lib.fetch_covers()
    wait_for_covers(lib)
    calls.clear()
    lib.fetch_covers()
    progress = wait_for_covers(lib)
    assert calls == ["Offline book"]
    assert [b["title"] for b in progress["finished"]] == ["Offline book"]  # the last run only


def test_fetch_covers_does_wheel_books_first(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    lib.keep(lib.add("Picked")["id"])
    for title in ("One", "Two", "Three"):
        lib.add(title)
    lib.fetch_covers()
    progress = wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    assert sorted(b["title"] for b in progress["working"]) == ["One", "Three", "Two"]
    assert [b["title"] for b in progress["queued"]] == ["Picked"]
    release.set()
    wait_for_covers(lib)


def test_fetch_with_nothing_to_do_finishes_straight_away(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_covers)
    progress = lib.fetch_covers()
    assert not progress["running"] and progress["queued"] == progress["finished"] == []


def test_cover_progress_shows_queue_and_books_being_looked_up(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    for n in range(6):
        lib.add(f"Book {n}")
    lib.fetch_covers()
    progress = wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    assert len(progress["queued"]) == 3
    assert {"id", "title", "author", "cover_url"} <= set(progress["queued"][0])
    release.set()
    assert len(wait_for_covers(lib)["finished"]) == 6


def test_stop_drops_the_queue_and_lets_current_lookups_finish(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release, "https://example.test/c.jpg"))
    for n in range(10):
        lib.add(f"Book {n}")
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    stopped = lib.stop_fetching_covers()
    assert stopped["running"] and stopped["stopping"] and stopped["queued"] == []
    release.set()
    progress = wait_for_covers(lib)
    assert not progress["stopping"]
    assert len(progress["finished"]) == 3
    looked_up = [b for b in lib.snapshot()["spinner"] if b["cover_url"] is not None]
    assert len(looked_up) == 3


def test_fetching_again_while_running_adds_new_books_once(tmp_path):
    release = threading.Event()
    calls = []

    def finder(**query):
        calls.append(query["title"])
        assert release.wait(5), "test never released the cover lookups"
        return ""

    lib = make_library(tmp_path, cover_finder=finder)
    for n in range(5):
        lib.add(f"Book {n}")
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    lib.add("Late arrival")
    progress = lib.fetch_covers()
    assert [b["title"] for b in progress["queued"]] == ["Book 3", "Book 4", "Late arrival"]
    release.set()
    wait_for_covers(lib)
    assert sorted(calls) == sorted([f"Book {n}" for n in range(5)] + ["Late arrival"])


def test_books_removed_while_queued_are_skipped(tmp_path):
    release = threading.Event()
    calls = []
    held = held_finder(release)
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q["title"]) or held(**q))
    ids = [lib.add(f"Book {n}")["id"] for n in range(6)]
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    lib.remove(ids[5])
    assert [b["title"] for b in lib.cover_progress()["queued"]] == ["Book 3", "Book 4"]
    release.set()
    wait_for_covers(lib)
    assert "Book 5" not in calls


def test_a_broken_cover_finder_does_not_wedge_the_queue(tmp_path):
    def broken(**query):
        raise RuntimeError("bug")

    lib = make_library(tmp_path, cover_finder=broken)
    lib.add("Circe")
    lib.fetch_covers()
    [book] = wait_for_covers(lib)["finished"]
    assert book["outcome"] == "failed"


def test_remove_cover_takes_it_off_and_fetching_does_not_bring_it_back(tmp_path):
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return "https://example.test/c.jpg"

    lib = make_library(tmp_path, cover_finder=finder)
    book = lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    assert lib.remove_cover(book["id"])["cover_url"] == ""
    assert make_library(tmp_path).snapshot()["spinner"][0]["cover_url"] == ""
    lib.fetch_covers()
    wait_for_covers(lib)
    assert calls == ["Circe"]


def test_remove_cover_works_for_picked_books_and_shows_in_progress(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_covers)
    book = lib.keep(lib.add("Circe")["id"])
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(book["id"])
    assert lib.snapshot()["history"][0]["cover_url"] == ""
    progress = lib.cover_progress()
    [finished] = progress["finished"]
    assert (finished["outcome"], finished["cover_url"], finished["cover_removed"]) == ("found", "", True)
    assert [b["id"] for b in progress["removed"]] == [book["id"]]


def test_remove_cover_while_it_is_being_looked_up_wins(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release, "https://example.test/c.jpg"))
    book = lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 1)
    lib.remove_cover(book["id"])
    release.set()
    wait_for_covers(lib)
    assert lib.snapshot()["spinner"][0]["cover_url"] == ""


def test_remove_cover_of_unknown_book_errors(tmp_path):
    with pytest.raises(LibraryError, match="isn't in the library"):
        make_library(tmp_path).remove_cover("nope")


def test_close_abandons_the_cover_queue(tmp_path, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(covers, "cancel_pending", release.set)
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    for n in range(6):
        lib.add(f"Book {n}")
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    lib.close()
    assert len(wait_for_covers(lib)["finished"]) == 3


def test_cover_progress_counts_books_a_new_fetch_would_pick_up(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    for n in range(10):
        lib.add(f"Book {n}")
    assert lib.cover_progress()["not_looked_up"] == 10
    lib.fetch_covers()
    assert wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)["not_looked_up"] == 0
    lib.stop_fetching_covers()
    release.set()
    assert wait_for_covers(lib)["not_looked_up"] == 7


def test_removed_covers_are_listed_and_remembered(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_covers)
    keep = lib.add("Circe")
    gone = lib.add("Wrong cover")
    lib.fetch_covers()
    wait_for_covers(lib)
    removed = lib.remove_cover(gone["id"])
    assert (removed["cover_url"], removed["cover_removed"]) == ("", True)
    reopened = make_library(tmp_path, cover_finder=fake_covers)
    [listed] = reopened.cover_progress()["removed"]
    assert (listed["id"], listed["title"], listed["cover_removed"]) == (gone["id"], "Wrong cover", True)
    assert keep["id"] not in {b["id"] for b in reopened.cover_progress()["removed"]}
    assert reopened.cover_progress()["not_looked_up"] == 0


def test_fetching_a_removed_cover_again_brings_it_back(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_covers)
    book = lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(book["id"])
    started = lib.fetch_covers(book["id"])
    assert started["removed"] == []
    progress = wait_for_covers(lib)
    [finished] = progress["finished"]
    assert (finished["title"], finished["outcome"], finished["cover_removed"]) == ("Circe", "found", False)
    [saved] = make_library(tmp_path).snapshot()["spinner"]
    assert (saved["cover_url"], saved["cover_removed"]) == ("https://example.test/Circe.jpg", False)


def test_fetching_one_book_only_looks_up_that_book(tmp_path):
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return ""

    lib = make_library(tmp_path, cover_finder=finder)
    book = lib.add("Circe")
    lib.add("Never looked up")
    lib.remove_cover(book["id"])
    lib.fetch_covers(book["id"])
    wait_for_covers(lib)
    assert calls == ["Circe"]


def test_fetching_one_book_while_running_puts_it_first(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    for n in range(6):
        lib.add(f"Book {n}")
    removed = lib.add("Removed one")
    lib.remove_cover(removed["id"])
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    progress = lib.fetch_covers(removed["id"])
    assert [b["title"] for b in progress["queued"]] == ["Removed one", "Book 3", "Book 4", "Book 5"]
    release.set()
    wait_for_covers(lib)


def test_fetching_an_unknown_book_errors(tmp_path):
    with pytest.raises(LibraryError, match="isn't in the library"):
        make_library(tmp_path).fetch_covers("nope")


def test_save_files_from_before_removed_covers_still_load(tmp_path):
    old = {"version": 1, "spinner": [{"title": "Circe", "id": "abc", "cover_url": ""}], "history": []}
    (tmp_path / "library.json").write_text(json.dumps(old))
    lib = make_library(tmp_path)
    assert lib.snapshot()["spinner"][0]["cover_removed"] is False
    assert lib.cover_progress()["removed"] == []


def test_recheck_asks_again_about_books_with_no_cover(tmp_path):
    online = {"Circe": "https://example.test/Circe.jpg"}
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return online.get(query["title"], "")

    lib = make_library(tmp_path, cover_finder=finder)
    for title in ("Circe", "Late cover", "Still nothing"):
        lib.add(title)
    lib.fetch_covers()
    assert wait_for_covers(lib)["no_cover"] == 2
    online["Late cover"] = "https://example.test/late.jpg"  # added to Open Library since
    calls.clear()
    lib.fetch_covers(recheck_missing=True)
    progress = wait_for_covers(lib)
    assert sorted(calls) == ["Late cover", "Still nothing"]
    outcomes = {b["title"]: b["outcome"] for b in progress["finished"]}
    assert outcomes == {"Late cover": "found", "Still nothing": "none"}
    assert progress["no_cover"] == 1
    saved = {b["title"]: b["cover_url"] for b in make_library(tmp_path).snapshot()["spinner"]}
    assert saved["Late cover"] == "https://example.test/late.jpg"


def test_recheck_leaves_removed_covers_alone(tmp_path):
    calls = []
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q["title"]) or "")
    removed = lib.add("Removed one")
    lib.add("No cover")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(removed["id"])
    assert lib.cover_progress()["no_cover"] == 1
    calls.clear()
    lib.fetch_covers(recheck_missing=True)
    progress = wait_for_covers(lib)
    assert calls == ["No cover"]
    assert [b["title"] for b in progress["removed"]] == ["Removed one"]


def test_recheck_also_fetches_books_never_looked_up(tmp_path):
    calls = []
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q["title"]) or "")
    lib.add("Looked up")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.add("Brand new")
    calls.clear()
    lib.fetch_covers(recheck_missing=True)
    wait_for_covers(lib)
    assert sorted(calls) == ["Brand new", "Looked up"]


def test_stopping_a_recheck_leaves_the_rest_to_look_up(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release))
    for n in range(6):
        lib.add(f"Book {n}")
    release.set()
    lib.fetch_covers()
    wait_for_covers(lib)
    release.clear()
    lib.fetch_covers(recheck_missing=True)
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    lib.stop_fetching_covers()
    release.set()
    progress = wait_for_covers(lib)
    assert (progress["no_cover"], progress["not_looked_up"]) == (3, 3)


# ----- series --------------------------------------------------------------------


def shown(books):
    return [(b["title"], b["series_name"], b["series_number"], b["on_wheel"]) for b in books]


def test_only_the_next_book_in_a_series_is_on_the_wheel(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Mockingjay (The Hunger Games, #3)", "Suzanne Collins")
    lib.add("Circe")
    lib.add("Catching Fire (The Hunger Games, #2)", "Suzanne Collins")
    assert shown(lib.snapshot()["spinner"]) == [
        ("Catching Fire", "The Hunger Games", "2", True),
        ("Mockingjay", "The Hunger Games", "3", False),
        ("Circe", "", "", True),
    ]
    seen = {make_library(tmp_path, rng=random.Random(seed)).pick()["title"] for seed in range(30)}
    assert seen == {"Catching Fire", "Circe"}


def test_keeping_a_series_book_puts_the_next_one_on_the_wheel(tmp_path):
    lib = make_library(tmp_path)
    second = lib.add("Catching Fire (The Hunger Games, #2)")
    lib.add("Mockingjay (The Hunger Games, #3)")
    lib.keep(second["id"])
    [mockingjay] = lib.snapshot()["spinner"]
    assert mockingjay["on_wheel"] is True
    assert lib.pick()["title"] == "Mockingjay"


def test_putting_back_an_earlier_book_takes_the_wheel_spot(tmp_path):
    lib = make_library(tmp_path)
    first = lib.keep(lib.add("The Hunger Games (The Hunger Games, #1)")["id"])
    lib.add("Catching Fire (The Hunger Games, #2)")
    lib.put_back(first["id"])
    assert [(b["title"], b["on_wheel"]) for b in lib.snapshot()["spinner"]] == [
        ("The Hunger Games", True),
        ("Catching Fire", False),
    ]


def test_spin_again_ignores_books_waiting_in_a_series(tmp_path):
    lib = make_library(tmp_path)
    second = lib.add("Catching Fire (The Hunger Games, #2)")
    lib.add("Mockingjay (The Hunger Games, #3)")
    with pytest.raises(LibraryError, match="only book on the wheel"):
        lib.pick(exclude_id=second["id"])


def test_history_groups_a_series_where_its_latest_book_is(tmp_path):
    lib = make_library(tmp_path)
    for title in (  # each one is the next in its series when it's kept
        "The Hunger Games (The Hunger Games, #1)",
        "Circe",
        "Catching Fire (The Hunger Games, #2)",
        "Normal People",
    ):
        lib.keep(lib.add(title)["id"])
    assert [b["title"] for b in lib.snapshot()["history"]] == [
        "Normal People",
        "The Hunger Games",
        "Catching Fire",
        "Circe",
    ]
    assert all(b["on_wheel"] is False for b in lib.snapshot()["history"])


def test_history_keeps_its_most_recent_first_order_when_saved(tmp_path):
    lib = make_library(tmp_path)
    for title in ("Catching Fire (The Hunger Games, #2)", "Circe", "Mockingjay (The Hunger Games, #3)"):
        lib.keep(lib.add(title)["id"])
    # Shown grouped, but once the series is broken up the real order shows again.
    reopened = make_library(tmp_path)
    reopened.remove(next(b["id"] for b in reopened.snapshot()["history"] if b["title"] == "Mockingjay"))
    assert [b["title"] for b in reopened.snapshot()["history"]] == ["Circe", "Catching Fire"]


def test_series_names_are_matched_loosely_and_shown_the_same(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Catching Fire (The Hunger Games, #2)")
    lib.add("Mockingjay (Hunger Games #3)")
    assert shown(lib.snapshot()["spinner"]) == [
        ("Catching Fire", "The Hunger Games", "2", True),
        ("Mockingjay", "The Hunger Games", "3", False),
    ]


def test_series_numbers_with_novellas_omnibuses_and_several_series(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Book Three (Saga, #3)")
    lib.add("A Novella (Saga, #2.5)")
    lib.add("The Collection (Saga, #1-2)")
    lib.add("The Colour of Magic (Discworld, #1; Rincewind #1)")
    lib.add("The Light Fantastic (Discworld, #2; Rincewind #2)")
    assert shown(lib.snapshot()["spinner"]) == [
        ("The Collection", "Saga", "1-2", True),
        ("A Novella", "Saga", "2.5", False),
        ("Book Three", "Saga", "3", False),
        ("The Colour of Magic", "Discworld", "1", True),
        ("The Light Fantastic", "Discworld", "2", False),
    ]


def test_removing_the_next_book_in_a_series_puts_the_one_after_on_the_wheel(tmp_path):
    lib = make_library(tmp_path)
    second = lib.add("Catching Fire (The Hunger Games, #2)")
    lib.add("Mockingjay (The Hunger Games, #3)")
    lib.remove(second["id"])
    assert lib.pick()["title"] == "Mockingjay"


def test_imported_series_books_wait_their_turn(tmp_path):
    lib = make_library(tmp_path)
    lib.import_goodreads(
        "Title,Author,Exclusive Shelf\n"
        '"Mockingjay (The Hunger Games, #3)",Suzanne Collins,to-read\n'
        '"The Hunger Games (The Hunger Games, #1)",Suzanne Collins,read\n'
        '"Catching Fire (The Hunger Games, #2)",Suzanne Collins,to-read\n'
    )
    state = lib.snapshot()
    assert shown(state["spinner"]) == [
        ("Catching Fire", "The Hunger Games", "2", True),
        ("Mockingjay", "The Hunger Games", "3", False),
    ]
    assert shown(state["history"]) == [("The Hunger Games", "The Hunger Games", "1", False)]


def test_series_books_without_a_number_are_always_on_the_wheel(tmp_path):
    # Goodreads always numbers series, but a save file could hold one without.
    old = {
        "version": 1,
        "spinner": [
            {"title": "Book Two", "id": "two", "series": "Saga, #2"},
            {"title": "Book Three", "id": "three", "series": "Saga, #3"},
            {"title": "Side Story", "id": "side", "series": "Saga"},
        ],
        "history": [],
    }
    (tmp_path / "library.json").write_text(json.dumps(old))
    assert shown(make_library(tmp_path).snapshot()["spinner"]) == [
        ("Book Two", "Saga", "2", True),
        ("Book Three", "Saga", "3", False),
        ("Side Story", "Saga", "", True),
    ]


def test_snapshot_gives_each_series_a_sort_name(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Catching Fire (The Hunger Games, #2)")
    lib.add("Mockingjay (Hunger Games #3)")
    lib.add("Circe")
    assert [b["series_sort"] for b in lib.snapshot()["spinner"]] == ["hunger games", "hunger games", ""]


# ----- blurbs --------------------------------------------------------------------


def fake_books(**query):
    if query["title"].startswith("Offline"):
        raise covers.CoverLookupFailed("no network")
    return covers.Found(
        cover_url=f"https://example.test/{query['title']}.jpg",
        blurb=f"All about {query['title']}.",
    )


def test_blurbs_are_fetched_with_covers_and_saved(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_books)
    lib.add("Circe")
    lib.add("Offline book")
    lib.fetch_covers()
    wait_for_covers(lib)
    saved = {b["title"]: (b["cover_url"], b["blurb"]) for b in make_library(tmp_path).snapshot()["spinner"]}
    assert saved == {
        "Circe": ("https://example.test/Circe.jpg", "All about Circe."),
        "Offline book": (None, None),
    }


def test_new_books_have_no_blurb_until_looked_up(tmp_path):
    lib = make_library(tmp_path)
    assert lib.add("Circe")["blurb"] is None


def test_picked_book_carries_its_blurb(tmp_path):
    lib = make_library(tmp_path, cover_finder=fake_books)
    lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    assert lib.pick()["blurb"] == "All about Circe."


def test_a_finder_with_only_covers_leaves_blurbs_empty(tmp_path):
    calls = []
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q) or "https://example.test/c.jpg")
    lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    assert lib.snapshot()["spinner"][0]["blurb"] == ""
    assert lib.cover_progress()["not_looked_up"] == 0
    lib.fetch_covers()
    wait_for_covers(lib)
    assert len(calls) == 1


def test_old_books_get_a_blurb_keep_their_cover_and_fill_in_a_missing_one(tmp_path):
    # A save file from before blurbs: covers looked up, no "blurb" key.
    old = {
        "version": 1,
        "spinner": [
            {"title": "Circe", "id": "circe", "cover_url": "https://example.test/old-circe.jpg"},
            {"title": "No cover", "id": "none", "cover_url": ""},
        ],
        "history": [{"title": "Beloved", "id": "beloved", "cover_url": "https://example.test/old-beloved.jpg"}],
    }
    (tmp_path / "library.json").write_text(json.dumps(old))
    lib = make_library(tmp_path, cover_finder=fake_books)
    assert lib.cover_progress()["not_looked_up"] == 3
    lib.fetch_covers()
    progress = wait_for_covers(lib)
    assert {b["title"]: b["outcome"] for b in progress["finished"]} == {
        "Circe": "found",
        "No cover": "found",
        "Beloved": "found",
    }
    state = make_library(tmp_path).snapshot()
    books = {b["title"]: (b["cover_url"], b["blurb"]) for b in state["spinner"] + state["history"]}
    assert books == {
        "Circe": ("https://example.test/old-circe.jpg", "All about Circe."),
        "No cover": ("https://example.test/No cover.jpg", "All about No cover."),
        "Beloved": ("https://example.test/old-beloved.jpg", "All about Beloved."),
    }


def test_checking_again_for_a_cover_keeps_the_blurb_already_found(tmp_path):
    blurbs = iter(["The first blurb.", "A different blurb."])
    covers_found = iter(["", "https://example.test/late.jpg"])
    lib = make_library(tmp_path, cover_finder=lambda **q: covers.Found(next(covers_found), next(blurbs)))
    lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.fetch_covers(recheck_missing=True)
    wait_for_covers(lib)
    [saved] = make_library(tmp_path).snapshot()["spinner"]
    assert (saved["cover_url"], saved["blurb"]) == ("https://example.test/late.jpg", "The first blurb.")


def test_books_with_a_removed_cover_dont_get_a_blurb(tmp_path):
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return fake_books(**query)

    old = {
        "version": 1,
        "spinner": [{"title": "Wrong book", "id": "wrong", "cover_url": "", "cover_removed": True}],
        "history": [],
    }
    (tmp_path / "library.json").write_text(json.dumps(old))
    lib = make_library(tmp_path, cover_finder=finder)
    assert lib.cover_progress()["not_looked_up"] == 0
    lib.fetch_covers()
    wait_for_covers(lib)
    assert calls == []
    assert lib.snapshot()["spinner"][0]["blurb"] is None


def test_fetching_one_book_again_looks_up_its_blurb_again(tmp_path):
    blurbs = iter(["The wrong blurb.", "The right blurb."])
    lib = make_library(
        tmp_path, cover_finder=lambda **q: covers.Found("https://example.test/c.jpg", next(blurbs))
    )
    book = lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(book["id"])
    lib.fetch_covers(book["id"])
    wait_for_covers(lib)
    [saved] = make_library(tmp_path).snapshot()["spinner"]
    assert (saved["cover_url"], saved["blurb"]) == ("https://example.test/c.jpg", "The right blurb.")


def test_removing_a_cover_mid_lookup_still_saves_the_blurb(tmp_path):
    release = threading.Event()

    def held(**query):
        release.wait(5)
        return fake_books(**query)

    lib = make_library(tmp_path, cover_finder=held)
    book = lib.add("Circe")
    lib.fetch_covers()
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 1)
    lib.remove_cover(book["id"])
    release.set()
    wait_for_covers(lib)
    [saved] = lib.snapshot()["spinner"]
    assert (saved["cover_url"], saved["cover_removed"], saved["blurb"]) == ("", True, "All about Circe.")


# ----- covers and blurbs independently -------------------------------------------------


def status(book):
    return book["cover_status"], book["blurb_status"]


def test_each_book_says_whether_it_has_a_cover_and_blurb(tmp_path):
    online = {
        "Both": covers.Found("https://example.test/both.jpg", "A blurb."),
        "Cover only": covers.Found("https://example.test/cover.jpg", ""),
        "Blurb only": covers.Found("", "Just a blurb."),
        "Neither": covers.Found(),
        "Removed": covers.Found("https://example.test/wrong.jpg", ""),
    }
    lib = make_library(tmp_path, cover_finder=lambda **q: online[q["title"]])
    ids = {title: lib.add(title)["id"] for title in online}
    assert {status(b) for b in lib.snapshot()["spinner"]} == {("not_looked_up", "not_looked_up")}
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(ids["Removed"])
    lib.add("Not looked up")
    assert {b["title"]: status(b) for b in lib.snapshot()["spinner"]} == {
        "Both": ("found", "found"),
        "Cover only": ("found", "none"),
        "Blurb only": ("none", "found"),
        "Neither": ("none", "none"),
        "Removed": ("removed", "none"),
        "Not looked up": ("not_looked_up", "not_looked_up"),
    }


def test_statuses_are_not_saved(tmp_path):
    lib = make_library(tmp_path)
    lib.add("Circe")
    saved = json.loads((tmp_path / "library.json").read_text())["spinner"][0]
    assert "cover_status" not in saved and "blurb_status" not in saved


def test_a_blurb_is_kept_when_there_is_no_cover_and_vice_versa(tmp_path):
    online = {"Blurb only": covers.Found("", "Just a blurb."), "Cover only": covers.Found("https://example.test/c.jpg")}
    lib = make_library(tmp_path, cover_finder=lambda **q: online[q["title"]])
    for title in online:
        lib.add(title)
    lib.fetch_covers()
    wait_for_covers(lib)
    saved = {b["title"]: (b["cover_url"], b["blurb"]) for b in make_library(tmp_path).snapshot()["spinner"]}
    assert saved == {"Blurb only": ("", "Just a blurb."), "Cover only": ("https://example.test/c.jpg", "")}
    assert lib.cover_progress()["not_looked_up"] == 0


def test_cover_progress_says_how_each_book_stands(tmp_path):
    lib = make_library(tmp_path, cover_finder=lambda **q: covers.Found("", "A blurb."))
    lib.add("Circe")
    lib.fetch_covers()
    [finished] = wait_for_covers(lib)["finished"]
    assert (finished["outcome"], status(finished)) == ("none", ("none", "found"))


def test_recheck_blurbs_asks_again_about_books_with_no_blurb_and_keeps_the_cover(tmp_path):
    online = {
        "Late blurb": covers.Found("https://example.test/late.jpg", ""),
        "Has a blurb": covers.Found("https://example.test/has.jpg", "Already here."),
        "Still nothing": covers.Found("https://example.test/still.jpg", ""),
    }
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return online[query["title"]]

    lib = make_library(tmp_path, cover_finder=finder)
    for title in online:
        lib.add(title)
    lib.fetch_covers()
    wait_for_covers(lib)
    online["Late blurb"] = covers.Found("https://example.test/a-different-cover.jpg", "Added since.")
    calls.clear()
    lib.fetch_covers(recheck_blurbs=True)
    wait_for_covers(lib)
    assert sorted(calls) == ["Late blurb", "Still nothing"]
    saved = {b["title"]: (b["cover_url"], b["blurb"]) for b in make_library(tmp_path).snapshot()["spinner"]}
    assert saved == {
        "Late blurb": ("https://example.test/late.jpg", "Added since."),
        "Has a blurb": ("https://example.test/has.jpg", "Already here."),
        "Still nothing": ("https://example.test/still.jpg", ""),
    }


def test_recheck_blurbs_leaves_removed_covers_alone(tmp_path):
    calls = []
    lib = make_library(tmp_path, cover_finder=lambda **q: calls.append(q["title"]) or "https://example.test/c.jpg")
    removed = lib.add("Removed one")
    lib.add("No blurb")
    lib.fetch_covers()
    wait_for_covers(lib)
    lib.remove_cover(removed["id"])
    calls.clear()
    lib.fetch_covers(recheck_blurbs=True)
    wait_for_covers(lib)
    assert calls == ["No blurb"]
    assert {b["title"]: b["blurb_status"] for b in lib.snapshot()["spinner"]} == {
        "Removed one": "none",
        "No blurb": "none",
    }


def test_each_recheck_only_asks_about_what_is_missing(tmp_path):
    online = {
        "Has no cover": covers.Found("", "A blurb."),
        "Has no blurb": covers.Found("https://example.test/c.jpg", ""),
        "Has both": covers.Found("https://example.test/both.jpg", "A blurb."),
    }
    calls = []

    def finder(**query):
        calls.append(query["title"])
        return online[query["title"]]

    lib = make_library(tmp_path, cover_finder=finder)
    for title in online:
        lib.add(title)
    lib.fetch_covers()
    wait_for_covers(lib)
    for flags, asked in (
        (dict(recheck_missing=True), ["Has no cover"]),
        (dict(recheck_blurbs=True), ["Has no blurb"]),
        (dict(recheck_missing=True, recheck_blurbs=True), ["Has no blurb", "Has no cover"]),
    ):
        calls.clear()
        lib.fetch_covers(**flags)
        wait_for_covers(lib)
        assert sorted(calls) == asked, flags


def test_stopping_a_blurb_recheck_leaves_the_rest_to_look_up(tmp_path):
    release = threading.Event()
    lib = make_library(tmp_path, cover_finder=held_finder(release, url="https://example.test/c.jpg"))
    for n in range(6):
        lib.add(f"Book {n}")
    release.set()
    lib.fetch_covers()
    wait_for_covers(lib)
    release.clear()
    lib.fetch_covers(recheck_blurbs=True)
    wait_for_covers(lib, until=lambda p: len(p["working"]) == 3)
    lib.stop_fetching_covers()
    release.set()
    progress = wait_for_covers(lib)
    assert progress["not_looked_up"] == 3
    assert sorted(b["blurb_status"] for b in lib.snapshot()["spinner"]) == ["none"] * 3 + ["not_looked_up"] * 3
