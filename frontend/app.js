// BMR Review Agent - choose PDF (page count shown), review, then findings + highlighted PDF in the page
const $ = id => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
let chosen = null, timer = null, jobId = null, total = 0, fileTotal = 0;
let all = [], filter = "all", selected = -1;

// ---------- small helpers (DOM built with textContent: no HTML from data) ----------
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function icon(d) {
  const s = document.createElementNS(SVG, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVG, "path");
  p.setAttribute("d", d);
  s.appendChild(p);
  return s;
}

// ---------- rule cards (from rules/final_rules.json via /rules) ----------
const RULE_LOOK = {          // short name + icon path per rule id; unknown ids use the rule text
  P1: ["Batch number", "M4 7h16M4 12h16M4 17h10"],
  P2: ["Signatures & dates", "M3 17c3-1 4-6 6-6s1 5 3 5 3-4 5-4 3 2 4 2"],
  P3: ["Completion date", "M4 7a2 2 0 012-2h12a2 2 0 012 2v11a2 2 0 01-2 2H6a2 2 0 01-2-2zM4 10h16M9 3v4M15 3v4"],
  P4: ["Mfg date vs mixing", "M4 7a2 2 0 012-2h12a2 2 0 012 2v11a2 2 0 01-2 2H6a2 2 0 01-2-2zM4 10h16M9 15h6"],
  P5: ["Signature log", "M8 7a3 3 0 106 0 3 3 0 10-6 0M4 20c1-4 4-6 7-6s6 2 7 6"],
  P6: ["Parameters in limit", "M10 14V5a2 2 0 014 0v9a4 4 0 11-4 0z"],
  P7: ["Calculations", "M7 3h10a2 2 0 012 2v14a2 2 0 01-2 2H7a2 2 0 01-2-2V5a2 2 0 012-2zM8 7h8M8 12h2M14 12h2M8 16h2M14 16h2"],
  P8: ["No blank fields", "M4 6V4h2M10 4h4M18 4h2v2M20 10v4M20 18v2h-2M14 20h-4M6 20H4v-2M4 14v-4"],
  P9: ["BMR review", "M9 12l2 2 4-4M12 3l7 3v6c0 4-3 7-7 9-4-2-7-5-7-9V6z"],
  P10: ["Hold time", "M12 4a8 8 0 100 16 8 8 0 000-16zM12 8v4l3 2"],
  P11: ["Equipment printout", "M7 8V3h10v5M7 17H4v-7h16v7h-3M7 14h10v7H7z"],
  P12: ["QMS number", "M5 4h14v16H5zM9 9h6M9 13h6"],
  P13: ["Polybag signs", "M6 7h12l-1 13H7zM9 7V5a3 3 0 016 0v2"],
  P14: ["Overwriting (GDP)", "M4 20l4-1 11-11-3-3L5 16l-1 4zM14 6l3 3"],
  P15: ["Sequence", "M5 6h14M5 12h10M5 18h6M17 14l3 3-3 3"],
  P16: ["All pages present", "M7 3h7l5 5v13H7zM14 3v5h5"],
};
async function loadRules() {
  try {
    const r = await fetch("/rules");
    const rules = await r.json();
    $("statRules").textContent = rules.length;          // info card: number of active rules
    const box = $("rules");
    box.textContent = "";
    rules.forEach((rule, i) => {
      const look = RULE_LOOK[rule.id] || [rule.rule.split(" ").slice(0, 4).join(" "), "M5 12l5 5L19 7"];
      const card = el("div", "rule");
      card.title = rule.rule;                           // full rule text on hover
      const ic = el("div", "ric" + (i % 2 ? " p" : ""));
      ic.appendChild(icon(look[1]));
      const tx = el("div");
      tx.appendChild(el("div", "id", rule.id));
      tx.appendChild(el("div", "nm", look[0]));
      card.appendChild(ic);
      card.appendChild(tx);
      box.appendChild(card);
    });
  } catch (e) { /* cards are extra - the page works without them */ }
}

// ---------- recent reviews (listed only; opens on click) ----------
async function loadRecent() {
  try {
    const r = await fetch("/recent");
    const rows = await r.json();
    const box = $("recent");
    box.textContent = "";
    if (!rows.length) { $("recentSec").hidden = true; return; }
    const head = el("div", "rrow head");
    ["File", "Date", "Errors", ""].forEach((t, i) => head.appendChild(el("div", i === 1 || i === 2 ? "hide-sm" : "", t)));
    box.appendChild(head);
    rows.forEach(j => {
      const row = el("div", "rrow");
      row.appendChild(el("div", "fname", j.file));
      row.appendChild(el("div", "hide-sm", (j.created || "").replace("T", " ")));
      const c = el("div", "hide-sm");
      c.appendChild(el("span", "pill" + (j.errors ? "" : " ok"), j.errors + " error" + (j.errors === 1 ? "" : "s")));
      row.appendChild(c);
      const b = el("button", "open", "Open");
      b.onclick = () => showResult(j.job_id, { file: j.file });
      row.appendChild(b);
      box.appendChild(row);
    });
    $("recentSec").hidden = false;
  } catch (e) { $("recentSec").hidden = true; }
}

// ---------- choose / drag a PDF -> sent once, page count shown ----------
function setDropText(title, line) {
  const box = $("dropText");
  box.textContent = "";
  box.appendChild(el("b", "", title));
  if (line) { box.appendChild(document.createElement("br")); box.appendChild(el("span", "", line)); }
}
async function pick(f) {
  if (!f || !f.name.toLowerCase().endsWith(".pdf")) { setDropText("Please choose a PDF file"); return; }
  chosen = f; jobId = null; fileTotal = 0;
  $("drop").classList.add("has-file");
  setDropText("Choose another PDF", "or drag and drop it here");
  $("fileInfo").hidden = false;
  $("fiName").textContent = f.name;
  $("fiMeta").textContent = (f.size / 1048576).toFixed(1) + " MB · counting pages ...";
  $("fiPages").textContent = "";
  $("go").disabled = true;
  $("goHint").textContent = "Reading the PDF ...";
  const body = new FormData();
  body.append("file", f);
  try {
    const r = await fetch("/inspect", { method: "POST", body });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Upload failed");
    if (chosen !== f) return;                          // another file was picked meanwhile
    jobId = d.job_id; fileTotal = d.total_pages;
    $("fiMeta").textContent = (f.size / 1048576).toFixed(1) + " MB · uploaded";
    $("fiPages").textContent = "";
    $("fiPages").appendChild(el("b", "", String(fileTotal)));
    $("fiPages").appendChild(el("small", "", "pages"));
    $("pages").placeholder = "All " + fileTotal + " pages — or e.g. 1-" + Math.min(30, fileTotal) + ", or 5,9";
    checkPages();
  } catch (e) {
    $("fiMeta").textContent = e.message;
    $("goHint").textContent = "Choose the PDF again";
  }
}
$("drop").onclick = () => $("file").click();
$("drop").onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file").click(); } };
$("file").onchange = e => pick(e.target.files[0]);
["dragover", "dragenter"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.add("over"); }));
["dragleave", "drop"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.remove("over"); }));
$("drop").addEventListener("drop", e => pick(e.dataTransfer.files[0]));

// pages box: checked against the real page count while typing
function pagesError(text) {
  if (!text) return null;
  if (!/^\d+(-\d+)?(\s*,\s*\d+(-\d+)?)*$/.test(text)) return "Write pages like 1-30 or 5,9,20-25";
  for (const part of text.split(",")) {
    const [a, b] = part.trim().split("-").map(Number);
    const hi = b || a;
    if (a < 1 || hi > fileTotal || a > hi) return "Pages must be between 1 and " + fileTotal;
  }
  return null;
}
function checkPages() {
  const text = $("pages").value.trim();
  const err = jobId ? pagesError(text) : null;
  $("pages").classList.toggle("bad", !!err);
  $("pagesHint").classList.toggle("bad", !!err);
  $("pagesHint").textContent = err || (text ? "Partial run - rules P3, P4, P11 and P16 need the whole PDF."
                                            : "Rules P3, P4, P11 and P16 need the whole PDF.");
  $("go").disabled = !jobId || !!err;
  $("goHint").textContent = !jobId ? "Choose a PDF to start"
    : err ? "Fix the pages to start" : "Ready - " + (text ? "pages " + text + " of " + fileTotal : "all " + fileTotal + " pages");
}
$("pages").oninput = checkPages;

// ---------- progress ----------
function setStep(n) {
  document.querySelectorAll("#steps li").forEach(li => {
    const s = Number(li.dataset.step);
    li.className = s < n ? "done" : s === n ? "active" : "";
  });
}
function stepFrom(message) {
  const m = /\[(\d)\/4\]/.exec(message || "");
  if (m) return Number(m[1]);
  if (/pages read|P1:|P14:/.test(message || "")) return 1;
  return null;
}
function setBadge(text, cls) { $("badge").textContent = text; $("badge").className = "badge " + (cls || ""); }

$("go").onclick = async () => {
  if (!jobId) return;
  $("go").disabled = true;
  $("goHint").textContent = "Review running - keep this page open";
  $("status").hidden = false;
  $("bar").style.display = "block";
  $("state").className = "";
  $("state").textContent = "Starting " + chosen.name + " ...";
  $("msg").textContent = "";
  setBadge("starting");
  setStep(0);
  $("status").scrollIntoView({ behavior: "smooth", block: "center" });
  const body = new FormData();
  body.append("pages", $("pages").value.trim());
  try {
    const r = await fetch("/start/" + jobId, { method: "POST", body });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "Start failed");
    $("state").textContent = "Reviewing " + data.file + " (pages: " + data.pages + " of " + data.total_pages + ")";
    setBadge("running");
    setStep(1);
    poll(data.job_id);
  } catch (e) { fail(e.message); }
};

function poll(id) {
  clearInterval(timer);
  timer = setInterval(async () => {
    try {
      const r = await fetch("/status/" + id);
      const s = await r.json();
      if (!r.ok) throw new Error(s.detail || "Status failed");
      $("msg").textContent = s.message || "";
      const step = stepFrom(s.message);
      if (step) setStep(step);
      if (s.state === "done") { clearInterval(timer); setStep(5); showResult(id, s); }
      else if (s.state === "error") { clearInterval(timer); fail(s.message); }
    } catch (e) { clearInterval(timer); fail(e.message); }
  }, 2000);
}

function fail(text) {
  $("bar").style.display = "none";
  $("state").className = "error";
  $("state").textContent = "Error: " + text;
  setBadge("error", "error");
  $("go").disabled = false;
  $("goHint").textContent = "Fix the problem and try again";
}

// ---------- result: findings list + PDF viewer ----------
async function showResult(id, s) {
  jobId = id;
  let data = { meta: {}, findings: [] };
  try { const r = await fetch("/findings/" + id); if (r.ok) data = await r.json(); } catch (e) { /* list stays empty */ }
  const meta = data.meta || {};
  // user 2026-11-30: show only errors the agent is 100 % sure of - 'check by hand' items are not shown
  all = (data.findings || []).filter(f => f.kind === "error");
  total = Number(meta.total_pages) || 0;
  $("sumFile").textContent = meta.file || s.file || "";
  $("sumMeta").textContent = [meta.pages ? "Pages: " + meta.pages : "", meta.time ? "Time: " + meta.time : ""]
    .filter(Boolean).join(" · ");
  $("cntErr").textContent = all.filter(f => f.kind === "error").length;
  $("dlPdf").href = "/download/" + id + "/pdf";
  $("dlDoc").href = "/download/" + id + "/doc";
  $("pageOf").textContent = total ? "of " + total : "";
  filter = "all"; selected = -1;
  buildChips();
  renderList();
  const first = all.find(f => f.kind === "error") || all[0];
  openPage(first ? first.first_page || 1 : 1);
  $("startView").hidden = true;
  $("resultView").hidden = false;
  $("newReview").hidden = false;
  $("topbarIn").classList.add("full");               // result screen uses the whole width
  window.scrollTo(0, 0);
}

function buildChips() {
  const box = $("chips");
  box.textContent = "";
  const errs = all.filter(f => f.kind === "error");
  const rules = [...new Set(errs.map(f => f.rule))].sort((a, b) => (parseInt(a.slice(1)) || 0) - (parseInt(b.slice(1)) || 0));
  const add = (key, label, n, extra) => {
    const b = el("button", "chip" + (extra ? " " + extra : "") + (filter === key ? " on" : ""), label);
    b.appendChild(el("span", "", String(n)));
    b.onclick = () => { filter = key; selected = -1; buildChips(); renderList(); };
    box.appendChild(b);
  };
  add("all", "All errors", errs.length);
  rules.forEach(r => add(r, r, errs.filter(f => f.rule === r).length));
  const chk = all.filter(f => f.kind === "check").length;
  if (chk) add("check", "Check by hand", chk, "chk-chip");
}

function shown() {
  if (filter === "all") return all.filter(f => f.kind === "error");
  if (filter === "check") return all.filter(f => f.kind === "check");
  return all.filter(f => f.kind === "error" && f.rule === filter);
}

function renderList() {
  const list = $("fList");
  list.textContent = "";
  const rows = shown();
  if (!rows.length) {
    list.appendChild(el("div", "f-empty", filter === "check" ? "Nothing to check by hand." : "No errors found."));
    return;
  }
  rows.forEach((f, i) => {
    const b = el("button", "f-row" + (f.kind === "check" ? " check" : "") + (i === selected ? " sel" : ""));
    b.appendChild(el("div", "f-page", f.page));
    const rl = el("div");
    rl.appendChild(el("span", "tag", f.rule));
    b.appendChild(rl);
    const tx = el("div");
    tx.appendChild(el("div", "f-err", f.error));
    tx.appendChild(el("div", "f-why", f.reason));
    b.appendChild(tx);
    b.onclick = () => { selected = i; renderList(); openPage(f.first_page || 1); };
    list.appendChild(b);
  });
}

function openPage(n) {
  n = Math.max(1, total ? Math.min(total, Number(n) || 1) : Number(n) || 1);
  $("pageNo").value = n;
  // Chrome / Edge often ignore a change of only the #page=N part (after scrolling, or the same page twice), so a
  // fresh viewer is put in each time - it opens exactly on page N; the PDF itself comes from the browser cache
  const old = $("pdfFrame");
  const fresh = document.createElement("iframe");
  fresh.id = "pdfFrame";
  fresh.title = old.title;
  fresh.className = old.className;
  fresh.src = "/view/" + jobId + "/pdf#page=" + n;
  old.replaceWith(fresh);
}
$("prevPage").onclick = () => openPage(Number($("pageNo").value) - 1);
$("nextPage").onclick = () => openPage(Number($("pageNo").value) + 1);
$("pageNo").onchange = () => openPage($("pageNo").value);

// ---------- new review: back to the start page ----------
$("newReview").onclick = () => {
  $("resultView").hidden = true;
  $("newReview").hidden = true;
  $("topbarIn").classList.remove("full");
  $("startView").hidden = false;
  $("status").hidden = true;
  $("pdfFrame").src = "about:blank";
  chosen = null; jobId = null; fileTotal = 0;
  $("file").value = "";
  $("pages").value = "";
  $("pages").placeholder = "All pages — or e.g. 1-30, or 5,9,20-25";
  $("drop").classList.remove("has-file");
  $("fileInfo").hidden = true;
  setDropText("Click to choose a PDF", "or drag and drop it here");
  checkPages();
  loadRecent();
};

loadRules();
loadRecent();
