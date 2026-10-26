# Architecture

Book Randomiser is a single-user Mac desktop app. A Python process owns all
data and logic; a web page rendered by [pywebview](https://pywebview.flowrl.com)
is the window. The two talk through pywebview's JS bridge
(`window.pywebview.api`).

```
┌──────────────── ui/ (HTML/CSS/JS in a pywebview window) ───────────────┐
│  app.js  — state, rendering, dialogs, import, book info queue, toasts  │
│  wheel.js — the canvas wheel (createWheel)                             │
└───────────────────────────────┬────────────────────────────────────────┘
                                │ window.pywebview.api.<method>()
                                ▼
                 api.py — Api: thin bridge, one reply shape
                                │
                                ▼
          library.py — Library: all rules, state and storage
                 │                         │
                 ▼                         ▼
     goodreads.py — parse CSV    covers.py — Open Library cover + blurb
                 │
                 ▼
  ~/Library/Application Support/Book Randomiser/library.json
```

Dependencies only point downwards. `library.py` knows nothing about the UI or
pywebview; `goodreads.py` and `covers.py` know nothing about `Library`.

## Layout

```
src/book_randomiser/
  __main__.py    entry point: builds Library + Api, opens the window
  api.py         Api class exposed to JS
  library.py     Library, Book, ImportSummary, LibraryError, matching rules
  goodreads.py   Goodreads export CSV → GoodreadsRecord list
  covers.py      title/author/ISBN → Open Library cover URL and blurb
  ui/
    index.html   markup for the main layout and dialogs
    style.css    all styling
    wheel.js     createWheel(): drawing, spin animation, tick sound
    app.js       everything else on the page
tests/
  test_library.py                     tests for Library (and through it, goodreads)
  test_covers.py                      tests for covers (network faked)
  test_api.py                         tests for Api's reply shapes
  fixtures/goodreads_library_export.csv
scripts/
  install.sh     creates the conda env, installs the package, builds the .app
  make_icon.py   draws the app icon (Pillow) and writes AppIcon.icns
pyproject.toml   package metadata, entry point, pytest config
environment.yml  conda env (python, pywebview, pillow, pytest)
```

## Modules

### `library.py` — the core

`Library(path, rng=None, cover_finder=covers.find_book)` holds two
shelves of `Book`s:

- **spinner**: books for the wheel. Only the next book of each series is
  actually on it (see **Series** below); the rest wait their turn.
- **history**: "Already picked", most recent first. Each book carries a
  `reason` (`"picked"`, `"read-on-goodreads"` or `"reading-on-goodreads"`)
  and `picked_on` date.

Public interface (all methods are thread-safe and save immediately):

| Method | Does |
| --- | --- |
| `snapshot()` | `{"spinner": [...], "history": [...]}` as plain dicts, series gathered together (see **Series**). Each book dict adds UI keys that aren't saved: `sort_title`, `search_text`, `series_name`, `series_number`, `series_sort`, `on_wheel`, `cover_status` and `blurb_status` (see **Blurbs**) |
| `add(title, author="")` | adds to spinner; raises `DuplicateBook` if already on either shelf |
| `import_goodreads(csv_text)` | applies shelf rules, returns `ImportSummary` counts |
| `pick(exclude_id=None)` | random book from the wheel (spinner books with `on_wheel`); changes nothing |
| `keep(book_id)` | moves a book from spinner to top of history |
| `put_back(book_id)` | moves a book from history back to spinner |
| `remove(book_id)` | deletes from either shelf |
| `cover(book_id)` | cover URL (`""` if none), looked up now if needed and cached |
| `fetch_covers(book_id=None, recheck_missing=False, recheck_blurbs=False)` | no id: queues every book whose cover or blurb hasn't been looked up (wheel first; books with a removed cover skipped) and starts fetching in the background. `recheck_missing` also re-queues books that had no cover, and `recheck_blurbs` books that had no blurb, in case one's been added online; what a book already has is kept. With an id: looks that one book's cover and blurb up again at the front of the queue (how removed covers come back). Returns progress |
| `stop_fetching_covers()` | drops the rest of the queue; lookups under way finish; returns progress |
| `cover_progress()` | `{"running", "stopping", "queued", "working", "finished", "removed", "not_looked_up", "no_cover"}` |
| `remove_cover(book_id)` | takes the cover off (`cover_url = ""`, `cover_removed = True`); only `fetch_covers(book_id)` brings it back |

Hidden inside:

- **Series**: a book's `series` is stored as Goodreads writes it
  (`"The Hunger Games, #1"`, `"Discworld, #1; Rincewind #1"`);
  `goodreads.series_position` splits it into name and number (first series
  only). Series are matched by normalised name (`_series_key`). On the
  spinner, the lowest-numbered book of each series is `on_wheel`; the others
  wait (`_wheel`), so keeping or removing it promotes the next, and putting an
  earlier one back demotes it. Unnumbered books are always on the wheel. In
  `snapshot()` each list is reordered for display (`_in_series_order`): a
  series' books sit together, in number order, at the place of the first of
  them (earliest added / most recently picked). Every book in a series shows
  the same `series_name`; `series_sort` is that name folded like `sort_title`,
  so the UI can sort a whole series by it. The save file keeps the real order.
- **Duplicate matching** (`_same_book`): same Goodreads id / ISBN13 / ISBN, or a
  loose title + author match (case, accents, `&`/`and`, leading articles,
  subtitles, partial author names).
- **Goodreads import rules**: `to-read` → spinner (unless already known);
  `read` and `currently-reading` → history (moved off the spinner if there;
  a currently-reading book is relabelled read once a later import says so);
  custom shelves ignored.
  Known books get missing details filled in (`_fill_gaps`).
- **Sort & search keys** (`_for_ui`): `sort_title` is the title folded like
  duplicate matching (`_norm`: case, accents, punctuation, leading article
  dropped), so plain string comparison sorts A–Z. `search_text` is title,
  author and series folded the same way but keeping articles (`_fold`).
- **Storage**: JSON with `"version": 1`, written atomically (temp file +
  `os.replace`). A corrupt file is moved to `library.damaged.json` rather than
  overwritten. `Book.from_dict` ignores unknown keys.
- **Cover caching**: `cover_url` is `None` (not looked up), `""` (no cover) or
  a URL. `cover_removed` marks a cover the user took off (its `cover_url` is
  `""`); it's listed in `progress["removed"]` and full fetches (rechecks
  included) skip it. A recheck sets no-cover books back to `None` as it queues
  them, so a stopped recheck leaves them as "not looked up". Network
  failures aren't cached so they're retried by the next fetch. Lookups run
  outside the lock.
- **Blurbs** ride along with covers: one `cover_finder` call returns a
  `covers.Found(cover_url, blurb)` (a finder may return just a URL string,
  which means no blurb). `blurb` is `None` (not looked up), `""` (none) or
  plain text with paragraphs split by blank lines; it's in every book dict, so
  the result card gets it from `pick`. Cover and blurb are independent: a
  lookup keeps whichever it finds. A book is looked up while its cover
  *or* blurb is `None`, except that a removed cover (likely the wrong book)
  holds its blurb back too. A lookup only fills in what's missing: an existing
  cover is kept, a no-cover book takes a newly found one, a cover removed
  mid-lookup stays removed. Save files from before blurbs load with `blurb =
  None`, so the next full fetch adds them. Book dicts (and progress entries)
  carry `cover_status` (`"found"`, `"none"`, `"removed"`, `"not_looked_up"`)
  and `blurb_status` (`"found"`, `"none"`, `"not_looked_up"`) so the UI
  never interprets `None` vs `""` itself.
- **Cover queue** (`_CoverJob`): `fetch_covers` starts up to `COVER_WORKERS`
  (3) daemon threads that pull book ids off a queue. Each finished book is
  recorded with an outcome (`"found"`, `"none"`, `"failed"`) until the next
  full fetch starts (a single-book re-fetch replaces just that book's entry). Books removed, or fully looked up, while queued are skipped; a
  cover removed mid-lookup stays removed. Progress entries are plain dicts
  `{"id", "title", "author", "cover_url", "cover_removed", "cover_status",
  "blurb_status"}` (+ `"outcome"`, which is about the cover: found, none or
  failed), read live so removals show up. `close()` empties the queue and cancels
  in-flight lookups.

Errors meant for the user are `LibraryError` (and subclass `DuplicateBook`)
with a message ready to display.

### `goodreads.py` — import format

`parse(csv_text) -> list[GoodreadsRecord]` reads a Goodreads "Export Library"
CSV. Handles the BOM, `="…"` ISBN quoting, `Title (Series, #1)` splitting
(`split_series`, also used by `Library.add`) and `YYYY/MM/DD` dates.
`series_position(series)` turns `"Name, #2.5"` into `("Name", "2.5", 2.5)`
for `Library`'s series rules. Raises
`NotAGoodreadsExport` for any other CSV.

### `covers.py` — cover and blurb lookup

`find_book(title, author, isbn, isbn13) -> Found(cover_url, blurb)` is what
`Library` uses. Cover and blurb are found separately, because Open Library
often has one but not the other, or keeps them on different records of the
same book. It gathers candidate works, best first: the title/author search's
top match, the work the ISBN belongs to (an ISBN search), then other search
results with the same main title (so "Summary of X" never counts). The blurb
is the first `description` among the first 3 candidates; the cover is the
ISBN cover if there is one, else the first candidate with a cover. The blurb is cleaned to plain
text: markdown emphasis and links removed, reference links dropped, and
everything from a `----------` line (Open Library's "Also contained in" lists)
cut off. `find_cover_url(...) -> str` is the cover-only lookup: ISBN covers
first, then the search. The ISBN endpoint is rate-limited, so trouble there
falls through to the search rather than failing. Missing covers or blurbs are
`""`; both functions raise `CoverLookupFailed` on network trouble (any
`OSError`, `http.client` error or non-404 HTTP error, including dropped
connections) once out of tries. Each lookup runs on a daemon thread that
`cancel_pending()` can abandon, and a semaphore limits them to 3 at once.
Every request goes through `_fetch`, which keeps within Open Library's rate
limits across all threads: a `_Pacer` starts requests to openlibrary.org at
least 1.1 s apart (its limit is 1 a second without a contact email in the
User-Agent), and a second, separate one starts by-ISBN cover checks 3.1 s
apart (100 per 5 minutes; covers by id aren't limited). Dropped connections,
timeouts and 429/500/502/503/504 are tried twice more, after 3 s then 8 s, or
the server's `Retry-After` (seconds, up to 30). A 404 means "doesn't exist" and
isn't asked again; other HTTP errors, and being offline (the host name can't be
looked up), fail straight away. ISBN cover checks aren't tried again, since
trouble there falls through to the search. The timeout is 15 s. Pacing and
back-off pauses wait on the closing flag, so `cancel_pending()` ends them at
once.

### `api.py` — the bridge

`Api` wraps a `Library`. Every method (except `cover_progress`) is decorated
with `_reply`, which returns either `{"ok": True, "state": <snapshot>, ...extra}`
or `{"ok": False, "error": "<message>"}` for a `LibraryError`. The cover methods
add `"progress"` (or `"book"` for `remove_cover`). `cover_progress` replies
`{"ok": True, "progress": …}` without the state, because the UI polls it twice
a second while covers are fetching. The only non-forwarding logic is the native
file dialog in `choose_goodreads_file`.

### `__main__.py` — wiring

Chooses the data file (`BOOK_RANDOMISER_DATA` overrides the default), builds
`Library` → `Api`, creates the pywebview window and starts it
(`BOOK_RANDOMISER_DEBUG` enables the web inspector).

### `ui/` — the window

- `wheel.js`: `createWheel(canvas, { onTick })` returns `setBooks(books)`,
  `spinTo(bookId)` (a promise), `bookUnderPointer()` and `isSpinning()`.
- `app.js`: all page behaviour. `call(method, ...args)` is the single path to
  Python: it shows errors as toasts and feeds `res.state` into `setState`,
  which re-renders everything. The wheel gets only the `on_wheel` spinner
  books. The UI keeps no state of its own beyond view concerns (tab, search,
  sort per tab, collapsed series, open dialog, cover cache, latest cover
  progress). Search folds the query the same way and matches each word inside
  `search_text`. The lists show each run of books sharing a `series_name`
  (already next to each other, in order, from Python) as a collapsible group
  when it has two or more; waiting books are dimmed and say which number
  they're waiting for. The wheel tab sorts A–Z by default and has one sort
  button (A–Z ↔ Z–A); Already picked also has a date button (by `picked_on`,
  undated books always last). Clicking the active button reverses it. A
  series group sorts as one item (by `series_sort`, or by its newest date,
  oldest when reversed) and keeps reading order inside.

## Main flows

- **Start**: `pywebviewready` → `call("state")` → render.
- **Spin**: `pick(exclude_id)` → `wheel.spinTo(id)` → result card (cover,
  title, series, author, and the blurb in a scrolling box if there is one).
  "Yay" calls `keep`; "spin again" calls `pick` excluding the current book;
  "Not now" just closes the card.
- **Add**: the top-bar **Add a book** button (or the empty wheel's) opens the
  add dialog → `add(title, author)`. The dialog stays open, cleared, for the
  next book.
- **Import**: native file dialog (`choose_goodreads_file`) or drag-and-drop
  (`import_goodreads_text`) → `Library.import_goodreads` → summary dialog.
- **Book information** (covers and blurbs): the top-bar **Book information**
  button opens its dialog and refreshes `cover_progress`; nothing is fetched
  until **Fetch book information** inside it → `fetch_covers()`; **Check
  again for the N missing a cover or blurb** → `fetch_covers(null, true,
  true)`. **Your books** groups every book by `cover_status`/`blurb_status`
  (cover and blurb, cover only, blurb only, neither, not checked yet); clicking
  a group lists its books. While `progress.running`, the UI polls
  `cover_progress` every 500 ms, renders the queue, and paints covers (and
  updates the statuses) from `finished` as they land; when the run ends it
  calls `state` once to sync.
  Each list is rebuilt only when its contents change, so buttons in it stay
  clickable. **Stop fetching** → `stop_fetching_covers`. The 🖼 button on a
  book row (two clicks) → `remove_cover`; the book then appears under
  **Manually removed covers**, whose **Fetch again** → `fetch_covers(id)`. On
  start the UI checks `cover_progress` so a run survives a page reload.
- **Book popup**: clicking a book in either list (or in a Book information
  group) opens a card with its cover (left out if it has none), title, series,
  author and blurb, or a line saying the blurb hasn't been fetched yet or
  Open Library has none. During a fetch it calls `state` first, since blurbs
  only reach the page with the state.

## Tests

`pytest` (configured in `pyproject.toml`) runs `tests/`. Tests build a
`Library` on `tmp_path` with a seeded `random.Random` and a fake
`cover_finder`, so they never touch the network or the real library. Cover
queue tests use a finder that blocks on a `threading.Event` to hold lookups
in flight, and poll `cover_progress()` until the run settles. `test_covers.py`
fakes `_search`/`_exists`/`urlopen`, and an autouse fixture swaps in pacers
with no interval and zero back-off pauses (tests that check pacing set small
intervals of their own). The UI has no direct tests.

## Build & install

`scripts/install.sh` creates/updates the `book-randomiser` conda env, `pip
install`s the package, and assembles `~/Applications/Book Randomiser.app` by
hand: a launcher script plus a symlink to the env's Python (so macOS shows the
app's name and icon rather than "Python"), an `Info.plist`, and an icon from
`make_icon.py`. Before changing anything it looks for existing copies
(by bundle id `local.book-randomiser` via Spotlight, plus `~/Applications` and
`/Applications`), lists them with their versions, and asks before overwriting
unless run with `--yes`. The bundle version comes from `pyproject.toml`.
