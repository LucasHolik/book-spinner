# CLAUDE.md

Guidance for working on Book Randomiser. Read [ARCHITECTURE.md](ARCHITECTURE.md)
first for how the code fits together.

## Design philosophy

### Deep modules: simple interfaces, complex insides

Every module should hide a lot of complexity behind a small, obvious interface.
The caller should be able to use a module from its docstring alone, without
knowing how it works.

The existing code is the model to follow:

- `Library` exposes a handful of verbs (`add`, `import_goodreads`, `pick`,
  `keep`, `put_back`, `remove`, `cover`, `snapshot`) and hides storage, atomic
  saves, locking, duplicate matching, Goodreads shelf rules and cover caching.
- `goodreads.parse()` is one function that knows every quirk of the export
  file (BOMs, `="…"` ISBNs, series in titles, date formats).
- `createWheel()` exposes `setBooks`, `spinTo` and `bookUnderPointer`, and keeps
  drawing, easing, label fitting and the tick sound internal.
- `api.py` is deliberately *thin*: it translates, it never decides.

When writing or changing code:

- **Put the logic where it belongs, then hide it.** New rules about books go
  inside `Library` (or a helper module it uses), not in `api.py` or the UI.
- **Keep interfaces small.** Prefer one method that does the whole job over
  several the caller must call in the right order. Don't leak internals
  (`Book` objects, file paths, lock handling) through the public surface:
  `Library` returns plain dicts and dataclass summaries.
- **Pull complexity down.** If the caller would have to handle an edge case,
  handle it inside the module instead. Errors meant for the user are raised as
  `LibraryError` with a ready-to-show message.
- **Document the interface at the top of the module**, as `library.py` and
  `wheel.js` do. If that summary gets long, the interface is too big.
- Avoid shallow pass-through layers and tiny classes that add names without
  hiding anything.

### Build for expandability

Assume features will be added later (new import sources, new ways to pick,
new book fields, new UI panels). Make that easy without building it now:

- **Inject dependencies at the seams.** `Library` takes `rng` and
  `cover_finder` so behaviour can be swapped and tested. New external
  dependencies (network, clock, file dialogs) should be injectable the same way.
- **Keep one response shape.** Every `Api` method goes through `_reply` and
  returns `{"ok": True, "state": …}` or `{"ok": False, "error": …}`. New
  methods must too, so the UI never needs special cases.
- **Isolate each external format or service in its own module** (as
  `goodreads.py` and `covers.py` are), producing plain records the core
  understands. A new source (StoryGraph, a different cover API) should be a new
  module, not new branches inside `Library`.
- **Keep stored data forward-compatible.** The save file is versioned
  (`"version": 1`) and `Book.from_dict` ignores unknown keys. New `Book` fields
  need defaults so old save files still load; bump the version and migrate in
  `_load` if a change isn't backwards-compatible. Never lose the user's list.
- Don't add speculative features, config flags or abstractions for needs that
  don't exist yet. Expandability comes from clean seams, not extra code.

## Testing

- **Everything gets tests.** Every new feature, behaviour change and bug fix
  comes with tests in `tests/`, written against the module's public interface
  (not its private helpers), so internals can change freely.
- **Never edit existing tests.** They record behaviour that has been agreed.
  Add new tests alongside them instead. If a change seems to require
  modifying or deleting an existing test, stop and ask the user first: it
  means the change breaks agreed behaviour.
- Bug fixes start with a new test that fails before the fix.
- Tests must not touch the network or the real library file: use `tmp_path`,
  a seeded `random.Random`, and a fake `cover_finder` (see `make_library` in
  `tests/test_library.py`). Shared sample data lives in `tests/fixtures/`.
- One test file per module (`tests/test_<module>.py`).
- Keep UI JavaScript thin so the logic that matters lives in tested Python.
  If non-trivial logic has to live in JS, it needs tests too; ask the user
  before adding a JS test setup.
- Run the whole suite before finishing: `pytest`.

## Keep ARCHITECTURE.md up to date

[ARCHITECTURE.md](ARCHITECTURE.md) describes the structure of the codebase.
Whenever a change adds, removes, renames or changes the responsibility of a
module, a public interface, the API response shape, the save-file format or
the data flow, update ARCHITECTURE.md in the same change.

## Commands

```bash
conda activate book-randomiser
pip install -e .
pytest                                   # run the tests
python -m book_randomiser                # run the app
BOOK_RANDOMISER_DEBUG=1 python -m book_randomiser          # with web inspector
BOOK_RANDOMISER_DATA=/tmp/test.json python -m book_randomiser  # throwaway library
./scripts/install.sh                     # rebuild ~/Applications/Book Randomiser.app
```

## Conventions

- Python 3.11+, `from __future__ import annotations`, type hints on public
  functions, dataclasses for records.
- User-facing text uses British spelling and a friendly tone (this is a
  personal app); messages are written to be shown as-is.
- The UI is plain HTML/CSS/JS with no build step or framework. Keep it that way
  unless the user asks otherwise.
