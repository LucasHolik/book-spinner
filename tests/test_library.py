import json
import random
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
    assert (summary.added, summary.marked_read, summary.already_known, summary.other_shelves) == (3, 1, 0, 1)
    state = lib.snapshot()
    assert titles(state["spinner"]) == ["Circe", "Fahrenheit 451", "Normal People"]
    [read] = state["history"]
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
    assert titles(state["history"]) == ["The Hunger Games"]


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
    assert state["history"] == []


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
