// Read-only dashboard client (phase 1). Builds the DOM with createElement + textContent only:
// nothing from the server is ever parsed as HTML. Talks only to its own origin (CSP connect-src 'self').
"use strict";

const RUN_ID_RE = /^[A-Za-z0-9_-]{1,100}$/;
const REFRESH_MS = 10000;

const GOOD = new Set(["PASS", "completed", "승인", "done"]);
const BAD = new Set(["FAIL", "failed", "반려", "error"]);
const WARN = new Set(["WARN", "skipped", "수정 안 함", "aborted"]);
const INFO = new Set(["started", "rolled_back", "제출"]);

const state = { run: null, lastId: 0, manual: false, loading: false };

function $(id) { return document.getElementById(id); }

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }

function resultClass(v) {
  const s = String(v ?? "");
  if (GOOD.has(s)) return "ok";
  if (BAD.has(s)) return "bad";
  if (WARN.has(s)) return "warn";
  if (INFO.has(s)) return "info";
  return "";
}

function badge(v) {
  if (v === null || v === undefined || v === "") return el("span", "muted", "");
  return el("span", "b " + resultClass(v), v);
}

function row(cells) {
  const tr = el("tr");
  cells.forEach(c => {
    if (c instanceof Node) {
      const td = el("td");
      td.appendChild(c);
      tr.appendChild(td);
    } else if (c && typeof c === "object" && "text" in c) {
      tr.appendChild(el("td", c.cls || null, c.text));
    } else {
      tr.appendChild(el("td", null, c));
    }
  });
  return tr;
}

function table(headers, rows) {
  const t = el("table");
  const thead = el("thead");
  const tr = el("tr");
  headers.forEach(h => tr.appendChild(el("th", null, h)));
  thead.appendChild(tr);
  t.appendChild(thead);
  const tb = el("tbody");
  rows.forEach(r => tb.appendChild(r));
  t.appendChild(tb);
  const wrap = el("div", "scroll");
  wrap.appendChild(t);
  return wrap;
}

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store", credentials: "same-origin", redirect: "error" });
  if (!r.ok) {
    let msg = "HTTP " + r.status;
    try { const j = await r.json(); if (j && j.error) msg += " " + j.error; } catch (e) { /* ignore */ }
    throw new Error(msg);
  }
  return r.json();
}

// ---- board and verdict ------------------------------------------------------------------
function eventRow(e, isNew) {
  const ev = el("ul", "ev");
  (e.evidence || []).forEach(x => ev.appendChild(el("li", null, x)));
  if (e.evidence_cut) ev.appendChild(el("li", "muted", "…(이하 생략)"));
  const tr = row([String(e.id), (e.ts || "").slice(11, 19) || e.ts, e.author_label || e.author, e.kind, badge(e.result),
                  { text: e.content, cls: "pre" }, ev]);
  if (isNew) tr.className = "new";
  return tr;
}

function renderVerdict(v) {
  const node = $("verdict");
  clear(node);
  if (!v) { node.appendChild(el("p", "muted", "아직 평가 기록이 없다.")); return; }
  const head = el("p");
  head.appendChild(el("span", null, "종합 "));
  head.appendChild(badge(v.result));
  node.appendChild(head);
  node.appendChild(el("p", "summary", v.content));
  node.appendChild(table(["항목", "판정", "이유"],
    (v.criteria || []).map(c => row([c.label, badge(c.verdict), { text: c.reason, cls: "pre" }]))));
}

function setExportLink(runId, finished) {
  const a = $("export-link");
  if (finished && RUN_ID_RE.test(runId)) {
    a.setAttribute("href", "/export/" + encodeURIComponent(runId) + ".html");
    a.classList.remove("hidden");
  } else {
    a.setAttribute("href", "#");
    a.classList.add("hidden");
  }
}

async function loadBoard() {
  const runId = state.run;
  if (!runId || state.loading) return;  // one request at a time, so rows are never added twice
  state.loading = true;
  try {
    const b = await getJSON("/api/board/" + encodeURIComponent(runId) + "?since=" + state.lastId);
    if (runId !== state.run) return;  // selection changed meanwhile
    const first = state.lastId === 0;
    (b.events || []).forEach(e => {
      $("board-rows").appendChild(eventRow(e, !first));
      state.lastId = Math.max(state.lastId, e.id);
    });
    $("board-title").textContent = runId + " · " + (b.scenario || "-") + " · " + b.status + " · 기록 " + b.last_id + "건";
    $("dry-run-banner").classList.toggle("hidden", !b.dry_run);
    $("board-empty").textContent = b.last_id === 0 ? "기록이 아직 없다." : "";
    renderVerdict(b.verdict);
    setExportLink(runId, !b.active);
  } catch (e) {
    $("board-empty").textContent = "불러오기 실패: " + e.message;
  } finally {
    state.loading = false;
    if (runId !== state.run) setTimeout(loadBoard, 0);  // selection changed while loading
  }
}

function selectRun(runId, manual) {
  if (!RUN_ID_RE.test(runId)) return;
  if (manual) state.manual = true;
  if (runId === state.run) return;
  state.run = runId;
  state.lastId = 0;
  clear($("board-rows"));
  $("board-title").textContent = runId;
  $("dry-run-banner").classList.add("hidden");
  document.querySelectorAll("tr.clickable").forEach(tr => {
    tr.classList.toggle("selected", tr.dataset.run === runId);
  });
  loadBoard();
}

// ---- runs -------------------------------------------------------------------------------
async function loadRuns() {
  const node = $("runs");
  try {
    const r = await getJSON("/api/runs");
    clear(node);
    const runs = r.runs || [];
    const rows = runs.map(x => {
      const tr = row([x.run_id + (x.dry_run ? " (모의)" : ""), x.scenario || "-", x.started, x.last, String(x.records), badge(x.verdict),
                      x.rolled_back ? "함" : "안 함", badge(x.status)]);
      tr.classList.add("clickable");
      tr.dataset.run = x.run_id;
      if (x.run_id === state.run) tr.classList.add("selected");
      tr.addEventListener("click", () => { location.hash = "run=" + x.run_id; });
      return tr;
    });
    if (rows.length === 0) node.appendChild(el("p", "muted", "실행 기록이 없다."));
    else node.appendChild(table(["run", "시나리오", "첫 기록", "마지막 기록", "기록 수", "종합", "롤백", "상태"], rows));
    if (r.truncated) node.appendChild(el("p", "muted small", "최근 " + rows.length + "개만 표시 (전체 " + r.total + "개)"));
    // until a run is picked by hand, follow the run in progress (or the newest one)
    if (!state.manual && runs.length) {
      const active = runs.find(x => x.active);
      selectRun((active || runs[0]).run_id, false);
    }
  } catch (e) {
    clear(node);
    node.appendChild(el("p", "err", "불러오기 실패: " + e.message));
  }
}

// ---- start ------------------------------------------------------------------------------
function runFromHash() {
  const m = /^#run=([A-Za-z0-9_-]{1,100})$/.exec(location.hash);
  return m ? m[1] : null;
}

async function refresh() {
  await loadRuns();
  await loadBoard();
  $("updated").textContent = "마지막 갱신 " + new Date().toLocaleTimeString("ko-KR");
}

window.addEventListener("hashchange", () => {
  const r = runFromHash();
  if (r) selectRun(r, true);
});

document.addEventListener("DOMContentLoaded", () => {
  const r = runFromHash();
  if (r) selectRun(r, true);
  refresh();
  setInterval(refresh, REFRESH_MS);
});
