"use strict";

const $ = (sel) => document.querySelector(sel);

const ui = {
  state: { spinner: [], history: [] },
  tab: "spinner",
  query: "",
  current: null, // book shown in the result card
  covers: new Map(), // id -> url ("" = none)
  holdWheel: false,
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
  for (const b of [...state.spinner, ...state.history]) {
    if (b.cover_url !== null && !ui.covers.has(b.id)) ui.covers.set(b.id, b.cover_url);
  }
  if (!ui.holdWheel) wheel.setBooks(state.spinner);
  render();
}

// ----- rendering ---------------------------------------------------------------

function render() {
  const { spinner, history } = ui.state;
  $("#count-spinner").textContent = spinner.length;
  $("#count-history").textContent = history.length;
  $("#wheel-count").textContent =
    spinner.length === 1 ? "1 book on the wheel" : `${spinner.length} books on the wheel`;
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

  const books = ui.state[ui.tab].filter(matchesQuery);
  const list = $("#book-list");
  list.replaceChildren(...books.map(renderRow));

  const empty = $("#list-empty");
  empty.hidden = books.length > 0;
  if (ui.query) empty.textContent = "No books match your search.";
  else if (ui.tab === "spinner") empty.textContent = "No books on the wheel yet.";
  else empty.textContent = "Books you pick will appear here, so they never come up twice.";
}

function matchesQuery(book) {
  if (!ui.query) return true;
  const hay = `${book.title} ${book.author} ${book.series}`.toLowerCase();
  return ui.query.split(/\s+/).every((w) => hay.includes(w));
}

function renderRow(book) {
  const li = document.createElement("li");
  li.className = "book";
  li.dataset.id = book.id;

  const cover = document.createElement("div");
  cover.className = "cover cover-sm";
  paintCover(cover, book);
  li.append(cover);

  const text = document.createElement("div");
  text.className = "book-text";
  text.append(el("p", "book-title", book.title));
  const meta = [book.author, book.series].filter(Boolean).join(" · ");
  if (meta) text.append(el("p", "book-meta", meta));
  if (ui.tab === "history") {
    const how = book.reason === "picked" ? "Picked" : "Read on Goodreads";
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
      if (await call("put_back", book.id)) toast(`“${book.title}” is back on the wheel.`);
    });
    actions.append(back);
  }
  actions.append(removeButton(book));
  li.append(actions);
  return li;
}

function removeButton(book) {
  // Two clicks to delete: the first arms the button, the second confirms.
  const btn = el("button", "icon-btn danger", "✕");
  btn.title = "Remove";
  let timer = null;
  btn.addEventListener("click", async () => {
    if (!btn.classList.contains("armed")) {
      btn.classList.add("armed");
      btn.textContent = "Remove?";
      timer = setTimeout(() => {
        btn.classList.remove("armed");
        btn.textContent = "✕";
      }, 3000);
      return;
    }
    clearTimeout(timer);
    if (await call("remove", book.id)) toast(`Removed “${book.title}”.`);
  });
  return btn;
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
  if (url) {
    const img = new Image();
    img.alt = "";
    img.onload = () => node.replaceChildren(img);
    img.src = url;
  } else if (url === undefined) {
    coverObserver.observe(node);
  }
}

const coverQueue = new Set();
const coverObserver = new IntersectionObserver(
  (entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      coverObserver.unobserve(entry.target);
      loadCover(entry.target.dataset.bookId);
    }
  },
  { root: null, rootMargin: "200px" },
);

async function loadCover(id) {
  if (coverQueue.has(id)) return;
  coverQueue.add(id);
  try {
    ui.covers.set(id, await window.pywebview.api.cover(id));
  } finally {
    coverQueue.delete(id);
  }
  // The list may have re-rendered while we waited, so repaint by id.
  const book = [...ui.state.spinner, ...ui.state.history].find((b) => b.id === id) || ui.current;
  if (!book) return;
  document.querySelectorAll(`.cover[data-book-id="${id}"]`).forEach((n) => paintCover(n, book));
}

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

async function spin(method = "pick", ...args) {
  if (wheel.isSpinning()) return;
  // Keep the wheel showing the books it spins through (the pick is still on
  // it) until the result card is closed, even though the state has moved on.
  // A re-roll spins through the books left after the rejected pick.
  if (method === "reroll") wheel.setBooks(ui.state.spinner);
  ui.holdWheel = true;
  const res = await call(method, ...args);
  if (!res) {
    ui.holdWheel = false;
    return;
  }
  $("#spin").disabled = true;
  hideResult();
  await wheel.spinTo(res.book.id);
  showResult(res.book);
}

function showResult(book) {
  ui.current = book;
  $("#result-title").textContent = book.title;
  $("#result-series").textContent = book.series;
  $("#result-series").hidden = !book.series;
  $("#result-author").textContent = book.author ? `by ${book.author}` : "";
  const cover = $("#result-cover");
  paintCover(cover, book);
  if (!ui.covers.has(book.id)) loadCover(book.id);
  $("#result-reroll").disabled = ui.state.spinner.length === 0;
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
  ui.holdWheel = false;
  wheel.setBooks(ui.state.spinner);
  render();
}

$("#spin").addEventListener("click", () => spin("pick"));
$("#result-keep").addEventListener("click", () => {
  const book = ui.current;
  closeResult();
  if (book) toast(`Enjoy “${book.title}”! It’s saved in Already picked.`);
});
$("#result-reroll").addEventListener("click", () => {
  if (ui.current) spin("reroll", ui.current.id);
});
$("#result-putback").addEventListener("click", async () => {
  const book = ui.current;
  if (book && (await call("put_back", book.id))) {
    closeResult();
    toast(`“${book.title}” is back on the wheel.`);
  }
});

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
    toast(`Added “${res.book.title}” to the wheel.`);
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
  if (s.already_known)
    lines.push(`<li><b>${s.already_known}</b> ${plural(s.already_known, "book")} skipped (already here)</li>`);
  if (s.other_shelves)
    lines.push(`<li><b>${s.other_shelves}</b> on other shelves (e.g. Currently reading) left out</li>`);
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
  if (!$("#import").hidden) $("#import").hidden = true;
  else if (!$("#result").hidden && !wheel.isSpinning()) $("#result-keep").click();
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
}

if (window.pywebview && window.pywebview.api) start();
else window.addEventListener("pywebviewready", start);
