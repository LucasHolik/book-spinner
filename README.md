# Book Randomiser

A little Mac app for choosing what to read next: put your to-read list on a
wheel, spin it, and read whatever it lands on.

- **Add books** by typing a title (and optionally an author).
- **Import from Goodreads**: "Want to read" books go on the wheel, and books
  marked **Read** or **Currently reading** go straight to *Already picked*, so
  they never come up.
  Import again whenever you like: books already in the app are skipped.
- **Spin the wheel** to pick a book. Only when you click **Yay, I'll read it!**
  does it move to *Already picked*, so it can't come up again and later imports
  won't put it back either.
- Not feeling it? **Spin again** picks a different book, and **Not now** just
  closes the card. Either way the book stays on the wheel. To undo a pick, use
  ↩︎ in the *Already picked* list.
- **Click any book** in either list to see its cover and blurb.
- **Book information** opens a window where **Fetch book information** looks up
  covers and blurbs on [Open Library](https://openlibrary.org) for every book
  that hasn't been checked yet. A book keeps whichever it gets, so a missing
  cover never costs it its blurb (or the other way round). **Your books** shows
  how many have a cover and blurb, only a cover, only a blurb, or neither, and
  lists them. To stay within Open Library's limits it asks about one thing a
  second (a few per book), so a big library takes a while; if Open Library is
  busy it tries again before giving up, and books it couldn't reach are picked
  up by the next fetch. The window shows what's being fetched, what's queued
  and how each one went, and **Stop fetching** drops the rest of the queue. **Check again
  for the N missing a cover or blurb** asks Open Library again about books it
  had nothing for, in case it has been added since. To take a wrong cover off a
  book, hover over it in the list and click 🖼 twice: it moves to **Manually
  removed covers** in that window, and stays off until you click **Fetch again**.

## Getting your Goodreads list

1. On goodreads.com go to **My Books**.
2. In the left-hand column under **Tools**, click **Import and export**.
3. Click **Export Library**, wait a moment, then download the `.csv` file.
4. In Book Randomiser click **Import from Goodreads** and choose that file
   (or drag the file onto the window).

## Install / update

Needs [conda](https://docs.conda.io/en/latest/miniconda.html). From this folder:

```bash
./scripts/install.sh
```

This creates the `book-randomiser` conda env, installs the app into it, and
builds **Book Randomiser.app** in `~/Applications` (Finder → your home folder →
Applications). Drag it to the Dock to keep it handy. Run the script again after
changing the code.

If Book Randomiser is already installed (this version or an older one), the
script lists every copy it finds and asks before overwriting. Add `--yes` to
skip the question.

The book list is saved in
`~/Library/Application Support/Book Randomiser/library.json`.

## Development

```bash
conda activate book-randomiser
pip install -e .
python -m book_randomiser           # BOOK_RANDOMISER_DEBUG=1 for web inspector
pytest
```

| File | Role |
| --- | --- |
| `src/book_randomiser/library.py` | All the logic: storage, duplicate matching, Goodreads import rules, picking, covers |
| `src/book_randomiser/goodreads.py` | Reads the Goodreads export CSV |
| `src/book_randomiser/covers.py` | Open Library cover lookup |
| `src/book_randomiser/api.py` | Thin bridge the UI calls (`window.pywebview.api`) |
| `src/book_randomiser/ui/` | The window: `wheel.js` (the wheel) and `app.js` (everything else) |

Set `BOOK_RANDOMISER_DATA=/some/file.json` to run against a throwaway library.
