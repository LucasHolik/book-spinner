// The spinning wheel. Interface:
//   const wheel = createWheel(canvas, { onTick(book) {} });
//   wheel.setBooks(books);          // redraw with these segments
//   await wheel.spinTo(bookId);     // animate until that book is under the pointer
//   wheel.bookUnderPointer();       // book currently at the top
// Drawing, easing, label fitting and the tick sound are all internal.

"use strict";

function createWheel(canvas, { onTick = () => {} } = {}) {
  const ctx = canvas.getContext("2d");
  const SIZE = canvas.width;
  const R = SIZE / 2 - 12;
  const HUB = SIZE * 0.085;
  const LABEL_LIMIT = 28; // above this, segments are too thin for text
  const COLOURS = ["#F4A7A3", "#F9CF8E", "#B9D9A6", "#9DCFE0", "#C3B4E6", "#F3B7D3", "#F7E199", "#A8D8C8"];
  const TAU = Math.PI * 2;

  let books = [];
  let rotation = 0; // radians, clockwise
  let spinning = false;
  let lastIndex = -1;
  let audio = null;

  function setBooks(next) {
    books = next.slice();
    lastIndex = -1;
    draw();
  }

  function segment() {
    return TAU / Math.max(books.length, 1);
  }

  function indexUnderPointer() {
    if (!books.length) return -1;
    const theta = (((-rotation) % TAU) + TAU) % TAU;
    return Math.floor(theta / segment()) % books.length;
  }

  function bookUnderPointer() {
    return books[indexUnderPointer()] || null;
  }

  function colourFor(i) {
    let c = i % COLOURS.length;
    // Avoid two identical neighbours where the wheel wraps around.
    if (i === books.length - 1 && books.length > 1 && c === 0) c = 3;
    return COLOURS[c];
  }

  function draw() {
    ctx.clearRect(0, 0, SIZE, SIZE);
    ctx.save();
    ctx.translate(SIZE / 2, SIZE / 2);

    // Rim
    ctx.beginPath();
    ctx.arc(0, 0, R + 10, 0, TAU);
    ctx.fillStyle = "#5B3E31";
    ctx.fill();

    if (!books.length) {
      ctx.beginPath();
      ctx.arc(0, 0, R, 0, TAU);
      ctx.fillStyle = "#EFE6D8";
      ctx.fill();
      ctx.restore();
      return;
    }

    const a = segment();
    const showLabels = books.length <= LABEL_LIMIT;
    const fontPx = Math.max(15, Math.min(30, 420 / Math.max(books.length, 8) + 12));

    books.forEach((book, i) => {
      const start = rotation + i * a - Math.PI / 2;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.arc(0, 0, R, start, start + a);
      ctx.closePath();
      ctx.fillStyle = colourFor(i);
      ctx.fill();
      if (books.length > 1) {
        ctx.strokeStyle = "rgba(91, 62, 49, 0.35)";
        ctx.lineWidth = books.length > 60 ? 1 : 2;
        ctx.stroke();
      }

      if (showLabels) {
        const mid = start + a / 2;
        // Keep text upright: labels on the left half read from the rim inwards.
        const flip = Math.cos(mid) < 0;
        ctx.save();
        ctx.rotate(flip ? mid + Math.PI : mid);
        ctx.fillStyle = "#3B2A22";
        ctx.font = `600 ${fontPx}px -apple-system, "SF Pro Text", "Helvetica Neue", sans-serif`;
        ctx.textAlign = flip ? "left" : "right";
        ctx.textBaseline = "middle";
        ctx.fillText(fit(book.title, R - HUB - 50), flip ? -(R - 26) : R - 26, 0);
        ctx.restore();
      }
    });

    // Rim studs
    const studs = 24;
    for (let i = 0; i < studs; i++) {
      const ang = (i / studs) * TAU;
      ctx.beginPath();
      ctx.arc(Math.cos(ang) * (R + 4), Math.sin(ang) * (R + 4), 4, 0, TAU);
      ctx.fillStyle = "#F6D58E";
      ctx.fill();
    }

    // Hub
    ctx.beginPath();
    ctx.arc(0, 0, HUB, 0, TAU);
    ctx.fillStyle = "#FBF6EE";
    ctx.fill();
    ctx.lineWidth = 8;
    ctx.strokeStyle = "#5B3E31";
    ctx.stroke();
    ctx.font = `${HUB}px "Apple Color Emoji", sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("📖", 0, 6);

    ctx.restore();
  }

  function fit(text, maxWidth) {
    if (ctx.measureText(text).width <= maxWidth) return text;
    let t = text;
    while (t.length > 1 && ctx.measureText(t + "…").width > maxWidth) t = t.slice(0, -1);
    return t.trimEnd() + "…";
  }

  function spinTo(bookId) {
    const target = books.findIndex((b) => b.id === bookId);
    if (target < 0 || spinning) return Promise.resolve();
    spinning = true;

    const a = segment();
    // Land somewhere inside the target segment, not always dead centre.
    const jitter = (Math.random() - 0.5) * a * 0.7;
    const want = -((target + 0.5) * a + jitter);
    const turns = 5 + Math.floor(Math.random() * 3);
    const from = rotation;
    let to = want + TAU * Math.ceil((from - want) / TAU);
    to += TAU * turns;

    const duration = 4800 + Math.random() * 1200;
    const t0 = performance.now();

    return new Promise((resolve) => {
      function frame(now) {
        const p = Math.min((now - t0) / duration, 1);
        rotation = from + (to - from) * easeOut(p);
        draw();
        const idx = indexUnderPointer();
        if (idx !== lastIndex) {
          lastIndex = idx;
          tick(1 - p);
          onTick(books[idx]);
        }
        if (p < 1) {
          requestAnimationFrame(frame);
        } else {
          rotation = ((to % TAU) + TAU) % TAU;
          spinning = false;
          resolve();
        }
      }
      requestAnimationFrame(frame);
    });
  }

  function easeOut(p) {
    return 1 - Math.pow(1 - p, 4);
  }

  function tick(strength) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = "triangle";
      osc.frequency.value = 900 + 500 * strength;
      gain.gain.setValueAtTime(0.05, audio.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + 0.05);
      osc.connect(gain).connect(audio.destination);
      osc.start();
      osc.stop(audio.currentTime + 0.06);
    } catch (_) {
      /* sound is a nicety */
    }
  }

  draw();
  return { setBooks, spinTo, bookUnderPointer, isSpinning: () => spinning };
}
