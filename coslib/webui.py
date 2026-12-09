"""Static CSS + JS for the e-paper briefing UI (kept out of web.py's f-strings).

Design constraints (1-bit / fast-refresh e-paper, e.g. a mono panel in binary mode):
  - Pure black on white. No greys, no shadows, no rounded corners, no hover states.
  - Hierarchy comes from weight, size, rules, and inversion — never from colour.
  - Nothing moves unless the human pressed a key. The one exception is the
    "working" mark, which turns in four hard 90-degree steps (one per second).
  - Scrolling happens in jumps, not continuously, so the panel repaints rarely.
  - `--accent` is black by default; `?ink=bwry` maps it to red for 4-colour panels.
"""

FONT_STACK = (
    '"iA Writer Quattro S", "iA Writer Quattro V", "iA Writer Duo S", "iA Writer Mono S", '
    '"IBM Plex Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace'
)

CSS = (
    """
:root { --ink: #000; --paper: #fff; --accent: #000; --muted: #000; --rule: #000; --cursor: #000;
  --bar: #000; --bar-ink: #fff; --ask: var(--accent); --ask-ink: #fff; --font: __FONT__; }
/* Themes change colour values only; weights, sizes and spacing are shared.
   mono (default): 1-bit e-paper. bwry: four-ink panels. regular: an ordinary screen, where grey is legible. */
:root[data-ink="bwry"] { --accent: #c00; }
:root[data-ink="regular"] { --ink: #1e1e1e; --paper: #f8f8f6; --accent: #19a3fa; --muted: #8c8c88; --rule: #e2e2de; --cursor: #19a3fa;
  --bar: #ddeffc; --bar-ink: #1e1e1e; --ask: #ffee8a; --ask-ink: #1e1e1e; }
/* Every theme follows the system's light/dark setting: e-paper inverts, regular uses iA Writer's dark palette. */
:root { color-scheme: light dark; }
@media (prefers-color-scheme: dark) {
  :root { --ink: #fff; --paper: #000; --accent: #fff; --muted: #fff; --rule: #fff; --cursor: #fff;
    --bar: #fff; --bar-ink: #000; --ask-ink: #000; }
  :root[data-ink="bwry"] { --accent: #f33; }
  :root[data-ink="regular"] { --ink: #ccc; --paper: #1a1a1a; --accent: #19a3fa; --muted: #77777a; --rule: #333; --cursor: #19a3fa;
    --bar: #1d3b50; --bar-ink: #e6e6e6; --ask: #ffee8a; --ask-ink: #1e1e1e; }
}
* { box-sizing: border-box; transition: none !important; scroll-behavior: auto !important; }
[hidden] { display: none !important; }
html { font-size: 18px; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font-family: var(--font); font-weight: 500; line-height: 1.5;
  text-rendering: optimizeLegibility; caret-color: var(--ink); caret-animation: manual;
}
::selection { background: var(--cursor); color: var(--paper); }
a { color: inherit; text-decoration: underline; text-underline-offset: 3px; text-decoration-thickness: 1.5px; }
main { max-width: 1180px; margin: 0 auto; padding: 40px 48px; }
main:not(.sys) { min-height: 100vh; display: flex; flex-direction: column; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 16px; margin-bottom: 36px; }
h1 { font-size: 1rem; font-weight: 700; margin: 0; }
.driver { position: relative; font-size: .85rem; }
.driver > summary { border: 2px solid var(--ink); padding: 1px 10px; cursor: pointer; }
.driver > summary span { font-weight: 400; }
.driver form { position: absolute; top: 100%; left: 0; margin-top: -2px; z-index: 5; background: var(--paper); border: 2px solid var(--ink); display: flex; flex-direction: column; min-width: 100%; }
.driver form button { border: 0; text-align: left; font-size: inherit; font-weight: 400; padding: .3em 10px; }
.driver form button[aria-current] { font-weight: 700; }
.driver form h4 { margin: 0; padding: .5em 10px .1em; border-top: 2px solid var(--rule); font-size: .7rem; font-weight: 700; letter-spacing: .1em; text-transform: uppercase; }
.notice button { border: 0; padding: 0; background: none; font: inherit; font-size: .85rem; font-weight: 400; text-decoration: underline; text-underline-offset: 3px; }
.notice button kbd { display: inline-block; color: var(--muted); }
.status { display: inline-flex; align-items: center; gap: .6em; font-weight: 400; }
.mark { display: inline-block; width: .7em; height: .7em; border: 2px solid var(--ink); }
.mark.busy { border-color: var(--accent); background: linear-gradient(90deg, var(--accent) 50%, var(--paper) 50%); animation: turn 4s steps(4, end) infinite; }
@keyframes turn { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .mark.busy { animation: none; } }

.cols { display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(0, 1fr); column-gap: 48px; align-items: start; }
#areas { border-left: 2px solid var(--rule); padding-left: 48px; }
@media (max-width: 900px) {
  main { padding: 24px 20px 40px; }
  .cols { grid-template-columns: minmax(0, 1fr); row-gap: 40px; }
  #areas { border-left: 0; padding-left: 0; }
}
h2 {
  font-size: .78rem; font-weight: 700; text-transform: uppercase; letter-spacing: .1em;
  margin: 0 0 14px; padding-bottom: 6px; border-bottom: 2px solid var(--rule);
  display: flex; justify-content: space-between;
}
h3.area { font-size: 1rem; font-weight: 700; margin: 22px 0 4px; }
h3.area:first-of-type { margin-top: 0; }

/* Rows: the keyboard cursor is a solid inverted bar. */
details > summary { list-style: none; }
details > summary::-webkit-details-marker { display: none; }
.row {
  display: flex; align-items: baseline; gap: 1ch; cursor: pointer;
  padding: .28em 1ch; margin: 0 -1ch; outline: none;
}
.row:focus { background: var(--bar); color: var(--bar-ink); box-shadow: inset 3px 0 0 var(--cursor); }
.row:focus * { color: inherit; }
/* Numbers hang in the left margin; subject, body and section heading share one left edge. */
.row .n { flex: none; min-width: 2ch; margin-right: 1ch; font-weight: 400; }
.row .subj { flex: 1; min-width: 0; }
.item.fyi .subj, .proj .subj { font-weight: 400; }
.proj.working .subj { font-weight: 500; }
.item.read .subj { font-weight: 400; }
.row .when { flex: none; font-size: .85rem; font-weight: 400; color: var(--muted); }
.cols.solo { grid-template-columns: minmax(0, 1fr); }
.kind {
  flex: none; font-size: .68rem; font-weight: 700; text-transform: uppercase; letter-spacing: .08em;
  border: 1.5px solid currentColor; padding: 0 .5em; line-height: 1.6;
}
.kind-ask { background: var(--ask); border-color: var(--ask); color: var(--ask-ink); }
.row:focus .when { color: inherit; }
.row:focus .kind-ask { color: var(--ask-ink); }
:root:not([data-ink="regular"]) .row:focus .kind-ask { background: var(--paper); border-color: var(--paper); color: var(--ink); }
.live { flex: none; }
.row:focus .mark { border-color: var(--bar-ink); }
.row:focus .mark.busy { background: linear-gradient(90deg, var(--bar-ink) 50%, var(--bar) 50%); }

.body { padding: .5em 0 1.4em 0; max-width: 68ch; }
.body p, .w-context p { margin: .6em 0; }
.body ul, .body ol, .w-context ul, .w-context ol { margin: .6em 0; padding-left: 1.6em; }
.body li, .w-context li { margin: .3em 0; }
.body h3, .body h4, .body h5 { font-size: 1rem; font-weight: 700; margin: 1em 0 .3em; }
blockquote { margin: .8em 0; padding: .1em 0 .1em 1em; border-left: 4px solid var(--ink); }
code { font-family: inherit; border: 1px solid var(--ink); padding: 0 .3em; }
.rec { border-left: 4px solid var(--ink); padding-left: 1em; margin: .8em 0; }
.rec-label { font-weight: 700; }
.task-list { list-style: none; padding: 0 !important; }
.task-status { font-size: .85rem; font-weight: 400; color: var(--muted); }
.links { display: flex; flex-wrap: wrap; gap: .4em 1.2em; margin: .8em 0; }
.actions { display: flex; gap: 10px; margin-top: 1em; }
.empty { margin: 0; }

button {
  font: inherit; font-weight: 700; font-size: .85rem; cursor: pointer; border-radius: 0;
  padding: .35em .9em; border: 2px solid var(--ink); background: var(--paper); color: var(--ink);
}
button.primary { background: var(--ink); color: var(--paper); }
button:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
kbd { font: inherit; font-weight: 500; margin-left: .5em; }
.notice, .banner { border: 2px solid var(--ink); padding: .4em .8em; margin-bottom: 24px; display: flex; justify-content: space-between; align-items: center; gap: 12px; }
footer, .w-status { padding-top: 10px; border-top: 2px solid var(--rule); display: flex; justify-content: space-between; align-items: baseline; gap: 1em; font-size: .85rem; font-weight: 400; color: var(--muted); }
footer { margin-top: auto; }
.cols { margin-bottom: 48px; }
footer b, #w-msg b { font-weight: 500; color: var(--ink); }

/* System page */
pre { font: inherit; font-size: .85rem; font-weight: 400; white-space: pre-wrap; overflow-wrap: anywhere; margin: 0 0 32px; }
table { width: 100%; border-collapse: collapse; font-size: .85rem; font-weight: 400; margin: 0 0 32px; }
th { text-align: left; font-weight: 700; }
th, td { padding: .3em 1ch .3em 0; vertical-align: top; border-bottom: 1px solid var(--rule); }
.sys h2 { margin-top: 0; }
.toggle { display: flex; margin: 0 0 32px; }
.toggle button + button { margin-left: -2px; }

/* Writer: one column of text and a status line. */
#writer { position: fixed; inset: 0; background: var(--paper); z-index: 10; }
.w-scroll { position: absolute; inset: 0 0 5.2rem 0; overflow-y: auto; }
.w-col { max-width: 72ch; margin: 0 auto; padding: 0 24px 40vh; font-size: 1.15rem; line-height: 1.65; }
.w-top { position: sticky; top: 0; z-index: 1; background: var(--paper); margin: 0 -24px; padding: 56px 24px 0; font-size: 1rem; line-height: 1.5; }
.w-head, .w-label { font-size: .78rem; font-weight: 700; text-transform: uppercase; letter-spacing: .1em; padding-bottom: 6px; border-bottom: 2px solid var(--rule); display: flex; justify-content: space-between; gap: 2ch; }
.w-label { margin: 30px 0 22px; line-height: 1.5; }
.w-context { font-size: .95rem; line-height: 1.5; }
.msg + .msg { border-top: 2px solid var(--rule); margin-top: 1.2em; padding-top: 1em; }
.msg-head { font-size: .85rem; font-weight: 400; color: var(--muted); }
.w-up { padding: 4px 0 14px; min-height: 2.6em; font-size: .78rem; font-weight: 400; color: var(--muted); }
.w-wrap { position: relative; }
.sheet {
  display: block; width: 100%; margin: 0; padding: 0; border: 0; outline: none; resize: none; overflow: hidden;
  background: transparent; color: var(--ink); font: inherit;
  white-space: pre-wrap; overflow-wrap: break-word; word-break: normal; tab-size: 4;
}
#w-text { min-height: 40vh; }
.w-mirror { position: absolute; top: 0; left: 0; visibility: hidden; pointer-events: none; }
.w-attach { margin-top: 1.5em; font-size: .85rem; }
.w-attach button { border: 0; padding: 0 .4em; }
.w-status { position: absolute; bottom: 40px; left: max(48px, calc((100% - 1084px) / 2)); right: max(48px, calc((100% - 1084px) / 2)); }
#w-mode { font-weight: 700; color: var(--ink); }
#w-block { position: absolute; width: 1ch; background: var(--cursor); pointer-events: none; }
#writer:not([data-mode="insert"]) #w-text { caret-color: transparent; }
#w-cmd { flex: 1; font: inherit; border: 0; outline: none; background: transparent; color: var(--ink); padding: 0; }
#w-msg { flex: 1; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-weight: 400; color: var(--muted); }
#w-count { font-weight: 400; color: var(--muted); }
.w-status button { font: inherit; font-weight: 400; border: 0; padding: 0; background: none; color: var(--ink); text-decoration: underline; text-underline-offset: 3px; }
.w-status button kbd { display: inline-block; color: var(--muted); }
"""
).replace("__FONT__", FONT_STACK)


JS = r"""
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const HASH = document.body.dataset.hash || '';

  // ------------------------------------------------------------ writer
  const writer = $('writer'), ta = $('w-text'), mirror = $('w-mirror'), scroller = $('w-scroll');
  const modeEl = $('w-mode'), cmdEl = $('w-cmd'), msgEl = $('w-msg'), countEl = $('w-count');
  const attachEl = $('w-attach'), picker = $('w-picker');
  let target = null;       // {key, action, field}
  let attached = [];
  let saveTimer = null, countTimer = null;

  const V = { mode: 'insert', pos: 0, anchor: 0, want: null, count: '', op: null, opN: 0, wait: null,
              reg: { text: '', lw: false }, undo: [], redo: [] };
  const T = () => ta.value;
  const ls = (p) => (p <= 0 ? 0 : T().lastIndexOf('\n', p - 1) + 1);
  const le = (p) => { const i = T().indexOf('\n', p); return i < 0 ? T().length : i; };
  const clampN = (p) => {
    p = Math.max(0, Math.min(p, T().length));
    const e = le(p), s = ls(p);
    return p >= e && e > s ? e - 1 : p;
  };
  const fnb = (p) => { let i = ls(p); const e = le(p); while (i < e && /[ \t]/.test(T()[i])) i++; return i; };
  const lineN = (n) => { let s = 0; for (let i = 1; i < n; i++) { const e = le(s); if (e >= T().length) break; s = e + 1; } return s; };
  const lineDown = (p, n) => { let q = p; for (let i = 0; i < n; i++) { const e = le(q); if (e >= T().length) break; q = e + 1; } return q; };

  const HINTS = '<b>esc</b> normal · <b>:w</b> save · <b>:q</b> back';
  let msgNow = null;
  function msg(s) {
    if (s === msgNow) return;
    msgNow = s;
    if (s) msgEl.textContent = s; else msgEl.innerHTML = HINTS;
  }
  function grow() { ta.style.height = 'auto'; ta.style.height = ta.scrollHeight + 'px'; }
  function changed() {
    grow();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(stash, 800);
    clearTimeout(countTimer);
    countTimer = setTimeout(() => {
      const w = (T().trim().match(/\S+/g) || []).length;
      countEl.textContent = w ? w + (w === 1 ? ' word' : ' words') : '';
    }, 1500);
  }
  // `saved` is the draft as of the last :w. Unsaved typing is stashed separately so a crash
  // or reload loses nothing, but :q! can still throw it away.
  let saved = '';
  const dirty = () => T() !== saved;
  function stash() {
    if (!target) return;
    if (dirty()) localStorage.setItem(target.key + ':unsaved', T()); else localStorage.removeItem(target.key + ':unsaved');
  }
  function saveDraft() {
    if (!target) return;
    clearTimeout(saveTimer);
    saved = T();
    if (saved.trim()) localStorage.setItem(target.key, saved); else localStorage.removeItem(target.key);
    localStorage.removeItem(target.key + ':unsaved');
  }
  function setText(v) { ta.value = v; changed(); }
  function edit(a, b, s) { const t = T(); setText(t.slice(0, a) + s + t.slice(b)); }
  function snap() { V.undo.push({ v: T(), p: V.pos }); if (V.undo.length > 300) V.undo.shift(); V.redo = []; }
  function undo() { if (!V.undo.length) return; V.redo.push({ v: T(), p: V.pos }); const s = V.undo.pop(); setText(s.v); V.pos = clampN(s.p); }
  function redo() { if (!V.redo.length) return; V.undo.push({ v: T(), p: V.pos }); const s = V.redo.pop(); setText(s.v); V.pos = clampN(s.p); }
  function clip(s) { try { navigator.clipboard.writeText(s).catch(() => {}); } catch (_) {} }

  // Jump-scroll: only move the page when the caret leaves the comfortable band,
  // then put it a third of the way down. Far fewer repaints than line-by-line.
  function reveal() {
    const pos = V.mode === 'insert' ? ta.selectionStart : V.pos;
    mirror.textContent = T().slice(0, pos);
    const m = document.createElement('span');
    m.textContent = '​';
    mirror.appendChild(m);
    const lh = m.offsetHeight || 30;
    const y = mirror.parentElement.offsetTop + m.offsetTop;
    // An empty line has no character to select, so normal mode draws its own block there.
    const blk = $('w-block'), onEmpty = V.mode === 'normal' && V.pos >= le(V.pos);
    blk.hidden = !onEmpty;
    if (onEmpty) { blk.style.left = m.offsetLeft + 'px'; blk.style.top = m.offsetTop + 'px'; blk.style.height = lh + 'px'; }
    const top = scroller.scrollTop, h = scroller.clientHeight, topH = $('w-top').offsetHeight;
    if (y < top + topH + lh || y + lh * 2 > top + h) scroller.scrollTop = Math.max(0, y - h / 3);
  }

  const canArchive = () => V.mode === 'normal' && !V.op && !V.wait && !V.count && !T().trim() && !attached.length && !!(openItem && openItem.querySelector('form.js-archive'));
  function show() {
    const len = T().length;
    let label = V.mode.toUpperCase();
    if (V.mode === 'insert') ta.setSelectionRange(V.pos, V.pos);
    else if (V.mode === 'normal') ta.setSelectionRange(V.pos, V.pos < le(V.pos) ? V.pos + 1 : V.pos);
    else if (V.mode === 'visual' || V.mode === 'vline') {
      const a = Math.min(V.anchor, V.pos), b = Math.max(V.anchor, V.pos);
      if (V.mode === 'vline') { ta.setSelectionRange(ls(a), le(b)); label = 'V-LINE'; }
      else ta.setSelectionRange(a, Math.min(b + 1, len));
    }
    if (modeEl.textContent !== label) modeEl.textContent = label;
    // The command line replaces the mode label, vim-style, so ':' and what you type sit together.
    modeEl.hidden = V.mode === 'cmd';
    writer.dataset.mode = V.mode;
    // Each button is shown only while its key works: e archives from normal mode on an empty
    // reply (otherwise e is the word motion); shift-enter sends whatever has been written.
    const has = !!T().trim() || attached.length > 0;
    $('w-archive').hidden = !canArchive();
    $('w-send').hidden = V.mode === 'cmd' || !has;
    cmdEl.hidden = V.mode !== 'cmd';
    msgEl.hidden = V.mode === 'cmd';
    if (V.mode === 'cmd') { cmdEl.focus(); cmdEl.setSelectionRange(cmdEl.value.length, cmdEl.value.length); } else if (document.activeElement !== ta) ta.focus({ preventScroll: true });
    reveal();
  }

  function cls(i, big) {
    const ch = T()[i];
    if (ch === undefined || /\s/.test(ch)) return 0;
    if (big) return 1;
    return /[\p{L}\p{N}_]/u.test(ch) ? 1 : 2;
  }
  function mW(p, big) { const n = T().length; let i = p; const c = cls(i, big); if (c) while (i < n && cls(i, big) === c) i++; while (i < n && cls(i, big) === 0) i++; return i; }
  function mE(p, big) { const n = T().length; let i = p + 1; while (i < n && cls(i, big) === 0) i++; if (i >= n) return Math.max(n - 1, 0); const c = cls(i, big); while (i + 1 < n && cls(i + 1, big) === c) i++; return i; }
  function mB(p, big) { let i = p - 1; while (i > 0 && cls(i, big) === 0) i--; if (i <= 0) return 0; const c = cls(i, big); while (i > 0 && cls(i - 1, big) === c) i--; return i; }
  function vert(p, d) {
    if (V.want === null) V.want = p - ls(p);
    let s = ls(p);
    for (let i = 0; i < Math.abs(d); i++) {
      if (d > 0) { const e = le(s); if (e >= T().length) break; s = e + 1; }
      else { if (s === 0) break; s = ls(s - 1); }
    }
    return Math.min(s + V.want, le(s));
  }
  function para(p, dir) {
    const n = T().length; let s = ls(p);
    if (dir > 0) { let e = le(s); while (e < n) { s = e + 1; e = le(s); if (e === s) return s; } return n; }
    while (s > 0) { s = ls(s - 1); if (le(s) === s) return s; }
    return 0;
  }

  // Resolve a motion key. Calls then({pos, linewise, incl, keep, word}); returns false if k is not a motion.
  function motion(k, n, then) {
    const c = n || 1, p = V.pos, len = T().length;
    const rep = (f) => { let q = p; for (let i = 0; i < c; i++) q = f(q); return q; };
    switch (k) {
      case 'h': case 'ArrowLeft': case 'Backspace': then({ pos: rep((q) => Math.max(ls(q), q - 1)) }); return true;
      case 'l': case 'ArrowRight': case ' ': then({ pos: rep((q) => Math.min(le(q), q + 1)) }); return true;
      case 'j': case 'ArrowDown': case 'Enter': then({ pos: vert(p, c), linewise: true, keep: true }); return true;
      case 'k': case 'ArrowUp': then({ pos: vert(p, -c), linewise: true, keep: true }); return true;
      case 'w': case 'W': then({ pos: rep((q) => mW(q, k === 'W')), word: true }); return true;
      case 'e': case 'E': then({ pos: rep((q) => mE(q, k === 'E')), incl: true }); return true;
      case 'b': case 'B': then({ pos: rep((q) => mB(q, k === 'B')) }); return true;
      case '0': case 'Home': then({ pos: ls(p) }); return true;
      case '^': case '_': then({ pos: fnb(p) }); return true;
      case '$': case 'End': then({ pos: le(p) }); return true;
      case 'G': then({ pos: n ? lineN(n) : ls(len), linewise: true }); return true;
      case '}': then({ pos: rep((q) => para(q, 1)) }); return true;
      case '{': then({ pos: rep((q) => para(q, -1)) }); return true;
      case 'g': V.wait = (k2) => { if (k2 === 'g') then({ pos: lineN(n || 1), linewise: true }); }; return true;
      case 'f': case 'F': case 't': case 'T':
        V.wait = (ch) => {
          if (ch.length !== 1) return;
          const fwd = k === 'f' || k === 't', s = ls(p), e = le(p);
          let q = p;
          for (let i = 0; i < c; i++) {
            if (!fwd && q === 0) return;
            const j = fwd ? T().indexOf(ch, q + 1) : T().lastIndexOf(ch, q - 1);
            if (j < 0 || j >= e || j < s) return;
            q = j;
          }
          if (k === 't') q -= 1;
          if (k === 'T') q += 1;
          then({ pos: q, incl: fwd });
        };
        return true;
    }
    return false;
  }

  function ins(pos, noSnap) { if (!noSnap) snap(); V.pos = pos; V.mode = 'insert'; }

  function applyOp(op, a, b, lw) {
    const t = T();
    if (lw) {
      const s = ls(a), e = le(b);
      V.reg = { text: t.slice(s, e) + '\n', lw: true };
      clip(t.slice(s, e));
      if (op === 'y') { V.mode = 'normal'; V.pos = clampN(V.pos); return; }
      snap();
      if (op === 'd') {
        let ds = s, de = e + 1;
        if (e >= t.length) { de = t.length; ds = Math.max(0, s - 1); }
        edit(ds, de, '');
        V.mode = 'normal';
        V.pos = clampN(fnb(Math.min(s, T().length)));
      } else { edit(s, e, ''); ins(s, true); }
      return;
    }
    if (a === b) { if (op === 'c') ins(a); return; }
    V.reg = { text: t.slice(a, b), lw: false };
    clip(V.reg.text);
    if (op === 'y') { V.mode = 'normal'; V.pos = clampN(a); return; }
    snap();
    edit(a, b, '');
    if (op === 'd') { V.mode = 'normal'; V.pos = clampN(a); } else ins(a, true);
  }

  function textObj(o, around) {
    const p = V.pos, t = T();
    if (o === 'w' || o === 'W') {
      const big = o === 'W', s = ls(p), e = le(p);
      if (s === e) return null;
      const c = cls(p, big);
      const same = (i) => (c === 0 ? /[ \t]/.test(t[i]) : cls(i, big) === c);
      let a = p, b = p + 1;
      while (a > s && same(a - 1)) a--;
      while (b < e && same(b)) b++;
      if (around) {
        const b0 = b;
        while (b < e && /[ \t]/.test(t[b])) b++;
        if (b === b0) while (a > s && /[ \t]/.test(t[a - 1])) a--;
      }
      return [a, b, false];
    }
    if (o === 'p') {
      const blank = (q) => le(q) === ls(q);
      const kind = blank(p);
      let a = ls(p), b = p;
      while (a > 0 && blank(a - 1) === kind) a = ls(a - 1);
      while (le(b) < t.length && blank(le(b) + 1) === kind) b = le(b) + 1;
      if (around) while (le(b) < t.length && blank(le(b) + 1) !== kind) b = le(b) + 1;
      return [a, b, true];
    }
    return null;
  }

  function opKey(k, n) {
    const op = V.op, has = n || V.opN, total = (V.opN || 1) * (n || 1), p = V.pos;
    V.op = null; V.opN = 0;
    if (k === op) { applyOp(op, p, lineDown(p, total - 1), true); return; }
    if (k === 'i' || k === 'a') {
      V.wait = (o) => { const r = textObj(o, k === 'a'); if (r) applyOp(op, r[0], r[1], r[2]); };
      return;
    }
    let kk = k;
    if (op === 'c' && (k === 'w' || k === 'W') && cls(p, k === 'W') !== 0) kk = k === 'w' ? 'e' : 'E';
    motion(kk, has ? total : 0, (m) => {
      let a = Math.min(p, m.pos), b = Math.max(p, m.pos);
      if (m.linewise) { applyOp(op, a, b, true); return; }
      if (m.word) { const e = le(p); if (b > e && p < e) b = e; }
      if (m.incl && m.pos >= p) b += 1;
      applyOp(op, a, b, false);
    });
  }

  function paste(before, c) {
    if (!V.reg.text) return;
    snap();
    const s = V.reg.text.repeat(c), p = V.pos;
    if (V.reg.lw) {
      if (before) { const a = ls(p); edit(a, a, s); V.pos = clampN(fnb(a)); }
      else {
        const e = le(p);
        if (e >= T().length) edit(e, e, '\n' + s.slice(0, -1)); else edit(e + 1, e + 1, s);
        V.pos = clampN(fnb(e + 1));
      }
    } else {
      const a = before ? p : Math.min(p + 1, le(p));
      edit(a, a, s);
      V.pos = clampN(a + s.length - 1);
    }
  }

  function normalKey(k, n) {
    if (motion(k, n, (m) => { if (!m.keep) V.want = null; V.pos = clampN(m.pos); })) return;
    V.want = null;
    const c = n || 1, p = V.pos, e = le(p), s = ls(p);
    switch (k) {
      case 'i': ins(p); break;
      case 'a': ins(Math.min(p + 1, e)); break;
      case 'I': ins(fnb(p)); break;
      case 'A': ins(e); break;
      case 'o': snap(); edit(e, e, '\n'); ins(e + 1, true); break;
      case 'O': snap(); edit(s, s, '\n'); ins(s, true); break;
      case 'x': if (p < e) applyOp('d', p, Math.min(p + c, e), false); break;
      case 'X': if (p > s) applyOp('d', Math.max(s, p - c), p, false); break;
      case 's': applyOp('c', p, Math.min(p + c, e), false); break;
      case 'S': applyOp('c', p, lineDown(p, c - 1), true); break;
      case 'D': applyOp('d', p, e, false); break;
      case 'C': applyOp('c', p, e, false); break;
      case 'Y': applyOp('y', p, lineDown(p, c - 1), true); break;
      case 'd': case 'c': case 'y': V.op = k; V.opN = n; break;
      case 'p': paste(false, c); break;
      case 'P': paste(true, c); break;
      case 'u': for (let i = 0; i < c; i++) undo(); break;
      case 'J':
        if (e < T().length) {
          snap();
          let b = e + 1; while (/[ \t]/.test(T()[b] || '')) b++;
          edit(e, b, ' '); V.pos = e;
        }
        break;
      case 'r':
        V.wait = (ch) => { if (ch.length === 1 && p < e) { snap(); edit(p, p + 1, ch); } };
        break;
      case '~':
        if (p < e) {
          snap();
          const ch = T()[p], up = ch.toUpperCase();
          edit(p, p + 1, ch === up ? ch.toLowerCase() : up);
          V.pos = clampN(p + 1);
        }
        break;
      case 'v': V.anchor = p; V.mode = 'visual'; break;
      case 'V': V.anchor = p; V.mode = 'vline'; break;
      case ':': V.mode = 'cmd'; cmdEl.value = ':'; break;
      case 'Z': V.wait = (k2) => { if (k2 === 'Z') { saveDraft(); closeWriter(); } }; break;
    }
  }

  function visualKey(k, n) {
    const lw = V.mode === 'vline';
    if (k === 'Escape' || (k === 'v' && !lw) || (k === 'V' && lw)) { V.mode = 'normal'; return; }
    if (k === 'v') { V.mode = 'visual'; return; }
    if (k === 'V') { V.mode = 'vline'; return; }
    if (k === 'o') { const a = V.anchor; V.anchor = V.pos; V.pos = a; return; }
    if (motion(k, n, (m) => { if (!m.keep) V.want = null; V.pos = clampN(m.pos); })) return;
    const op = { d: 'd', x: 'd', y: 'y', c: 'c', s: 'c' }[k];
    if (!op) return;
    const a = Math.min(V.anchor, V.pos), b = Math.max(V.anchor, V.pos);
    V.pos = a; V.mode = 'normal';
    applyOp(op, a, lw ? b : Math.min(b + 1, T().length), lw);
  }

  function vimKey(k) {
    if (V.wait) { const w = V.wait; V.wait = null; if (k !== 'Escape') w(k); show(); return; }
    if (/^[1-9]$/.test(k) || (k === '0' && V.count)) { V.count += k; return; }
    const n = V.count ? parseInt(V.count, 10) : 0;
    V.count = '';
    msg('');
    if (k === 'Escape') { V.op = null; V.opN = 0; if (V.mode !== 'normal') V.mode = 'normal'; show(); return; }
    if (V.mode === 'normal') { if (V.op) opKey(k, n); else normalKey(k, n); }
    else visualKey(k, n);
    show();
  }

  ta.addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (e.shiftKey && e.key === 'Enter') { e.preventDefault(); send(); return; }
    if (V.mode === 'insert') {
      if (e.key === 'Escape' || (e.ctrlKey && e.key === '[')) {
        e.preventDefault();
        const p = ta.selectionStart;
        V.pos = clampN(Math.max(ls(p), p - 1)); V.mode = 'normal'; V.want = null;
        show();
      }
      return;
    }
    if (e.metaKey || e.altKey) return;
    if (e.ctrlKey) {
      if (e.key === 'u' || e.key === 'd') {
        e.preventDefault();
        scroller.scrollTop += (e.key === 'd' ? 1 : -1) * Math.round(scroller.clientHeight * 0.8);
      }
      else if (e.key === 'r') { e.preventDefault(); redo(); show(); }
      else if (e.key === '[') { e.preventDefault(); vimKey('Escape'); }
      return;
    }
    if (['Shift', 'Control', 'Alt', 'Meta', 'CapsLock', 'Dead', 'Tab'].includes(e.key)) return;
    e.preventDefault();
    if (e.key === 'e' && canArchive()) { $('w-archive').click(); return; }
    // k on the first line keeps going up into the original message; j comes back down.
    if (V.mode === 'normal' && !V.op && !V.wait && !V.count) {
      const step = Math.round(scroller.clientHeight * 0.4);
      if (e.key === 'k' && (browsing || ls(V.pos) === 0) && scroller.scrollTop > 0) {
        browsing = true;
        scroller.scrollTop = Math.max(0, scroller.scrollTop - step);
        return;
      }
      if (e.key === 'j' && browsing) {
        scroller.scrollTop = Math.min(homeTop, scroller.scrollTop + step);
        if (scroller.scrollTop >= homeTop) browsing = false;
        return;
      }
    }
    browsing = false;
    vimKey(e.key);
  });
  ta.addEventListener('beforeinput', (e) => {
    if (V.mode !== 'insert' && !/^insertFrom(Paste|Drop)/.test(e.inputType || '')) e.preventDefault();
  });
  ta.addEventListener('input', () => {
    changed();
    if (V.mode === 'insert') reveal(); else { V.pos = clampN(ta.selectionStart); show(); }
  });
  ta.addEventListener('mouseup', () => setTimeout(() => {
    if (V.mode === 'insert' || V.mode === 'cmd') return;
    const a = ta.selectionStart, b = ta.selectionEnd;
    if (a === b) { V.mode = 'normal'; V.pos = clampN(a); }
    else { V.mode = 'visual'; V.anchor = a; V.pos = b - 1; }
    show();
  }, 0));

  cmdEl.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' || (e.key === 'Backspace' && cmdEl.value.length <= 1)) { e.preventDefault(); V.mode = 'normal'; show(); return; }
    if (e.key !== 'Enter') return;
    e.preventDefault();
    const c = cmdEl.value.replace(/^:/, '').trim();
    V.mode = 'normal';
    if (c === 'w') { saveDraft(); show(); msg('Draft saved'); return; }
    if (c === 'wq' || c === 'x') { saveDraft(); closeWriter(); return; }
    if (c === 'q') {
      if (!dirty()) { closeWriter(); return; }
      show(); msg('No write since last change (:wq to save, :q! to discard)'); return;
    }
    if (c === 'q!') { clearTimeout(saveTimer); localStorage.removeItem(target.key + ':unsaved'); closeWriter(); return; }
    if (c === 'send') { show(); send(); return; }
    if (c === 'a' || c === 'attach') { show(); picker.click(); return; }
    if (/^\d+$/.test(c)) { V.pos = clampN(lineN(parseInt(c, 10))); show(); return; }
    show();
    if (c) msg('Not a command: ' + c);
  });

  // attachments (paste / drop / :attach)
  function renderAttached() {
    attachEl.textContent = '';
    attached.forEach((a, idx) => {
      const line = document.createElement('div');
      line.textContent = '+ ' + a.name + ' ';
      const rm = document.createElement('button');
      rm.type = 'button'; rm.textContent = 'remove';
      rm.onclick = () => { attached.splice(idx, 1); renderAttached(); ta.focus(); };
      line.appendChild(rm);
      attachEl.appendChild(line);
    });
    if (!writer.hidden) show();
  }
  async function handleFiles(files) {
    for (const f of Array.from(files || [])) {
      const name = f.name || ('pasted-' + Date.now() + '.' + ((f.type || 'image/png').split('/')[1] || 'bin'));
      msg('Uploading ' + name);
      try {
        const r = await fetch('/api/upload', {
          method: 'POST',
          headers: { 'X-Filename': encodeURIComponent(name), 'Content-Type': f.type || 'application/octet-stream' },
          body: f,
        });
        const d = await r.json();
        if (!r.ok || !d.ok) throw new Error(d.error || 'upload failed');
        attached.push(d);
        msg('Attached ' + d.name);
      } catch (err) { msg('Upload failed: ' + err.message); }
      renderAttached();
    }
  }
  const filesFrom = (dt) => (dt && dt.items ? Array.from(dt.items).filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean) : []);
  writer.addEventListener('paste', (e) => { const fs = filesFrom(e.clipboardData); if (fs.length) { e.preventDefault(); handleFiles(fs); } });
  writer.addEventListener('dragover', (e) => e.preventDefault());
  writer.addEventListener('drop', (e) => { e.preventDefault(); if (e.dataTransfer) handleFiles(e.dataTransfer.files); });
  picker.addEventListener('change', () => { handleFiles(picker.files); picker.value = ''; ta.focus(); });

  function openWriter(t, heading, contextHtml, reading) {
    target = t;
    attached = []; renderAttached();
    $('w-subject').textContent = heading;
    const ctx = $('w-context');
    ctx.innerHTML = contextHtml || '';
    ctx.hidden = !contextHtml;
    writer.hidden = false;
    document.body.style.overflow = 'hidden';
    saved = localStorage.getItem(t.key) || '';
    const unsaved = localStorage.getItem(t.key + ':unsaved');
    const draft = unsaved !== null ? unsaved : saved;
    ta.value = draft;
    grow();
    countEl.textContent = '';
    Object.assign(V, { mode: reading ? 'normal' : 'insert', pos: reading ? 0 : draft.length, anchor: 0, want: null, count: '', op: null, opN: 0, wait: null, undo: [{ v: draft, p: 0 }], redo: [] });
    msgNow = null;
    msg(unsaved !== null ? 'Unsaved draft restored' : '');
    // The full original sits above the sheet. A long one opens on its last few lines;
    // esc then k walks back up through it (see the keydown handler).
    const n = ctx.querySelectorAll('.msg').length;
    $('w-n').textContent = n > 1 ? n + ' messages' : '';
    const topH = $('w-top').offsetHeight;
    const long = !!contextHtml && ctx.offsetHeight > (scroller.clientHeight - topH) * 0.4;
    browsing = false;
    ta.focus({ preventScroll: true });
    show();
    homeTop = long ? Math.max(0, ctx.offsetTop + ctx.offsetHeight - topH - Math.round(scroller.clientHeight * 0.3)) : 0;
    scroller.scrollTop = homeTop;
    above();
  }
  // "↑ 14 lines above, 2 earlier messages": what is currently scrolled out of sight above.
  function above() {
    const ctx = $('w-context'), up = $('w-up');
    const edge = scroller.scrollTop + $('w-top').offsetHeight;
    const lines = Math.round(Math.max(0, edge - ctx.offsetTop) / (parseFloat(getComputedStyle(ctx).lineHeight) || 26));
    const earlier = Array.from(ctx.querySelectorAll('.msg')).filter((m) => m.offsetTop + m.offsetHeight <= edge).length;
    let s = '';
    if (!ctx.hidden && lines > 0) {
      s = '↑ ' + lines + ' line' + (lines === 1 ? '' : 's') + ' above';
      if (earlier) s += ', ' + earlier + ' earlier message' + (earlier === 1 ? '' : 's');
    }
    if (up.textContent !== s) up.textContent = s;
  }
  function closeWriter() {
    clearTimeout(saveTimer);
    stash();
    writer.hidden = true;
    document.body.style.overflow = '';
    target = null;
    if (lastRow && document.contains(lastRow)) lastRow.focus();
  }
  let sending = false, browsing = false, homeTop = 0;
  async function send() {
    if (sending || !target) return;
    const text = T().trim();
    if (!text && !attached.length) { msg('Nothing to send'); return; }
    sending = true;
    msg('Sending');
    try {
      const body = new URLSearchParams();
      body.set(target.field, text);
      body.set('attachments', JSON.stringify(attached.map((a) => a.path)));
      body.set('next', location.pathname + location.search);
      const r = await fetch(target.action, { method: 'POST', body });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      clearTimeout(saveTimer);
      localStorage.removeItem(target.key);
      localStorage.removeItem(target.key + ':unsaved');
      location.replace(r.redirected ? r.url : '/');
    } catch (err) {
      sending = false;
      msg('Not sent (' + err.message + '). Your draft is saved.');
    }
  }
  $('w-send').addEventListener('click', send);
  scroller.addEventListener('scroll', above);

  // ------------------------------------------------------------ home
  let lastRow = null;
  const rows = () => Array.from(document.querySelectorAll('.row'));
  const currentRow = () => (document.activeElement && document.activeElement.classList.contains('row') ? document.activeElement : null);
  const currentItem = () => {
    const r = currentRow();
    return r && r.closest('.item');
  };
  let openItem = null;
  function reply(item, reading) {
    if (!item) return;
    openItem = item;
    lastRow = item.querySelector('.row');
    const memo = item.querySelector('.memo'), thread = item.querySelector('.thread');
    openWriter(
      { key: 'cos_draft:reply:' + item.dataset.id, action: '/inbox/' + item.dataset.id + '/reply', field: 'reply' },
      item.dataset.subject,
      (thread ? thread.innerHTML : '') + (memo ? '<div class="msg">' + memo.innerHTML + '</div>' : ''),
      reading
    );
  }
  function move(delta, abs) {
    const all = rows();
    if (!all.length) return;
    let i = all.indexOf(currentRow());
    i = abs !== undefined ? abs : (i < 0 ? 0 : Math.max(0, Math.min(all.length - 1, i + delta)));
    if (i < 0) i = all.length + i;
    all[i].focus({ preventScroll: true });
    all[i].scrollIntoView({ block: 'nearest' });
  }
  for (const d of document.querySelectorAll('details')) {
    d.addEventListener('toggle', () => {
      if (!d.open) return;
      for (const o of document.querySelectorAll('details[open]')) if (o !== d) o.open = false;
      d.scrollIntoView({ block: 'nearest' });
    });
  }
  // The inbox is a list of titles. Enter (or a click) opens the thread to read; r opens it ready to reply.
  for (const r of document.querySelectorAll('.item > .row')) r.addEventListener('click', () => reply(r.closest('.item'), true));
  const itemHints = $('item-hints');
  const syncHints = () => {
    const it = currentItem(), off = !it;
    if (itemHints.hidden !== off) itemHints.hidden = off;
    if (it) $('archive-hint').hidden = !it.querySelector('form.js-archive');
  };
  // Projects open their own page of conversations.
  for (const r of document.querySelectorAll('.row[data-href]')) r.addEventListener('click', () => { location.href = r.dataset.href; });
  document.addEventListener('focusin', syncHints);
  document.addEventListener('focusout', () => setTimeout(syncHints, 0));
  function archive(item) {
    const f = item && item.querySelector('form.js-archive');
    if (!f) return;
    const next = document.createElement('input');
    next.type = 'hidden'; next.name = 'next'; next.value = location.pathname + location.search;
    f.appendChild(next);
    f.submit();
  }
  $('w-archive').addEventListener('click', () => { if (openItem) archive(openItem); });

  // A notice stays until dismissed; the address is cleaned up front so a reload does not bring it back.
  if (location.search.includes('notice=')) {
    const q = new URLSearchParams(location.search);
    q.delete('notice');
    history.replaceState(null, '', location.pathname + (q.toString() ? '?' + q : ''));
  }
  function dismissNotice() { const n = $('notice'); if (!n) return false; n.remove(); return true; }
  if ($('notice-x')) $('notice-x').addEventListener('click', dismissNotice);

  let prefix = '';
  document.addEventListener('keydown', (e) => {
    if (!writer.hidden || e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return;
    if (e.key === 'Escape') {
      const openDetails = document.querySelectorAll('details[open]');
      if (openDetails.length) {
        e.preventDefault();
        for (const o of openDetails) o.open = false;
        return;
      }
    }
    const tag = e.target && e.target.tagName;
    if (tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'BUTTON') return;
    const k = e.key, was = prefix;
    prefix = '';
    const eat = () => e.preventDefault();
    if (was === 'g' && k === 'g') { eat(); move(0, 0); return; }
    switch (k) {
      case 'Enter': {
        const item = currentItem(), row = currentRow();
        if (item) { eat(); reply(item, true); }
        else if (row && row.dataset.href) { eat(); location.href = row.dataset.href; }
        break;
      }
      case '1': case '2': case '3': case '4': case '5': case '6': case '7': case '8': case '9': {
        const r = document.querySelectorAll('.item > .row')[parseInt(k, 10) - 1];
        if (r) { eat(); r.focus({ preventScroll: true }); r.scrollIntoView({ block: 'nearest' }); }
        break;
      }
      case 'j': case 'ArrowDown': eat(); move(1); break;
      case 'k': case 'ArrowUp': eat(); move(-1); break;
      case 'G': eat(); move(0, -1); break;
      case 'g': prefix = k; break;
      case 'h': case 'l': {
        if (document.body.dataset.back) break;  // a project page has one column
        const first = document.querySelector((k === 'h' ? '#inbox' : '#areas') + ' .row');
        if (first) { eat(); first.focus(); }
        break;
      }
      case 'Escape': {
        if (dismissNotice()) break;
        // On a project page esc goes back home; on home it drops the cursor bar.
        if (document.body.dataset.back) { location.href = document.body.dataset.back; break; }
        const r = currentRow(); if (r) r.blur();
        break;
      }
      case 'r': if (currentItem()) { eat(); reply(currentItem()); } break;
      case 'e': {
        if (currentItem()) { eat(); archive(currentItem()); }
        break;
      }
    }
  });

  // ------------------------------------------------------------ quiet refresh
  const interacting = () => !writer.hidden || !!document.querySelector('details[open]');
  let lastStatus = null;
  async function poll() {
    try {
      const r = await fetch('/api/activity');
      if (!r.ok) return;
      const d = await r.json();
      const busy = (d.running_count || 0) > 0;
      const text = d.status_text || (busy ? 'Working' : 'All quiet');
      const sig = (busy ? '1' : '0') + text;
      if (lastStatus !== null && sig !== lastStatus) {
        const el = $('status');
        if (el) {
          el.textContent = '';
          const mark = document.createElement('span');
          mark.className = 'mark' + (busy ? ' busy' : '');
          const label = document.createElement('span');
          label.textContent = text;
          el.append(mark, label);
        }
      }
      lastStatus = sig;
      const n = (d.unread_items || []).length;
      const title = n > 0 ? '(' + n + ') Chief of Staff' : 'Chief of Staff';
      if (document.title !== title) document.title = title;
      if (d.content_hash && d.content_hash !== HASH) {
        if (!interacting()) location.reload(); else $('banner').hidden = false;
      }
    } catch (_) {}
  }
  setInterval(poll, 15000);
  poll();

  const first = rows()[0];
  if (first) first.focus({ preventScroll: true });
})();
"""


# Runs in <head> on every page so the theme is set before first paint (no flash on e-paper).
THEME_JS = """(function(){try{var p=new URLSearchParams(location.search).get('ink');if(p)localStorage.setItem('cos_ink',p);var i=localStorage.getItem('cos_ink');if(i==='lcd')i='regular';if(i&&i!=='mono')document.documentElement.dataset.ink=i;}catch(e){}})();"""
