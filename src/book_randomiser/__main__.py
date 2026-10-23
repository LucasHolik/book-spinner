"""Launch Book Randomiser:  python -m book_randomiser"""

from __future__ import annotations

import os
from pathlib import Path

import webview

from .api import Api
from .library import Library

DATA_FILE = Path.home() / "Library" / "Application Support" / "Book Randomiser" / "library.json"
UI_DIR = Path(__file__).parent / "ui"


def main() -> None:
    data_file = Path(os.environ.get("BOOK_RANDOMISER_DATA", DATA_FILE))
    library = Library(data_file)
    api = Api(library)
    window = webview.create_window(
        "Book Randomiser",
        url=str(UI_DIR / "index.html"),
        js_api=api,
        width=1180,
        height=780,
        min_size=(900, 620),
        background_color="#FBF6EE",
    )
    api.attach(window)
    webview.start(debug=bool(os.environ.get("BOOK_RANDOMISER_DEBUG")))
    # The window has closed. Python won't exit until every call from the page
    # has returned, so tell any cover lookups still waiting to give up.
    library.close()


if __name__ == "__main__":
    main()
