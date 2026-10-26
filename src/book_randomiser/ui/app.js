"use strict";

const $ = (sel) => document.querySelector(sel);

const ui = {
  state: { spinner: [], history: [] },
  tab: "spinner",
  query: "",
  // Per tab: "date" (when picked; history only) or "title", and "asc" or "desc".
  sort: { spinner: { by: "title", dir: "asc" }, history: { by: "date", dir: "desc" } },
  collapsed: new Set(), // series groups closed by hand, as "tab:series name"
  current: null, // book shown in the result card
  covers: new Map(), // id -> url ("" = none); mirrors cover_url, patched while fetching
  coverJob: null, // latest cover_progress from Python
  coverStopAsked: false,
  infoKind: null, // which group of books the Book information dialog lists, if any
};

const wheel = createWheel($("#wheel"), {
  onTick(book) {
    $("#ticker").textContent = book ? book.title : " ";
    const p = $("#pointer");
    p.classList.remove("wiggle");
    void p.offsetWidth; // restart the animation
    p.classList.add("wiggle");
  },
});

// ----- talking to Python ------------------------------------------------------

async function call(method, ...args) {
  let res;
  try {
    res = await window.pywebview.api[method](...args);
  } catch (err) {
    toast("Something went wrong: " + err, "error");
    return null;
  }
  if (!res.ok) {
    toast(res.error, "error");
    return null;
  }
  if (res.state) setState(res.state);
  return res;
}

function setState(state) {
  ui.state = state;
  ui.covers.clear();
  for (const b of [...state.spinner, ...state.history]) {
    if (b.cover_url !== null) ui.covers.set(b.id, b.cover_url);
  }
  if (!wheel.isSpinning()) wheel.setBooks(wheelBooks());
  render();
  if (!$("#covers").hidden) renderInfoKinds();
}

// ----- rendering ---------------------------------------------------------------

function wheelBooks() {
  // Books waiting for an earlier one in their series stay off the wheel.
  return ui.state.spinner.filter((b) => b.on_wheel);
}

function render() {
  const { spinner, history } = ui.state;
  const onWheel = wheelBooks().length;
  const waiting = spinner.length - onWheel;
  $("#count-spinner").textContent = spinner.length;
  $("#count-history").textContent = history.length;
  $("#wheel-count").textContent =
    `${onWheel} ${plural(onWheel, "book")} on the wheel` +
    (waiting ? ` · ${waiting} more waiting ${waiting === 1 ? "its" : "their"} turn in a series` : "");
  $("#wheel-empty").hidden = spinner.length > 0;
  $("#spin").disabled = spinner.length === 0 || wheel.isSpinning();
  if (!wheel.isSpinning() && $("#result").hidden) {
    const top = wheel.bookUnderPointer();
    $("#ticker").textContent = top && spinner.length > 0 ? top.title : " ";
  }

  document.querySelectorAll(".tab").forEach((t) => {
    const active = t.dataset.tab === ui.tab;
    t.classList.toggle("is-active", active);
    t.setAttribute("aria-selected", String(active));
  });

  renderSort();
  const items = [];
  for (const run of sortRuns(seriesRuns(ui.state[ui.tab]))) {
    const books = run.filter(matchesQuery);
    if (books.length) items.push(run.length > 1 ? renderSeries(run, books) : renderRow(books[0]));
  }
  $("#book-list").replaceChildren(...items);

  const empty = $("#list-empty");
  empty.hidden = items.length > 0;
  if (ui.query) empty.textContent = "No books match your search.";
  else if (ui.tab === "spinner") empty.textContent = "No books on the wheel yet.";
  else empty.textContent = "Books you pick will appear here, so they never come up twice.";
}

function matchesQuery(book) {
  // search_text comes folded from Python (no accents or punctuation); fold the query to match.
  const words = ui.query
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .replace(/&/g, " and ")
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);
  return words.every((w) => book.search_text.includes(w));
}

function sortLabel(by, dir) {
  if (by === "title") return dir === "asc" ? "A–Z" : "Z–A";
  return dir === "asc" ? "Oldest first" : "Newest first";
}

function defaultDir(by) {
  // What a sort button gives on its first click: A–Z, or newest picked first.
  return by === "date" ? "desc" : "asc";
}

function sortRuns(runs) {
  // Each run is one book or a whole series, which sorts as one item and keeps
  // its reading order inside.
  const { by, dir } = ui.sort[ui.tab];
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  if (by === "title") {
    // A series sorts by its name, as shown on its heading.
    const key = (run) => (run.length > 1 ? run[0].series_sort : run[0].sort_title);
    const sorted = [...runs].sort((a, b) => cmp(key(a), key(b)));
    return dir === "asc" ? sorted : sorted.reverse();
  }
  // By date picked: a series sits where its newest book is (its oldest, oldest
  // first). Books with no date (some Goodreads reads) always last.
  const date = (run) => {
    const dates = run.map((b) => b.picked_on).filter(Boolean).sort();
    return dir === "asc" ? dates[0] : dates[dates.length - 1];
  };
  const dated = runs.filter(date).sort((a, b) => cmp(date(b), date(a)));
  if (dir === "asc") dated.reverse();
  return [...dated, ...runs.filter((r) => !date(r))];
}

function renderSort() {
  const current = ui.sort[ui.tab];
  document.querySelectorAll(".sort-btn").forEach((btn) => {
    const by = btn.dataset.sort;
    btn.hidden = by === "date" && ui.tab === "spinner"; // the wheel only sorts by title
    const active = current.by === by;
    // The active button shows the current order; the other shows what clicking it gives.
    btn.textContent = sortLabel(by, active ? current.dir : defaultDir(by));
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", String(active));
    const what = by === "title" ? "title" : "date picked";
    btn.title = active ? `Sorted by ${what}. Click to reverse.` : `Sort by ${what}`;
  });
}

const HISTORY_LABELS = {
  picked: "Picked",
  "read-on-goodreads": "Read on Goodreads",
  "reading-on-goodreads": "Reading on Goodreads",
};

function seriesRuns(books) {
  // Python already puts each series' books next to each other, in order.
  const runs = [];
  for (const b of books) {
    const last = runs[runs.length - 1];
    if (b.series_name && last && last[0].series_name === b.series_name) last.push(b);
    else runs.push([b]);
  }
  return runs;
}

function renderSeries(run, books) {
  const key = `${ui.tab}:${run[0].series_name}`;
  const details = document.createElement("details");
  details.open = Boolean(ui.query) || !ui.collapsed.has(key);
  details.addEventListener("toggle", () => {
    if (ui.query) return;
    if (details.open) ui.collapsed.delete(key);
    else ui.collapsed.add(key);
  });
  const summary = el("summary", "series-head", "");
  summary.append(el("span", "series-name", run[0].series_name), el("span", "pill", run.length));
  const list = el("ul", "series-books", "");
  list.append(...books.map((b) => renderRow(b, run)));
  details.append(summary, list);
  const li = el("li", "series-group", "");
  li.append(details);
  return li;
}

function renderRow(book, run = null) {
  // run: the whole series the book is shown in, if it's grouped.
  const li = document.createElement("li");
  li.className = "book";
  li.dataset.id = book.id;
  const waiting = ui.tab === "spinner" && !book.on_wheel;
  li.classList.toggle("is-waiting", waiting);
  li.tabIndex = 0;
  li.addEventListener("click", (e) => {
    if (!e.target.closest(".book-actions")) showBook(book.id);
  });
  li.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target === li) showBook(book.id);
  });

  const cover = document.createElement("div");
  cover.className = "cover cover-sm";
  li.append(cover);
  paintCover(cover, book);

  const text = document.createElement("div");
  text.className = "book-text";
  const title = el("p", "book-title", "");
  if (run && book.series_number) title.append(el("span", "series-number", `#${book.series_number}`));
  title.append(book.title);
  text.append(title);
  const meta = [book.author, run ? "" : book.series].filter(Boolean).join(" · ");
  if (meta) text.append(el("p", "book-meta", meta));
  if (waiting) {
    const next = (run || []).find((b) => b.on_wheel && b.series_number);
    text.append(
      el("p", "book-date", next ? `Waiting until you’ve picked #${next.series_number}` : "Waiting its turn in the series"),
    );
  } else if (run && ui.tab === "spinner") {
    text.append(el("p", "book-date book-next", "Next up · on the wheel"));
  }
  if (ui.tab === "history") {
    const how = HISTORY_LABELS[book.reason] || "Picked";
    const when = book.picked_on ? ` · ${friendlyDate(book.picked_on)}` : "";
    text.append(el("p", "book-date", how + when));
  }
  li.append(text);

  const actions = document.createElement("div");
  actions.className = "book-actions";
  if (ui.tab === "history") {
    const back = el("button", "icon-btn", "↩︎");
    back.title = "Put back on the wheel";
    back.addEventListener("click", async () => {
      if (await call("put_back", book.id)) toast(`“${book.title}” is back` + wheelPlace(book.id));
    });
    actions.append(back);
  }
  const removeCover = confirmButton("🖼", "Remove cover?", "Remove this cover", async () => {
    if (await call("remove_cover", book.id))
      toast(`Took the cover off “${book.title}”. It’s under Book information if you want it back.`);
  });
  removeCover.classList.add("remove-cover"); // only shown while the book has a cover
  actions.append(removeCover);
  actions.append(
    confirmButton("✕", "Remove?", "Remove", async () => {
      if (await call("remove", book.id)) toast(`Removed “${book.title}”.`);
    }),
  );
  li.append(actions);
  return li;
}

function wheelPlace(id) {
  // The end of a "book added" message: on the wheel, or waiting in its series.
  const book = ui.state.spinner.find((b) => b.id === id);
  if (!book || book.on_wheel) return " on the wheel.";
  return `. It’ll wait its turn behind the earlier books in ${book.series_name}.`;
}

function confirmButton(label, armedLabel, title, onConfirm) {
  // Two clicks to act: the first arms the button, the second confirms.
  const btn = el("button", "icon-btn danger", label);
  btn.title = title;
  let timer = null;
  btn.addEventListener("click", async () => {
    if (!btn.classList.contains("armed")) {
      btn.classList.add("armed");
      btn.textContent = armedLabel;
      timer = setTimeout(() => {
        btn.classList.remove("armed");
        btn.textContent = label;
      }, 3000);
      return;
    }
    clearTimeout(timer);
    await onConfirm();
  });
  return btn;
}

function allBooks() {
  return [...ui.state.spinner, ...ui.state.history];
}

function findBook(id) {
  return allBooks().find((b) => b.id === id);
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}

function friendlyDate(iso) {
  if (!iso) return "";
  const d = new Date(iso + "T12:00:00");
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

// ----- covers ------------------------------------------------------------------

const PLACEHOLDER_COLOURS = ["#E9B8A7", "#E8CF9B", "#B7CFA4", "#A5C7D6", "#C2B5DB", "#DDB3C7"];

function paintCover(node, book) {
  const url = ui.covers.get(book.id);
  node.dataset.bookId = book.id;
  node.replaceChildren();
  node.style.background = PLACEHOLDER_COLOURS[hash(book.id) % PLACEHOLDER_COLOURS.length];
  node.append(el("span", "cover-initial", initials(book.title)));
  const row = node.closest(".book");
  if (row) row.classList.toggle("has-cover", Boolean(url));
  if (url) {
    const img = new Image();
    img.alt = "";
    img.onload = () => node.replaceChildren(img);
    img.src = url;
  }
}

function repaintCover(id) {
  const book = findBook(id) || ui.current;
  if (!book || book.id !== id) return;
  document.querySelectorAll(`.cover[data-book-id="${id}"]`).forEach((n) => paintCover(n, book));
}

// ----- one book's cover and blurb -------------------------------------------------

const NO_BLURB = {
  not_looked_up: "The blurb hasn’t been fetched yet. You can fetch it from Book information.",
  none: "Open Library doesn’t have a blurb for this book.",
};

async function showBook(id) {
  // Blurbs found during a fetch only reach the page with the next state.
  if (ui.coverJob && ui.coverJob.running) await call("state");
  const book = findBook(id);
  if (!book) return;
  $("#book-title").textContent = book.title;
  $("#book-series").textContent = book.series;
  $("#book-series").hidden = !book.series;
  $("#book-author").textContent = book.author ? `by ${book.author}` : "";
  const cover = $("#book-cover");
  cover.hidden = !ui.covers.get(book.id);
  if (!cover.hidden) paintCover(cover, book);
  $("#book-blurb").textContent = book.blurb || "";
  $("#book-blurb").hidden = !book.blurb;
  $("#book-blurb").scrollTop = 0;
  $("#book-no-blurb").textContent = book.blurb ? "" : NO_BLURB[book.blurb_status] || NO_BLURB.none;
  $("#book-no-blurb").hidden = Boolean(book.blurb);
  $("#book").hidden = false;
}

document.querySelectorAll("[data-close-book]").forEach((b) =>
  b.addEventListener("click", () => ($("#book").hidden = true)),
);
$("#book").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) $("#book").hidden = true; // a click outside the card
});

// ----- fetching covers and blurbs --------------------------------------------------
// Python does the work on background threads; while it runs we poll
// cover_progress, show the queue, and paint covers as they arrive.

const QUEUE_SHOWN = 100; // long lists are cut short with "…and N more"
let coverPoll = null;

async function startFetchingCovers(bookId = null, recheckMissing = false) {
  // No bookId: every book not looked up yet (plus those missing a cover or
  // blurb if recheckMissing). A bookId: just that one, again.
  ui.coverStopAsked = false;
  const res = await call("fetch_covers", bookId, recheckMissing, recheckMissing);
  if (res) setCoverJob(res.progress);
}

async function refreshCovers() {
  const res = await call("cover_progress");
  if (res) setCoverJob(res.progress);
}

async function stopFetchingCovers() {
  ui.coverStopAsked = true;
  const res = await call("stop_fetching_covers");
  if (res) setCoverJob(res.progress);
}

function setCoverJob(job) {
  const wasRunning = ui.coverJob && ui.coverJob.running;
  ui.coverJob = job;
  for (const b of job.finished) {
    if (b.outcome === "failed") continue;
    const book = findBook(b.id);
    if (book) Object.assign(book, { cover_status: b.cover_status, blurb_status: b.blurb_status });
    if (ui.covers.get(b.id) === b.cover_url) continue;
    ui.covers.set(b.id, b.cover_url);
    repaintCover(b.id);
  }
  renderCovers();
  clearTimeout(coverPoll);
  if (job.running) coverPoll = setTimeout(pollCovers, 500);
  else if (wasRunning) {
    call("state"); // pick up everything that was saved along the way
    if ($("#covers").hidden) toast(coverSummary(job));
  }
}

async function pollCovers() {
  const res = await call("cover_progress");
  if (res) setCoverJob(res.progress);
  else coverPoll = setTimeout(pollCovers, 2000);
}

function coverCounts(job) {
  const looked = job.finished.filter((b) => b.outcome !== "failed");
  const done = job.finished.length;
  return {
    done,
    total: done + job.working.length + job.queued.length,
    covers: looked.filter((b) => b.cover_status === "found").length,
    blurbs: looked.filter((b) => b.blurb_status === "found").length,
    failed: done - looked.length,
  };
}

function foundSoFar(c) {
  return `${c.covers} ${plural(c.covers, "cover")} and ${c.blurbs} ${plural(c.blurbs, "blurb")}`;
}

function coverSummary(job) {
  const c = coverCounts(job);
  const left = job.not_looked_up;
  if (c.total === 0 && !left) return "Every book has been checked for a cover and blurb.";
  if (c.total === 0) return `${left} ${plural(left, "book")} ${left === 1 ? "hasn’t" : "haven’t"} been checked for a cover and blurb yet.`;
  const looked = c.done - c.failed;
  const parts = [`Checked ${looked} ${plural(looked, "book")}: found ${foundSoFar(c)}.`];
  if (c.failed) parts.push(`${c.failed} couldn’t be reached.`);
  if (left) parts.push(`${left} ${plural(left, "book")} still to check.`);
  return (ui.coverStopAsked ? "Stopped. " : left ? "" : "All done! ") + parts.join(" ");
}

// The groups the Book information dialog sorts books into.
function infoKind(book) {
  const cover = book.cover_status === "found";
  const blurb = book.blurb_status === "found";
  // A removed cover holds its blurb back, so it doesn't count as waiting to be checked.
  if (book.cover_status === "not_looked_up") return "unchecked";
  if (book.blurb_status === "not_looked_up" && book.cover_status !== "removed") return "unchecked";
  if (cover && blurb) return "both";
  return cover ? "cover" : blurb ? "blurb" : "neither";
}

function missingSomething(book) {
  // What "Check again" asks about: no cover, or no blurb (except where she removed the cover).
  return book.cover_status === "none" || (book.blurb_status === "none" && book.cover_status !== "removed");
}

const NO_JOB = {
  running: false,
  stopping: false,
  queued: [],
  working: [],
  finished: [],
  removed: [],
  not_looked_up: 0,
  no_cover: 0,
};

function renderCovers() {
  const job = ui.coverJob || NO_JOB;
  const c = coverCounts(job);

  $("#covers-spinner").hidden = !job.running;
  $("#open-covers-label").textContent = job.running ? `Book information · ${c.done}/${c.total}` : "Book information";

  let status;
  if (job.stopping) status = `Stopping… just finishing the ${job.working.length} already under way.`;
  else if (job.running) status = `Fetching covers and blurbs: ${c.done} of ${c.total} done, ${foundSoFar(c)} found so far.`;
  else status = coverSummary(job);
  $("#covers-status").textContent = status;
  $("#covers-bar").style.width = c.total ? `${(100 * c.done) / c.total}%` : job.not_looked_up ? "0" : "100%";

  $("#covers-start").hidden = job.running;
  $("#covers-start").disabled = !job.not_looked_up;
  $("#covers-start").textContent = job.not_looked_up
    ? `Fetch book information (${job.not_looked_up})`
    : "Fetch book information";
  const missing = allBooks().filter(missingSomething).length;
  $("#covers-recheck").hidden = job.running || !missing;
  $("#covers-recheck").textContent = `Check again for the ${missing} missing a cover or blurb`;
  $("#covers-stop").hidden = !job.running;
  $("#covers-stop").disabled = job.stopping;

  $("#covers-working-section").hidden = job.working.length === 0;
  setList($("#covers-working"), job.working, (b) => jobRow(b, spinnerIcon()));
  $("#covers-queued-count").textContent = job.queued.length;
  $("#covers-queued-empty").hidden = job.queued.length > 0;
  setList($("#covers-queued"), job.queued, (b) => jobRow(b));
  $("#covers-finished-count").textContent = c.done;
  $("#covers-finished-empty").hidden = c.done > 0;
  setList($("#covers-finished"), job.finished, (b) => jobRow(b, outcomeBadge(b), true));

  $("#covers-removed-section").hidden = job.removed.length === 0;
  $("#covers-removed-count").textContent = job.removed.length;
  setList($("#covers-removed"), job.removed, (b) => jobRow(b, refetchButton(b), true));

  renderInfoKinds();
}

function renderInfoKinds() {
  const groups = {};
  for (const b of allBooks()) (groups[infoKind(b)] ||= []).push(b);
  if (ui.infoKind && !groups[ui.infoKind]) ui.infoKind = null;
  document.querySelectorAll(".info-kind").forEach((btn) => {
    const n = (groups[btn.dataset.kind] || []).length;
    btn.querySelector(".pill").textContent = n;
    btn.disabled = n === 0;
    btn.classList.toggle("is-active", btn.dataset.kind === ui.infoKind);
    btn.setAttribute("aria-pressed", String(btn.dataset.kind === ui.infoKind));
  });
  const list = $("#info-books");
  list.hidden = !ui.infoKind;
  if (!ui.infoKind) return;
  const books = [...groups[ui.infoKind]]
    .sort((a, b) => (a.sort_title < b.sort_title ? -1 : a.sort_title > b.sort_title ? 1 : 0))
    .map((b) => ({ ...jobInfo(b), cover_status: b.cover_status, blurb_status: b.blurb_status }));
  setList(list, books, (b) => {
    const row = jobRow(b, infoBadges(b), true);
    row.addEventListener("click", () => showBook(b.id));
    return row;
  });
}

function jobInfo(book) {
  // Just what a job row shows, so setList can tell cheaply whether a list changed.
  return { id: book.id, title: book.title, author: book.author, cover_url: ui.covers.get(book.id) || "" };
}

function setList(list, books, makeRow) {
  // Polling re-renders twice a second; only rebuild a list when it changed, so
  // its buttons aren't swapped out from under a click.
  const key = JSON.stringify([books.length, books.slice(0, QUEUE_SHOWN)]);
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  const rows = books.slice(0, QUEUE_SHOWN).map(makeRow);
  if (books.length > QUEUE_SHOWN) rows.push(el("li", "job-more", `…and ${books.length - QUEUE_SHOWN} more`));
  list.replaceChildren(...rows);
}

function jobRow(book, extra, withCover = false) {
  const li = el("li", "job", "");
  if (withCover) {
    const cover = el("div", "cover cover-xs", "");
    paintCover(cover, book);
    li.append(cover);
  }
  const text = el("div", "book-text", "");
  text.append(el("p", "book-title", book.title));
  if (book.author) text.append(el("p", "book-meta", book.author));
  li.append(text);
  if (extra) li.append(extra);
  return li;
}

function outcomeBadge(book) {
  if (book.outcome === "failed") return el("span", "badge badge-failed", "Couldn’t connect");
  return infoBadges(book);
}

const COVER_BADGES = { found: "Cover", none: "No cover", removed: "Cover removed", not_looked_up: "Cover not checked" };
const BLURB_BADGES = { found: "Blurb", none: "No blurb", not_looked_up: "Blurb not checked" };

function infoBadges(book) {
  const box = el("span", "badges", "");
  for (const [labels, status] of [[COVER_BADGES, book.cover_status], [BLURB_BADGES, book.blurb_status]]) {
    box.append(el("span", status === "found" ? "badge badge-found" : "badge", labels[status]));
  }
  return box;
}

function refetchButton(book) {
  const btn = el("button", "btn btn-secondary btn-small", "Fetch again");
  btn.addEventListener("click", () => startFetchingCovers(book.id));
  return btn;
}

function spinnerIcon() {
  const s = el("span", "spinner", "");
  s.style.color = "var(--accent)";
  return s;
}

$("#open-covers").addEventListener("click", () => {
  renderCovers();
  $("#covers").hidden = false;
  refreshCovers(); // removals and new books since last time
});
$("#covers-start").addEventListener("click", () => startFetchingCovers());
document.querySelectorAll(".info-kind").forEach((btn) =>
  btn.addEventListener("click", () => {
    ui.infoKind = ui.infoKind === btn.dataset.kind ? null : btn.dataset.kind;
    renderInfoKinds();
  }),
);
$("#covers-recheck").addEventListener("click", () => startFetchingCovers(null, true));
$("#covers-stop").addEventListener("click", stopFetchingCovers);
document.querySelectorAll("[data-close-covers]").forEach((b) =>
  b.addEventListener("click", () => ($("#covers").hidden = true)),
);

function initials(title) {
  const words = title.replace(/^(the|a|an)\s+/i, "").split(/\s+/).filter(Boolean);
  return words.slice(0, 2).map((w) => w[0].toUpperCase()).join("");
}

function hash(s) {
  let h = 0;
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return h;
}

// ----- spinning ----------------------------------------------------------------

async function spin(excludeId) {
  if (wheel.isSpinning()) return;
  // Picking only chooses a book; nothing moves until she says she'll read it.
  const res = await call("pick", excludeId);
  if (!res) return;
  hideResult();
  $("#spin").disabled = true;
  await wheel.spinTo(res.book.id);
  showResult(res.book);
}

function showResult(book) {
  ui.current = book;
  $("#result-title").textContent = book.title;
  $("#result-series").textContent = book.series;
  $("#result-series").hidden = !book.series;
  $("#result-author").textContent = book.author ? `by ${book.author}` : "";
  $("#result-blurb").textContent = book.blurb || "";
  $("#result-blurb").hidden = !book.blurb;
  $("#result-blurb").scrollTop = 0;
  const cover = $("#result-cover");
  paintCover(cover, book);
  $("#result-reroll").disabled = wheelBooks().length < 2;
  $("#result").hidden = false;
  $("#result-keep").focus();
  confetti();
}

function hideResult() {
  $("#result").hidden = true;
}

function closeResult() {
  hideResult();
  ui.current = null;
  render();
}

$("#spin").addEventListener("click", () => spin());
$("#result-keep").addEventListener("click", async () => {
  const book = ui.current;
  if (book && (await call("keep", book.id))) {
    closeResult();
    toast(`Enjoy “${book.title}”! It’s saved in Already picked.`);
  }
});
$("#result-reroll").addEventListener("click", () => {
  if (ui.current) spin(ui.current.id);
});
$("#result-close").addEventListener("click", closeResult);

// ----- confetti ----------------------------------------------------------------

function confetti() {
  const canvas = $("#confetti");
  const ctx = canvas.getContext("2d");
  const W = (canvas.width = window.innerWidth * 2);
  const H = (canvas.height = window.innerHeight * 2);
  const colours = ["#F4A7A3", "#F9CF8E", "#B9D9A6", "#9DCFE0", "#C3B4E6", "#F3B7D3"];
  const bits = Array.from({ length: 140 }, () => ({
    x: W / 2 + (Math.random() - 0.5) * W * 0.3,
    y: H * 0.45,
    vx: (Math.random() - 0.5) * 34,
    vy: -Math.random() * 38 - 12,
    r: Math.random() * Math.PI * 2,
    vr: (Math.random() - 0.5) * 0.4,
    s: 8 + Math.random() * 10,
    c: colours[Math.floor(Math.random() * colours.length)],
  }));
  const t0 = performance.now();
  (function frame(now) {
    ctx.clearRect(0, 0, W, H);
    for (const b of bits) {
      b.vy += 1.1;
      b.vx *= 0.99;
      b.x += b.vx;
      b.y += b.vy;
      b.r += b.vr;
      ctx.save();
      ctx.translate(b.x, b.y);
      ctx.rotate(b.r);
      ctx.fillStyle = b.c;
      ctx.fillRect(-b.s / 2, -b.s / 4, b.s, b.s / 2);
      ctx.restore();
    }
    if (now - t0 < 2600) requestAnimationFrame(frame);
    else ctx.clearRect(0, 0, W, H);
  })(t0);
}

// ----- adding ------------------------------------------------------------------

function openAdd() {
  $("#add").hidden = false;
  $("#add-title").focus();
}

$("#open-add").addEventListener("click", openAdd);
$("#empty-add").addEventListener("click", openAdd);
document.querySelectorAll("[data-close-add]").forEach((b) =>
  b.addEventListener("click", () => ($("#add").hidden = true)),
);

// The dialog stays open after adding, so several books can go in one after another.
$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const title = $("#add-title").value.trim();
  const author = $("#add-author").value.trim();
  if (!title) return;
  const res = await call("add", title, author);
  if (res) {
    $("#add-title").value = "";
    $("#add-author").value = "";
    $("#add-title").focus();
    ui.tab = "spinner";
    ui.query = "";
    $("#search").value = "";
    render();
    toast(`Added “${res.book.title}”` + wheelPlace(res.book.id));
  }
});

// ----- tabs & search -----------------------------------------------------------

document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    ui.tab = t.dataset.tab;
    render();
  }),
);
$("#search").addEventListener("input", (e) => {
  ui.query = e.target.value.trim().toLowerCase();
  render();
});
document.querySelectorAll(".sort-btn").forEach((btn) =>
  btn.addEventListener("click", () => {
    const sort = ui.sort[ui.tab];
    const by = btn.dataset.sort;
    if (sort.by === by) sort.dir = sort.dir === "asc" ? "desc" : "asc";
    else Object.assign(sort, { by, dir: defaultDir(by) });
    render();
  }),
);

// ----- importing ---------------------------------------------------------------

function openImport() {
  $("#import-steps").hidden = false;
  $("#import-done").hidden = true;
  $("#import").hidden = false;
}

function showImportSummary(s) {
  const lines = [];
  lines.push(`<li><b>${s.added}</b> new ${plural(s.added, "book")} added to the wheel</li>`);
  if (s.marked_read)
    lines.push(`<li><b>${s.marked_read}</b> read ${plural(s.marked_read, "book")} saved to Already picked</li>`);
  if (s.marked_reading)
    lines.push(`<li><b>${s.marked_reading}</b> currently reading ${plural(s.marked_reading, "book")} saved to Already picked</li>`);
  if (s.already_known)
    lines.push(`<li><b>${s.already_known}</b> ${plural(s.already_known, "book")} skipped (already here)</li>`);
  if (s.other_shelves)
    lines.push(`<li><b>${s.other_shelves}</b> on other shelves (e.g. a DNF shelf) left out</li>`);
  $("#import-summary").innerHTML = lines.join("");
  $("#import-steps").hidden = true;
  $("#import-done").hidden = false;
  $("#import").hidden = false;
  ui.tab = "spinner";
  render();
}

function plural(n, word) {
  return n === 1 ? word : word + "s";
}

$("#open-import").addEventListener("click", openImport);
$("#empty-import").addEventListener("click", openImport);
$("#choose-file").addEventListener("click", async () => {
  const res = await call("choose_goodreads_file");
  if (res && res.summary) showImportSummary(res.summary);
});
document.querySelectorAll("[data-close]").forEach((b) =>
  b.addEventListener("click", () => ($("#import").hidden = true)),
);
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$("#book").hidden) $("#book").hidden = true;
  else if (!$("#add").hidden) $("#add").hidden = true;
  else if (!$("#import").hidden) $("#import").hidden = true;
  else if (!$("#covers").hidden) $("#covers").hidden = true;
  else if (!$("#result").hidden && !wheel.isSpinning()) closeResult();
});

// Drag & drop a CSV anywhere on the window.
let dragDepth = 0;
window.addEventListener("dragenter", (e) => {
  e.preventDefault();
  dragDepth++;
  $("#drop-hint").hidden = false;
});
window.addEventListener("dragleave", () => {
  if (--dragDepth <= 0) {
    dragDepth = 0;
    $("#drop-hint").hidden = true;
  }
});
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", async (e) => {
  e.preventDefault();
  dragDepth = 0;
  $("#drop-hint").hidden = true;
  const file = e.dataTransfer.files[0];
  if (!file) return;
  const res = await call("import_goodreads_text", await file.text());
  if (res && res.summary) showImportSummary(res.summary);
});

// ----- toasts ------------------------------------------------------------------

function toast(message, kind = "info") {
  const t = el("div", `toast toast-${kind}`, message);
  $("#toasts").append(t);
  setTimeout(() => t.classList.add("leaving"), kind === "error" ? 5000 : 3200);
  setTimeout(() => t.remove(), kind === "error" ? 5400 : 3600);
}

// ----- start -------------------------------------------------------------------

async function start() {
  await call("state");
  // A fetch may already be running if the page was reloaded.
  const res = await call("cover_progress");
  if (res && res.progress.running) setCoverJob(res.progress);
}

if (window.pywebview && window.pywebview.api) start();
else window.addEventListener("pywebviewready", start);
