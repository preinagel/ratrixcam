"use strict";

// ratrixcam passive viewer. Reads the temp folder that serve.py exposes at /temp/ and shows
// the camera stills and the run accounting. Never writes anything. Stop, and the answers to the
// questions of a stop, go to the camera program's own control server (ratrixcam_control.py).

const TEMP = "/temp/";
const METADATA_DIR = "ratrixcam_run_metadata";
const STILLS_DIR = "status";
const STATUS_FILENAME = "ratrixcam_status.json"; // written by the camera program (ratrixcam_status.py)
const CONTROL_FILENAME = "ratrixcam_control.json"; // the control server's port and token (ratrixcam_control.py)
const OFFLINE_IMAGE ="offline_status.png";

// camera positions on the display: A B | E F over C D | G H; grid column 2 is the gap
const POSITIONS = { A: [0, 0], B: [0, 1], E: [0, 3], F: [0, 4], C: [1, 0], D: [1, 1], G: [1, 3], H: [1, 4] };
const GAP_COL = 2;

// sizing, as fractions of the tile width
const TILE_GAP = 0.025;
const BLOCK_GAP = 0.09;
const TITLE_FONT = 0.05; // clamped to 9..18 px
const ACCOUNTING_ROWS = 4; // rows in the accounting table (two columns)
const ACCOUNTING_FONT_MIN = 11, ACCOUNTING_FONT_MAX = 20;
const ACCOUNTING_MAX_SHARE = 0.22; // of the window height, at most, for the accounting table

// save-drive warning thresholds, on the expected recording time left
const WARN_S = 24 * 3600; // orange (warn): space for less than a day
const ALARM_S = 3600; // red (alarm): space for less than an hour

// the status file is written once per preview_interval; older than this many of
// them, its drive figures are stale
const STALE_INTERVALS = 2;

const CONTROL_INTERVAL_MS = 1000; // between two looks at the control server's state
const CONTROL_TIMEOUT_MS = 5000; // it answers from memory: slower than this, it is not there
const OTHER_WAYS = "use the ratrixcam window, or Ctrl-C in the terminal";

const LAST = "/last/"; // serve.py keeps the last status file it served, for after cleanup

const state = {
  config: null,
  configName: null,
  configCandidates: [],
  cameras: [], // {name, position, tile, stillMtime, lastSeen, offline}
  status: null, // last good status file contents
  statusWritten: null, // Date from its "written" field
  runStarted: null, // Date
  layout: "strict",
  tempSeen: false, // the temp folder has answered at least once
  tempGone: null, // Date the temp folder disappeared, or null
  shutdown: null, // {kind: "stopping" | "aborted" | "ended" | "silent", since: Date, message}
  lastTried: false, // /last/ was tried once, because the temp folder was never seen
  runId: null, // from the first status file read
  control: null, // contents of the control file: {run_id, port, token}
  controlTried: false, // the control file was looked for at least once
  launcher: null, // the control server's last answer to GET /state; null while it gives none
  polling: false, // a GET /state is under way
  sending: false, // a stop or an answer is under way
  sent: 0, // how many were sent: a state asked for before the last one is out of date
  confirming: false, // Stop was pressed and waits for its confirmation
  stopError: "", // why the last stop or answer did not get through
};

// ---------- fetch helpers ----------

async function fetchJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json();
}

async function listDir(rel) {
  const data = await fetchJSON(TEMP + rel + (rel === "" || rel.endsWith("/") ? "" : "/"));
  return data.entries || [];
}

// ---------- formatting ----------

const pad2 = (n) => String(n).padStart(2, "0");
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function fmtDate(d) {
  return `${DAYS[d.getDay()]}, ${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}`;
}

function fmtHM(d) {
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function fmtHMS(d) {
  return `${fmtHM(d)}:${pad2(d.getSeconds())}`;
}

// a time of an event: today as clock(d) gives it, any other day as date and
// time to the minute
function fmtWhen(d, clock = fmtHM, now = new Date()) {
  if (d.toDateString() === now.toDateString()) return clock(d);
  return `${MONTHS[d.getMonth()]} ${d.getDate()} ${fmtHM(d)}`;
}

function fmtDHM(seconds) {
  if (seconds == null || !isFinite(seconds)) return "";
  seconds = Math.max(0, seconds);
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  return `${days} d ${hours} h ${mins} min`;
}

// minutes and seconds, for the seconds counted during a shutdown
function fmtElapsed(seconds) {
  seconds = Math.max(0, Math.floor(seconds));
  return `${Math.floor(seconds / 60)}:${pad2(seconds % 60)}`;
}

// at most three digits, in the unit that makes that possible
function fmtBytes(bytes) {
  if (bytes == null || !isFinite(bytes)) return "";
  const units = ["bytes", "kB", "MB", "GB", "TB", "PB"];
  let v = bytes, i = 0;
  while (v >= 999.5 && i < units.length - 1) { v /= 1000; i++; }
  if (i === 0) return `${Math.round(v)} bytes`;
  return `${v >= 99.5 ? v.toFixed(0) : v >= 9.95 ? v.toFixed(1) : v.toFixed(2)} ${units[i]}`;
}

// "2026-11-02 09:41:39.803" or ISO "2026-11-02T09:41:39" (local time) -> Date
function parseLocalTime(text) {
  if (!text) return null;
  const m = String(text).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?/);
  if (!m) return null;
  return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], m[7] ? +m[7].slice(0, 3).padEnd(3, "0") : 0);
}

// a path for reading at a glance: the home folder prefix dropped, long paths cut to their tail
function shortPath(path) {
  if (!path) return "";
  let s = String(path).replace(/\/+$/, "").replace(/^\/Users\/[^/]+\//, "");
  const parts = s.split("/").filter(Boolean);
  if (parts.length > 3) s = "…/" + parts.slice(-2).join("/");
  return s || path;
}

// ---------- config ----------

function looksLikeConfig(obj) {
  return obj && typeof obj === "object" && Array.isArray(obj.cameras)
    && obj.cameras.every((c) => c && c.subjID != null && c.view && c.position)
    && typeof obj.study_label === "string" && typeof obj.subject_prefix === "string"
    && typeof obj.time_slice === "number";
}

async function loadConfig() {
  const entries = await listDir(METADATA_DIR);
  const candidates = [];
  for (const e of entries) {
    if (e.is_dir || !e.name.toLowerCase().endsWith(".json")) continue;
    try {
      const obj = await fetchJSON(`${TEMP}${METADATA_DIR}/${encodeURIComponent(e.name)}`);
      if (looksLikeConfig(obj)) candidates.push({ name: e.name, mtime: e.mtime, config: obj });
    } catch (err) { /* unreadable or not JSON: not a config */ }
  }
  candidates.sort((a, b) => b.mtime - a.mtime);
  state.configCandidates = candidates.map((c) => c.name);
  state.config = candidates.length ? candidates[0].config : null;
  state.configName = candidates.length ? candidates[0].name : null;
}

function cameraName(cfg, cam) {
  return `${cfg.subject_prefix}${cam.subjID}_${cam.view}`;
}

function previewInterval() {
  return state.config && state.config.preview_interval > 0 ? state.config.preview_interval : 1;
}

function offlineAfterSeconds() {
  return Math.max(10, 10 * previewInterval());
}

// ---------- camera grid ----------

function el(id) { return document.getElementById(id); }

function buildTiles() {
  const grid = el("grid");
  grid.textContent = "";
  state.cameras = [];
  if (!state.config) return;
  for (const cam of state.config.cameras) {
    const tile = document.createElement("div");
    tile.className = "tile";
    tile.innerHTML = `
      <div class="title"><span class="subj"></span><span class="view"></span><span class="seen"></span><span class="pos"></span></div>
      <div class="still"><img alt=""></div>`;
    tile.querySelector(".subj").textContent = `${state.config.subject_prefix}${cam.subjID}`;
    tile.querySelector(".view").textContent = cam.view;
    tile.querySelector(".pos").textContent = cam.position;
    tile.querySelector("img").src = OFFLINE_IMAGE;
    grid.appendChild(tile);
    state.cameras.push({
      name: cameraName(state.config, cam), position: cam.position,
      tile, stillMtime: null, lastSeen: null, offline: false,
    });
  }
  applyLayout();
}

// strict: all eight positions keep their place; compact: rows and columns without a camera
// are dropped, relative order preserved, the block gap kept only when both blocks are used
function applyLayout() {
  const grid = el("grid");
  let rows = [0, 1], cols = [0, 1, GAP_COL, 3, 4];
  if (state.layout === "compact") {
    const used = state.cameras.map((c) => POSITIONS[c.position]).filter(Boolean);
    rows = [0, 1].filter((r) => used.some((p) => p[0] === r));
    const usedCols = [0, 1, 3, 4].filter((c) => used.some((p) => p[1] === c));
    const left = usedCols.some((c) => c < GAP_COL), right = usedCols.some((c) => c > GAP_COL);
    cols = usedCols.slice();
    if (left && right) cols.splice(cols.findIndex((c) => c > GAP_COL), 0, GAP_COL);
  }
  grid.style.gridTemplateColumns = cols.map((c) => (c === GAP_COL ? "var(--block-gap)" : "var(--tile-w)")).join(" ");
  grid.style.gridTemplateRows = rows.map(() => "auto").join(" ");
  for (const cam of state.cameras) {
    const p = POSITIONS[cam.position];
    const r = p ? rows.indexOf(p[0]) : -1, c = p ? cols.indexOf(p[1]) : -1;
    cam.tile.style.display = r < 0 || c < 0 ? "none" : "";
    cam.tile.style.gridRow = String(r + 1);
    cam.tile.style.gridColumn = String(c + 1);
  }
  grid.dataset.rows = rows.length;
  grid.dataset.cols = cols.filter((c) => c !== GAP_COL).length;
  grid.dataset.gap = cols.includes(GAP_COL) ? "1" : "0";
  fitToWindow();
}

function titleFont(w) {
  return Math.min(18, Math.max(9, w * TITLE_FONT));
}

// size the accounting table, then choose the tile width so the grid fills the window's
// width, or its height after the top strip, the banners and the accounting table; gaps and
// the title font follow the tile width, so they shrink with the window
function fitToWindow() {
  const grid = el("grid");
  const nRows = +grid.dataset.rows || 0, nCols = +grid.dataset.cols || 0;
  if (!nRows || !nCols) return;
  fitAccounting(); // its height depends on the window's width, not on the grid
  const hasGap = grid.dataset.gap === "1";
  const pad = 2 * (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--pad")) || 8);
  const availW = window.innerWidth - pad - 4;
  const availH = window.innerHeight - el("topbar").offsetHeight - el("banners").offsetHeight - el("stop-panel").offsetHeight - el("accounting").offsetHeight - pad - 10;
  const wByWidth = availW / (nCols + TILE_GAP * (nCols - 1) + (hasGap ? BLOCK_GAP : 0));
  let w = wByWidth;
  for (let i = 0; i < 4; i++) {
    const chrome = titleFont(w) * 1.7 + 2; // title line (1.25) plus its padding (0.4 em), borders
    const height = nRows * (w * 0.75 + chrome) + (nRows - 1) * TILE_GAP * w;
    if (height <= availH) break;
    w = (availH - nRows * chrome) / (nRows * 0.75 + (nRows - 1) * TILE_GAP);
  }
  w = Math.max(100, Math.floor(Math.min(w, wByWidth)));
  const root = document.documentElement.style;
  root.setProperty("--tile-w", `${w}px`);
  root.setProperty("--tile-gap", `${Math.max(2, Math.round(TILE_GAP * w))}px`);
  root.setProperty("--block-gap", `${Math.max(6, Math.round(BLOCK_GAP * w))}px`);
  root.setProperty("--title-font", `${titleFont(w).toFixed(1)}px`);
}

// the accounting table sits under the grid at its natural height, one blank line between
// rows; its font is as large as the widest cell allows in its column, within limits, and
// never takes more than a modest share of the window's height
function fitAccounting() {
  const box = el("accounting");
  if (box.hidden) return;
  const root = document.documentElement.style;
  let size = (window.innerHeight * ACCOUNTING_MAX_SHARE) / (ACCOUNTING_ROWS * 2.4);
  const probe = 10; // measure every cell's text at this size, then scale
  root.setProperty("--accounting-font", `${probe}px`);
  for (const cell of box.querySelectorAll(".cell")) {
    const inner = cell.firstElementChild; // the text, measured on its own so it can exceed the cell
    const textW = inner ? inner.getBoundingClientRect().width : 0;
    if (textW > 0) size = Math.min(size, probe * cell.clientWidth / textW);
  }
  size = Math.min(ACCOUNTING_FONT_MAX, Math.max(ACCOUNTING_FONT_MIN, size));
  root.setProperty("--accounting-font", `${size.toFixed(1)}px`);
}

function setLayout(mode) {
  state.layout = mode;
  el("layout-btn").textContent = `Layout: ${mode}`;
  try { localStorage.setItem("ratrixcam-viewer-layout", mode); } catch (e) { /* private window etc. */ }
  applyLayout();
}

// ---------- stills ----------

// a still may be half-written: decode it off-screen and only then swap it in
function loadStill(cam, mtime) {
  const img = new Image();
  const url = `${TEMP}${STILLS_DIR}/cam_${encodeURIComponent(cam.name)}_status.png?t=${mtime}`;
  img.onload = () => { if (!cam.offline) cam.tile.querySelector("img").src = url; };
  img.onerror = () => { cam.stillMtime = null; }; // retry on the next poll
  cam.stillMtime = mtime;
  img.src = url;
}

function updateStills(entries) {
  const byName = new Map(entries.map((e) => [e.name, e]));
  const now = Date.now() / 1000;
  for (const cam of state.cameras) {
    const entry = byName.get(`cam_${cam.name}_status.png`);
    if (entry) cam.lastSeen = new Date(entry.mtime * 1000);
    const offline = !entry || now - entry.mtime > offlineAfterSeconds();
    if (offline && !cam.offline) cam.tile.querySelector("img").src = OFFLINE_IMAGE;
    cam.offline = offline;
    if (entry && entry.mtime !== cam.stillMtime && !offline) loadStill(cam, entry.mtime);
    // "updated", not "still": the file may be the offline image the camera program put there
    cam.tile.querySelector(".seen").textContent = cam.lastSeen ? `updated ${fmtWhen(cam.lastSeen, fmtHMS)}` : "no still yet";
  }
}

// ---------- temp folder and shutdown detection ----------

// The terminal log is a human record. The viewer's sources are the status file and the
// stills; it never reads the log.

function runState() {
  const run = state.status && state.status.run;
  return run && typeof run.state === "string" ? run.state : null;
}

// python's run.message: the phase of a shutdown, or what a stop is waiting for
function runMessage() {
  const run = state.status && state.status.run;
  return run && run.message ? String(run.message) : "";
}

// what the shutdown banner should say: python's run.state when it exists, or the control
// server's phase when the status file could not be written (a full temp drive); otherwise,
// while every camera is offline, the viewer's own reading
function checkShutdown() {
  const reported = runState();
  if (reported && reported !== "running") {
    state.shutdown = { kind: reported, since: parseLocalTime(state.status.run.stopping_since) || state.statusWritten, message: runMessage() };
    return;
  }
  const live = state.launcher;
  if (live && (live.phase === "stopping" || live.phase === "collecting")) {
    state.shutdown = { kind: "stopping", since: parseLocalTime(live.stopping_since), message: live.phase_text };
    return;
  }
  const all = state.cameras.length > 0 && state.cameras.every((c) => c.offline);
  if (!all) { state.shutdown = null; return; }
  const since = state.cameras.reduce((d, c) => (c.lastSeen && (!d || c.lastSeen > d) ? c.lastSeen : d), null);
  // python said "running" the last time it wrote, or has not written at all: nothing to
  // infer beyond the silence
  state.shutdown = { kind: "silent", since };
}

// the temp folder is already gone when the page opens: what serve.py last saw of the run
async function loadLast() {
  state.lastTried = true;
  let found = false;
  try {
    const st = await fetchJSON(LAST + "status.json");
    state.status = st;
    state.statusWritten = parseLocalTime(st.written);
    if (st.run) {
      const d = parseLocalTime(st.run.started);
      if (d) state.runStarted = d;
    }
    found = true;
  } catch (e) { /* nothing cached */ }
  if (found) state.tempGone = state.statusWritten || new Date();
}

async function pollTemp() {
  let root;
  try { root = await listDir(""); } catch (e) { root = null; }
  if (root === null) {
    if (state.tempSeen && !state.tempGone) state.tempGone = new Date();
    else if (!state.tempSeen && !state.lastTried) await loadLast();
    return;
  }
  if (state.tempGone) { location.reload(); return; } // a new run in the same temp folder
  state.tempSeen = true;
  let stills = [];
  try { stills = await listDir(STILLS_DIR); } catch (e) { /* no stills folder yet */ }
  updateStills(stills);
  checkShutdown();
}

// ---------- status file (run accounting) ----------

function statusUrl() {
  const override = new URLSearchParams(location.search).get("status"); // testing aid
  return override || TEMP + STATUS_FILENAME;
}

async function pollStatus() {
  let r;
  try { r = await fetch(statusUrl(), { cache: "no-store" }); } catch (e) { return; }
  if (!r.ok) return;
  try { state.status = await r.json(); } catch (e) { return; } // half-written: keep the previous contents
  state.statusWritten = parseLocalTime(state.status && state.status.written);
  const run = state.status && state.status.run;
  if (run) {
    const d = parseLocalTime(run.started);
    if (d) state.runStarted = d;
    // another run than the one this page was loaded for: start over with its config and token
    if (state.runId && run.run_id && run.run_id !== state.runId) { location.reload(); return; }
    state.runId = run.run_id || state.runId;
  }
}

// ---------- stopping the run ----------

// The camera program decides everything: the page sends the operator's clicks and shows the
// state the control server reports. A refused request is never repeated by the page itself.

async function loadControl() {
  let info = null;
  try { info = await fetchJSON(TEMP + CONTROL_FILENAME); } catch (e) { /* no control server, or not yet */ }
  state.control = info && info.schema === 1 && info.port && info.token ? info : null;
  state.controlTried = true;
}

async function controlFetch(method, path, body) {
  const headers = { "X-Ratrixcam-Token": state.control.token };
  if (body) headers["Content-Type"] = "application/json";
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), CONTROL_TIMEOUT_MS);
  try {
    const r = await fetch(`http://127.0.0.1:${state.control.port}${path}`, {
      method, headers, cache: "no-store", signal: abort.signal, body: body ? JSON.stringify(body) : undefined,
    });
    return { status: r.status, content: await r.json() };
  } finally {
    clearTimeout(timer);
  }
}

async function pollControl() {
  if (state.polling || state.sending || !state.tempSeen || runEnded()) return;
  state.polling = true;
  const sent = state.sent;
  let launcher = null;
  try {
    if (!state.control) await loadControl();
    if (state.control) {
      const r = await controlFetch("GET", "/state");
      if (r.status === 200) launcher = r.content;
      else if (r.status === 403) state.control = null; // another run's token: read the file again
    }
  } catch (e) { /* no answer: launcher stays null */ }
  state.polling = false;
  if (sent === state.sent) state.launcher = launcher;
  renderStop();
}

async function sendControl(path, body) {
  if (state.sending || !state.control) return;
  state.sending = true;
  state.sent++;
  state.confirming = false;
  state.stopError = "";
  renderStop();
  try {
    const r = await controlFetch("POST", path, body);
    // a page left over from an earlier run: show the present one, and let the operator click again
    if (r.status === 403) { location.reload(); return; }
    // 409: a stop, or another page's answer, came first; the state says what is happening
    if (r.status === 202 || r.status === 409) {
      state.launcher = r.content;
      // the check starts a moment after the answer: show it at once
      if (r.status === 202 && body.value === "ready" && r.content.question) r.content.question.checking = true;
      setTimeout(pollControl, 300);
    } else state.stopError = `The camera program refused the request (${r.status}): ${OTHER_WAYS}`;
  } catch (e) {
    state.stopError = `The camera program did not answer. If the run does not stop, ${OTHER_WAYS}`;
  } finally {
    state.sending = false;
  }
  renderStop();
}

// seconds since the camera program's main thread was last heard of, when that is too long: the
// control server answers on a thread of its own even while the main thread hangs on a drive
function launcherStuck() {
  const age = state.launcher ? state.launcher.loop_age_s : 0;
  return age > Math.max(10, 3 * previewInterval()) ? Math.round(age) : 0;
}

// what the panel shows: {text, note, choices: [{label, disabled, click}]}, or null
function stopPanel() {
  const live = state.launcher;
  const stuck = launcherStuck();
  const note = [state.stopError, stuck ? `The camera program has been busy for ${stuck} s; it may be waiting for a drive` : ""];
  if (live && live.question) {
    const q = live.question;
    note.unshift(q.checking ? "Checking the drive..." : q.note);
    const choices = q.choices.map((c) => ({
      label: c.label, disabled: q.checking || state.sending, click: () => sendControl("/choice", { id: q.id, value: c.value }),
    }));
    return { text: q.text, note, choices };
  }
  if (live && live.phase === "question") return { text: "A stop is waiting for an answer in the ratrixcam window", note, choices: [] };
  if (live && live.phase === "checking") return { text: live.phase_text || "Stop requested", note, choices: [] };
  if (state.confirming && live && live.phase === "recording") {
    return {
      text: "Stop recording on all cameras?", note, choices: [
        { label: "Stop Recording", disabled: state.sending, click: () => sendControl("/stop", {}) },
        { label: "Cancel", disabled: false, click: () => { state.confirming = false; renderStop(); } },
      ],
    };
  }
  if (state.sending) return { text: "Sending the request to the camera program", note, choices: [] };
  return state.stopError || stuck ? { text: "", note, choices: [] } : null;
}

function renderStop() {
  const reported = runState();
  const running = state.tempSeen && !runEnded() && (!reported || reported === "running");
  const live = state.launcher;
  const recording = !!live && live.phase === "recording";
  if (!recording) state.confirming = false;
  el("stop-btn").hidden = !running || !live;
  el("stop-btn").disabled = !recording || state.confirming || state.sending;
  const unavailable = running && state.controlTried && !live && !state.sending;
  el("stop-unavailable").hidden = !unavailable;
  el("stop-unavailable").textContent = `Stop is not available here: ${OTHER_WAYS}`;

  const panel = running ? stopPanel() : null;
  const box = el("stop-panel");
  const note = panel ? panel.note.filter(Boolean).join("\n") : "";
  const sig = panel ? JSON.stringify([panel.text, note, panel.choices]) : "";
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.hidden = !panel;
  el("stop-text").textContent = panel ? panel.text : "";
  el("stop-note").textContent = note;
  // the buttons are replaced only when they change, so that a changing text does not take one
  // away in the middle of a click; the question's id is part of what a button does
  const choices = panel ? panel.choices : [];
  const choicesSig = JSON.stringify([live && live.question ? live.question.id : null, choices]);
  const row = el("stop-choices");
  if (row.dataset.sig !== choicesSig) {
    row.dataset.sig = choicesSig;
    row.textContent = "";
    for (const c of choices) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = c.label;
      button.disabled = c.disabled;
      button.addEventListener("click", c.click);
      row.appendChild(button);
    }
  }
  fitToWindow();
}

// ---------- drive figures ----------

// written, if the status file written then is stale at now, else null
function staleSince(written, now, intervalS) {
  // at least 10 s, as for the stills: one late write is not a stall
  if (!written || now - written <= Math.max(10, STALE_INTERVALS * intervalS) * 1000) return null;
  return written;
}

// the time left that the warnings judge: the conservative projection, or
// seconds_until_full from a status file without one
function judgedLeft(drive) {
  const conservative = drive.seconds_until_full_conservative;
  return conservative != null ? conservative : drive.seconds_until_full;
}

// the time left as text: the two projections as a range, the smaller first,
// when both exist and differ by more than a minute; else one figure
function fmtTimeLeft(drive) {
  const conservative = drive.seconds_until_full_conservative, average = drive.seconds_until_full_average;
  if (conservative == null || average == null || Math.abs(average - conservative) <= 60) return fmtDHM(judgedLeft(drive));
  return `${fmtDHM(Math.min(conservative, average))} to ${fmtDHM(Math.max(conservative, average))}`;
}

// {cls, head, body} for the drive banner, or null. Every statement of fact (not recording,
// save drive full, clips waiting in temp) comes from a field python writes; the viewer's own
// decisions are only the time-based colours on python's projections (judgedLeft).
function driveWarning() {
  const st = state.status;
  if (!st) return null;
  const save = st.save_drive || {}, temp = st.temp_drive || {};
  const tempLeft = temp.seconds_until_full;
  const waiting = temp.clips_waiting != null ? `${temp.clips_waiting} clip${temp.clips_waiting === 1 ? "" : "s"} waiting in the temp folder` : "";

  const saveFull = save.accepting_clips === false;

  if (st.recording === false) {
    return { cls: "alarm", head: "CAMERAS ARE NOT BEING RECORDED", body: waiting };
  }
  if (save.found === false) {
    return { cls: "alarm", head: "SAVE DRIVE NOT FOUND", body: save.path || (state.config && state.config.save_path) || "" };
  }
  if (saveFull) {
    const capacity = tempLeft != null ? `temp drive cache capacity ${fmtDHM(tempLeft)}` : "";
    return { cls: "alarm", head: "SAVE DRIVE FULL", body: [waiting, capacity].filter(Boolean).join("; ") };
  }
  const left = judgedLeft(save);
  if (left == null) return null;
  if (left < ALARM_S) return { cls: "alarm", head: "SAVE DRIVE NEARLY FULL", body: `${fmtDHM(left)} of recording left` };
  if (left < WARN_S) return { cls: "warn", head: `Save drive has space for another ${fmtDHM(left)}`, body: "" };
  return null;
}

// ---------- rendering ----------

// a value from a stale status file: dimmed, followed by the time of that file
function staleHTML(html, since) {
  if (!since) return html;
  return `<span class="stale">${html}</span><span class="stale-mark">as of ${fmtWhen(since, fmtHMS)}</span>`;
}

function cellHTML(label, value, cls = "", since = null) {
  const span = document.createElement("span");
  span.textContent = value;
  let v = cls ? `<span class="${cls}">${span.innerHTML}</span>` : span.innerHTML;
  if (value !== "") v = staleHTML(v, since);
  const l = document.createElement("span");
  l.textContent = label;
  return `<div class="cell"><span class="inner"><span class="label">${l.innerHTML}</span>${v}</span></div>`;
}

function renderAccounting() {
  const cfg = state.config, st = state.status;
  const now = new Date();
  el("machine").textContent = st && st.run && st.run.machine_name ? st.run.machine_name : "";
  el("clock").textContent = `${fmtDate(now)}  ${fmtHM(now)}`;

  const save = (st && st.save_drive) || {}, temp = (st && st.temp_drive) || {};
  const warning = driveWarning();
  const level = warning ? warning.cls : "";
  const stale = staleSince(state.statusWritten, now, previewInterval());
  // left column: the run in time; right column: the drives. Filled row by row.
  const left = [], right = [];
  left.push(cellHTML("Started", state.runStarted ? `${fmtDate(state.runStarted)} ${fmtHM(state.runStarted)}` : ""));
  left.push(cellHTML("Running for", state.runStarted ? fmtDHM((now - state.runStarted) / 1000) : ""));
  const timeLeft = judgedLeft(save);
  const leftKnown = save.found !== false && timeLeft != null;
  const leftCls = !leftKnown ? "" : timeLeft <= 0 ? "zero" : timeLeft < WARN_S ? "warn" : "";
  left.push(cellHTML("Recording time left", leftKnown ? fmtTimeLeft(save) : "", leftCls, stale));
  left.push(cellHTML("Clip length", cfg ? `${Number.isInteger(cfg.time_slice / 60) ? cfg.time_slice / 60 : (cfg.time_slice / 60).toFixed(1)} min` : ""));

  right.push(cellHTML("Save drive", cfg ? shortPath(cfg.save_path) : ""));
  const freeKnown = save.found !== false && save.free_bytes != null;
  if (save.total_bytes > 0 && save.used_bytes != null && freeKnown) {
    const pct = Math.min(100, 100 * save.used_bytes / save.total_bytes);
    const free = document.createElement("span");
    free.textContent = `${pct.toFixed(0)}% used, ${fmtBytes(save.free_bytes)} free`;
    const freeCls = save.free_bytes === 0 ? "zero" : "";
    const figures = `<span class="bar"><span class="bar-fill ${level}" style="width:${pct.toFixed(1)}%"></span></span><span class="${freeCls}">${free.innerHTML}</span>`;
    right.push(`<div class="cell"><span class="inner">${staleHTML(figures, stale)}</span></div>`);
  } else {
    right.push(cellHTML("Save drive free", freeKnown ? fmtBytes(save.free_bytes) : "", freeKnown && save.free_bytes === 0 ? "zero" : "", stale));
  }
  right.push(cellHTML("Temp folder", cfg ? shortPath(cfg.temp_path) : ""));
  right.push(cellHTML("Temp drive free", temp.free_bytes != null ? fmtBytes(temp.free_bytes) : "", temp.free_bytes === 0 ? "zero" : "", stale));

  const cells = [];
  for (let i = 0; i < ACCOUNTING_ROWS; i++) cells.push(left[i] || "", right[i] || "");
  const html = cells.join("");
  const box = el("accounting");
  if (box.dataset.html !== html) { box.innerHTML = html; box.dataset.html = html; fitAccounting(); }
}

function renderBanners() {
  const banners = [];
  const stale = staleSince(state.statusWritten, new Date(), previewInterval());
  if (stale) {
    banners.push({ cls: "alarm", head: `DRIVE FIGURES NOT UPDATED SINCE ${fmtWhen(stale, fmtHMS)}`, body: "The camera program has stopped writing its status file" });
  }
  if (state.shutdown) {
    // the program is stopping or has stopped: its drive warnings no longer apply
    const when = state.shutdown.since ? fmtWhen(state.shutdown.since) : "start";
    const kind = state.shutdown.kind;
    const elapsed = state.shutdown.since ? `Elapsed ${fmtElapsed((new Date() - state.shutdown.since) / 1000)}` : "";
    const phase = [state.shutdown.message, elapsed].filter(Boolean).join("  ");
    if (kind === "stopping") banners.push({ cls: "info", head: `Recording stopped at ${when}`, body: phase || "Shutting down" });
    else if (kind === "aborted") banners.push({ cls: "info", head: `Run aborted at ${when}`, body: phase });
    else if (kind === "ended") banners.push({ cls: "info", head: "Recording run ended", body: "" });
    else banners.push({ cls: "alarm", head: `NO STILL FROM ANY CAMERA SINCE ${when}`, body: "The camera program has not reported a shutdown" });
  } else {
    const drive = driveWarning();
    if (drive) banners.push(drive);
    // a stop waiting for its answer, on a page that cannot show the question itself
    if (runMessage() && !state.launcher) banners.push({ cls: "alarm", head: "STOP WAITING FOR AN ANSWER", body: runMessage() });
  }
  if (!state.tempSeen) {
    banners.push({ cls: "info", head: "Temp folder not found", body: "No run in progress?" });
  } else if (!state.config) {
    banners.push({ cls: "alarm", head: "No camera config found in the temp folder", body: `Looked in ${METADATA_DIR}/` });
  } else if (state.configCandidates.length > 1) {
    banners.push({ cls: "warn", head: `Several config files in ${METADATA_DIR}/`, body: `Showing the newest (${state.configName}); others: ${state.configCandidates.slice(1).join(", ")}` });
  }
  const box = el("banners");
  const sig = JSON.stringify(banners);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.textContent = "";
  for (const b of banners) {
    const node = document.createElement("div");
    node.className = `banner ${b.cls}`;
    const head = document.createElement("div");
    head.className = "head";
    head.textContent = b.head;
    node.appendChild(head);
    if (b.body) {
      const body = document.createElement("div");
      body.className = "body";
      body.textContent = b.body;
      node.appendChild(body);
    }
    box.appendChild(node);
  }
  fitToWindow();
}

// the run is over when python says so (run.state "ended") or when the temp folder is gone
function runEnded() {
  return runState() === "ended" || !!state.tempGone;
}

function renderEnded() {
  const ended = runEnded();
  el("ended").hidden = !ended;
  el("grid-wrap").hidden = ended;
  el("accounting").hidden = ended;
  el("banners").hidden = ended;
  if (!ended) return;
  const endedAt = runState() === "ended" && state.statusWritten ? state.statusWritten : state.tempGone;
  const lines = [];
  if (state.runStarted && endedAt) lines.push(`Last run started ${fmtDate(state.runStarted)} ${fmtHM(state.runStarted)} and ran for ${fmtDHM((endedAt - state.runStarted) / 1000)}`);
  const message = state.status && state.status.run && state.status.run.message;
  if (message) lines.push(String(message));
  el("ended-text").textContent = lines.join("\n");
}

// ---------- main ----------

async function tick() {
  await pollStatus();
  await pollTemp();
  renderEnded();
  if (!runEnded()) { renderAccounting(); renderBanners(); }
  renderStop();
}

async function main() {
  try { state.layout = localStorage.getItem("ratrixcam-viewer-layout") || "strict"; } catch (e) { /* ignore */ }
  el("layout-btn").addEventListener("click", () => setLayout(state.layout === "strict" ? "compact" : "strict"));
  el("layout-btn").textContent = `Layout: ${state.layout}`;
  window.addEventListener("resize", fitToWindow);
  el("stop-btn").addEventListener("click", () => { state.confirming = true; state.stopError = ""; renderStop(); });

  try { await loadConfig(); } catch (e) { state.config = null; }
  buildTiles();
  await tick();
  fitToWindow();
  setInterval(tick, previewInterval() * 1000);
  await pollControl();
  setInterval(pollControl, CONTROL_INTERVAL_MS);
  // the config is re-read occasionally in case the viewer was opened before the run started
  setInterval(async () => {
    if (state.config || state.tempGone) return;
    try { await loadConfig(); } catch (e) { return; }
    if (state.config) buildTiles();
  }, 5000);
}

main();
