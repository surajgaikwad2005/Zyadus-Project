// BMR Review Agent - choose PDF (page count shown), review, then findings + highlighted PDF in the page
const $ = id => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
let chosen = null, timer = null, jobId = null, total = 0, fileTotal = 0;
let all = [], filter = "all", selected = -1;
let decisions = {}, editable = false, clearReasons = [], selId = null;   // reviewer decisions per finding id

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
  P12: ["Polybag signs", "M6 7h12l-1 13H7zM9 7V5a3 3 0 016 0v2"],
  P13: ["Overwriting (GDP)", "M4 20l4-1 11-11-3-3L5 16l-1 4zM14 6l3 3"],
  P14: ["Sequence", "M5 6h14M5 12h10M5 18h6M17 14l3 3-3 3"],
  P15: ["All pages present", "M7 3h7l5 5v13H7zM14 3v5h5"],
  P16: ["Line clearance", "M9 12l2 2 4-4M5 4h14v16H5z"],
  P17: ["Annexure linkage", "M10 14a4 4 0 005.7 0l3-3a4 4 0 00-5.7-5.7l-1 1M14 10a4 4 0 00-5.7 0l-3 3a4 4 0 005.7 5.7l1-1"],
};
const RULE_TEXT = {};        // rule id -> full rule text (from /rules), used in the hover tip
function ruleTip(id) {       // 'P1 · Batch number' + full rule text, shown when the mouse is on a rule tag / chip
  const name = (RULE_LOOK[id] || [])[0];
  return [name ? id + " · " + name : id, RULE_TEXT[id] || ""].filter(Boolean).join("\n");
}
// one floating tip for every [data-tip] element (fixed on the page: never cut off by a scrolling panel)
const tipBox = document.createElement("div");
tipBox.className = "tip";
tipBox.hidden = true;
document.body.appendChild(tipBox);
document.addEventListener("mouseover", e => {
  const t = e.target.closest && e.target.closest("[data-tip]");
  if (!t) { tipBox.hidden = true; return; }
  const [head, ...rest] = t.dataset.tip.split("\n");
  tipBox.textContent = "";
  tipBox.appendChild(el("b", "", head));
  rest.filter(Boolean).forEach(line =>                            // one line each; 'SOP: ...' a little smaller
    tipBox.appendChild(el("div", line.startsWith("SOP:") ? "sop" : "", line)));
  tipBox.hidden = false;
  const r = t.getBoundingClientRect(), w = tipBox.offsetWidth, h = tipBox.offsetHeight;
  const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left));
  const top = r.bottom + 6 + h > window.innerHeight ? r.top - h - 6 : r.bottom + 6;
  tipBox.style.left = left + "px";
  tipBox.style.top = top + "px";
});
document.addEventListener("scroll", () => { tipBox.hidden = true; }, true);

async function loadRules() {
  try {
    const r = await fetch("/rules");
    const rules = await r.json();
    rules.forEach(rule => {
      RULE_TEXT[rule.id] = rule.rule;
      if (rule.custom) RULE_LOOK[rule.id] = [rule.name, "M12 5v14M5 12h14"];
    });
    $("statRules").textContent = rules.filter(x => !x.custom).length;   // info card: rules the engine checks
    const box = $("rules");
    box.textContent = "";
    rules.forEach((rule, i) => {
      const look = RULE_LOOK[rule.id] || [rule.rule.split(" ").slice(0, 4).join(" "), "M5 12l5 5L19 7"];
      const card = el("div", "rule" + (rule.custom ? " custom" : ""));
      card.dataset.tip = rule.custom                                // small page tip: name, rule text, SOP reference
        ? [rule.id + " · " + rule.name, rule.rule, "(custom rule - not checked automatically)"].filter(Boolean).join("\n")
        : [rule.id + " · " + look[0], rule.rule, rule.source ? "SOP: " + rule.source : ""].filter(Boolean).join("\n");
      const ic = el("div", "ric" + (i % 2 ? " p" : ""));
      ic.appendChild(icon(look[1]));
      const tx = el("div", "rtx");
      tx.appendChild(el("div", "id", rule.custom ? rule.id + " · Custom" : rule.id));
      tx.appendChild(el("div", "nm", look[0]));
      if (rule.severity) tx.appendChild(sevLabel(rule));
      card.appendChild(ic);
      card.appendChild(tx);
      if (rule.custom) {
        const del = el("button", "rdel", "×");
        del.type = "button";
        del.title = "Remove this custom rule";
        del.setAttribute("aria-label", "Remove rule " + rule.name);
        del.onclick = () => removeRule(rule.id, rule.name);
        card.appendChild(del);
      }
      box.appendChild(card);
    });
    const add = el("button", "rule add");                // + card: add a custom rule
    add.type = "button";
    const aic = el("div", "ric");
    aic.appendChild(icon("M12 5v14M5 12h14"));
    const atx = el("div");
    atx.appendChild(el("div", "id", "New"));
    atx.appendChild(el("div", "nm", "Add rule"));
    add.appendChild(aic);
    add.appendChild(atx);
    add.onclick = openRuleDlg;
    box.appendChild(add);
  } catch (e) { /* cards are extra - the page works without them */ }
}

// ---------- severity (Critical / Major / Minor) ----------
const SEVS = ["Critical", "Major", "Minor"];
function sevKey(s) { const k = String(s || "").toLowerCase(); return SEVS.map(x => x.toLowerCase()).includes(k) ? k : ""; }
function sevLabel(rule) {                        // quiet line on a rule card: coloured dot + severity (rules/severity.yaml)
  const w = el("div", "rsev");
  w.appendChild(el("span", "dot " + sevKey(rule.severity)));
  w.appendChild(document.createTextNode(rule.severity));
  return w;
}

// ---------- add / remove a custom rule ----------
function openRuleDlg() {
  $("ruleForm").reset();
  $("ruleHint").textContent = "The rule is listed here; automatic checking needs a matching check in the review engine.";
  $("ruleHint").classList.remove("bad");
  $("ruleSave").disabled = false;
  $("ruleDlg").showModal();
  $("ruleName").focus();
}
$("ruleCancel").onclick = () => $("ruleDlg").close();
$("ruleForm").addEventListener("submit", async e => {
  e.preventDefault();
  const name = $("ruleName").value.trim(), description = $("ruleDesc").value.trim(), severity = $("ruleSev").value;
  const hint = $("ruleHint");
  if (!name) { hint.textContent = "Please give the rule a name."; hint.classList.add("bad"); return; }
  $("ruleSave").disabled = true;
  try {
    const r = await fetch("/rules", { method: "POST", headers: { "Content-Type": "application/json" },
                                      body: JSON.stringify({ name, description, severity }) });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(typeof d.detail === "string" ? d.detail : "Could not add the rule");
    }
    $("ruleDlg").close();
    loadRules();
  } catch (err) {
    hint.textContent = err.message;
    hint.classList.add("bad");
    $("ruleSave").disabled = false;
  }
});
async function removeRule(id, name) {
  if (!confirm('Remove the custom rule "' + name + '"?')) return;
  try {
    const r = await fetch("/rules/" + encodeURIComponent(id), { method: "DELETE" });
    if (!r.ok) throw new Error();
    loadRules();
  } catch (e) { alert("Could not remove the rule."); }
}

// ---------- recent reviews (listed only; opens on click) ----------
async function loadRecent() {                // the last 5 reviews (server default)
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
  $("pagesHint").textContent = err || (text ? "Partial run - rules P3, P4, P11 and P15 need the whole PDF."
                                            : "Rules P3, P4, P11 and P15 need the whole PDF.");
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
  if (/pages read|P1:|P13:/.test(message || "")) return 1;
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
      $("msg").textContent = (s.message || "").replace(/^\[\d\/4\]\s*/, "");      // "[2/4]" only tells the stage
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
  all.forEach((f, i) => { if (!f.id) f.id = "x" + i; });          // older reviews: no id (no clear / confirm)
  decisions = data.decisions || {};
  editable = !!data.editable;
  clearReasons = data.clear_reasons || [];
  selId = null;
  total = Number(meta.total_pages) || 0;
  $("sumFile").textContent = meta.file || s.file || "";
  $("sumMeta").textContent = [meta.pages ? "Pages: " + meta.pages : "", meta.time ? "Time: " + meta.time : ""]
    .filter(Boolean).join(" · ");
  updateCount();
  $("dlPdf").href = "/download/" + id + "/pdf";
  $("dlDoc").href = "/download/" + id + "/doc";
  $("pageOf").textContent = total ? "of " + total : "";
  filter = "all"; selected = -1;
  buildChips();
  renderList();
  const first = all.find(f => f.kind === "error") || all[0];
  openPage(first ? first.first_page || 1 : 1);
  loadPdf(id);
  $("startView").hidden = true;
  $("resultView").hidden = false;
  $("newReview").hidden = false;
  $("backBtn").hidden = false;
  if (!(history.state && history.state.result)) history.pushState({ result: id }, "");   // browser Back = start page
  $("topbarIn").classList.add("full");               // result screen uses the whole width
  window.scrollTo(0, 0);
}

function status(f) { return (decisions[f.id] || {}).status || "open"; }
function live() { return all.filter(f => f.kind === "error" && status(f) !== "cleared"); }   // not cleared
function updateCount() { $("cntErr").textContent = live().length; }

function buildChips() {
  const box = $("chips");
  box.textContent = "";
  const errs = live();
  const rules = [...new Set(errs.map(f => f.rule))].sort((a, b) => (parseInt(a.slice(1)) || 0) - (parseInt(b.slice(1)) || 0));
  const add = (key, label, n) => {
    const b = el("button", "chip" + (filter === key ? " on" : ""), label);
    b.appendChild(el("span", "", String(n)));
    if (RULE_LOOK[key] || RULE_TEXT[key]) b.dataset.tip = ruleTip(key);      // hover: what the rule checks
    b.onclick = () => { filter = key; buildChips(); renderList(); };
    box.appendChild(b);
  };
  add("all", "All errors", errs.length);
  if (editable) {
    add("open", "Open", errs.filter(f => status(f) === "open").length);
    add("confirmed", "Confirmed", errs.filter(f => status(f) === "confirmed").length);
  }
  rules.forEach(r => add(r, r, errs.filter(f => f.rule === r).length));
}

function shown() {
  const errs = live();
  if (filter === "all") return errs;
  if (filter === "open" || filter === "confirmed") return errs.filter(f => status(f) === filter);
  return errs.filter(f => f.rule === filter);
}

function btn(cls, text, fn) {
  const b = el("button", "f-btn " + cls, text);
  b.type = "button";
  b.onclick = e => { e.stopPropagation(); fn(); };
  return b;
}

function renderList() {
  const list = $("fList");
  list.textContent = "";
  const rows = shown();
  selected = rows.findIndex(f => f.id === selId);
  if (!rows.length) list.appendChild(el("div", "f-empty", all.length ? "No errors in this filter." : "No errors found."));
  rows.forEach(f => {
    const st = status(f);
    const b = el("div", "f-row" + (f.id === selId ? " sel" : "") + (st === "confirmed" ? " conf" : ""));
    b.tabIndex = 0;
    b.setAttribute("role", "button");
    b.appendChild(el("div", "f-page", f.page));
    const rl = el("div");
    const tag = el("span", "tag", f.rule);
    tag.dataset.tip = ruleTip(f.rule);
    rl.appendChild(tag);
    if (sevKey(f.severity)) {
      const sv = el("div", "f-sev");
      sv.appendChild(el("span", "dot " + sevKey(f.severity)));
      sv.appendChild(document.createTextNode(f.severity));
      rl.appendChild(sv);
    }
    b.appendChild(rl);
    const tx = el("div");
    tx.appendChild(el("div", "f-err", f.error));
    // Option A: structured label rows
    if (f.reason) {
      const row = el("div", "f-detail-row");
      row.appendChild(el("span", "f-detail-label", "Reason:"));
      row.appendChild(el("span", "f-detail-val", f.reason));
      tx.appendChild(row);
    }
    if (f.finding) {
      const row = el("div", "f-detail-row");
      row.appendChild(el("span", "f-detail-label", "Found:"));
      row.appendChild(el("span", "f-detail-val", f.finding));
      tx.appendChild(row);
    }
    if (f.source) {
      const row = el("div", "f-detail-row");
      row.appendChild(el("span", "f-detail-label", "SOP:"));
      row.appendChild(el("span", "f-detail-val", f.source));
      tx.appendChild(row);
    }
    const meta = el("div", "f-meta");
    if (st === "confirmed") meta.appendChild(el("span", "badge-conf", "Confirmed"));
    if (editable && st === "open") {
      meta.appendChild(btn("clear", "Clear error", () => askClear(f)));
      meta.appendChild(btn("confirm", "Confirm error", () => decide(f, { status: "confirmed" })));
    } else if (editable) meta.appendChild(btn("", "Undo", () => decide(f, { status: "open" })));
    if (meta.childNodes.length) tx.appendChild(meta);
    b.appendChild(tx);
    b.onclick = () => selectFinding(f);
    b.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectFinding(f); } };
    list.appendChild(b);
  });
  renderCleared();
}

function renderCleared() {
  const box = $("fCleared");
  const cl = all.filter(f => status(f) === "cleared");
  box.textContent = "";
  box.hidden = !cl.length;
  if (!cl.length) return;
  box.appendChild(el("h4", "", "Cleared by reviewer (" + cl.length + ") – kept in the Word report"));
  cl.forEach(f => {
    const d = decisions[f.id];
    const r = el("div", "cl-row");
    const head = el("div");
    head.appendChild(el("span", "tag", f.rule));
    head.appendChild(document.createTextNode(" Page " + f.page + " · " + f.error));
    r.appendChild(head);
    r.appendChild(el("div", "cl-why", (d.at || "").replace("T", " ") + " · " + d.reason + (d.comment ? " – “" + d.comment + "”" : "")
                                     + (d.remembered ? " · cleared in an earlier review of this PDF" : "")));
    r.appendChild(btn("", "Undo", () => decide(f, { status: "open" })));
    box.appendChild(r);
  });
}

let pendingScrollId = null;
function selectFinding(f) {
  selId = f.id;
  renderList();
  pendingScrollId = f.bbox ? f.id : null;   // pagerendered will scroll once the canvas is ready
  openPage(f.first_page || 1);
  drawAllBoxes();
}

// ---------- clear / confirm / undo (saved on the server: decisions.json) ----------
async function decide(f, body) {
  try {
    const r = await fetch("/decision/" + jobId + "/" + f.id, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Not saved");
    decisions = d.decisions || {};
    if (body.status === "cleared" && selId === f.id) selId = null;
    updateCount(); buildChips(); renderList(); drawAllBoxes();
    return true;
  } catch (e) { alert("Could not save: " + e.message); return false; }
}

let clearing = null;
function askClear(f) {
  clearing = f;
  $("clearWhat").textContent = f.rule + " · Page " + f.page + " · " + f.error;
  const sel = $("clearWhy");
  sel.textContent = "";
  sel.appendChild(el("option", "", "— choose —")).value = "";
  clearReasons.forEach(t => sel.appendChild(el("option", "", t)).value = t);
  $("clearNote").value = "";
  $("clearErr").textContent = "";
  $("clearNoteOpt").textContent = "(optional)";
  $("clearModal").hidden = false;
  sel.focus();
}
$("clearWhy").onchange = () => { $("clearNoteOpt").textContent = $("clearWhy").value === "Other" ? "(needed)" : "(optional)"; };
$("clearCancel").onclick = () => { $("clearModal").hidden = true; };
$("clearModal").onclick = e => { if (e.target === $("clearModal")) $("clearModal").hidden = true; };
document.addEventListener("keydown", e => { if (e.key === "Escape") $("clearModal").hidden = true; });
$("clearOk").onclick = async () => {
  const reason = $("clearWhy").value, comment = $("clearNote").value.trim();
  if (!reason) { $("clearErr").textContent = "Choose a reason."; return; }
  if (reason === "Other" && !comment) { $("clearErr").textContent = "Write a comment for “Other”."; return; }
  if (await decide(clearing, { status: "cleared", reason, comment })) $("clearModal").hidden = true;
};

// ---------- error boxes over the PDF page (yellow fill, red border; % of the page, so zoom keeps them on the cell) ----------
function drawBoxes(n) {
  const pg = document.querySelector(`#pdfViewer .page[data-page-number="${n}"]`);
  if (!pg) return;
  let layer = pg.querySelector(".err-layer");
  if (!layer) { layer = el("div", "err-layer"); pg.appendChild(layer); }
  layer.textContent = "";
  if (!editable) return;                            // older review: its PDF already has the marks burned in
  live().filter(f => f.bbox && Number(f.first_page) === n).forEach(f => {
    const [x0, y0, x1, y1] = f.bbox;
    const b = el("div", "err-box" + (status(f) === "confirmed" ? " conf" : "") + (f.id === selId ? " sel" : "")
                       + (f.box_from === "approx" ? " approx" : "")
                       + (sevKey(f.severity) ? " sev-" + sevKey(f.severity) : ""));
    b.dataset.id = f.id;
    b.dataset.tip = f.rule + " · " + f.error + (f.box_from === "approx" ? " (approximate position)" : "") + "\n" + f.reason;
    Object.assign(b.style, { left: x0 / 10 + "%", top: y0 / 10 + "%", width: (x1 - x0) / 10 + "%", height: (y1 - y0) / 10 + "%" });
    b.onclick = () => {                              // click a box: its finding is selected in the list
      if (filter !== "all" && !shown().includes(f)) { filter = "all"; buildChips(); }
      selId = f.id; renderList(); drawAllBoxes();
      const row = $("fList").querySelector(".f-row.sel");
      if (row) row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    layer.appendChild(b);
  });
}
function drawAllBoxes() {
  document.querySelectorAll("#pdfViewer .page").forEach(pg => {
    if (pg.querySelector("canvas, .canvasWrapper")) drawBoxes(Number(pg.dataset.pageNumber));
  });
}

// ---------- PDF viewer (PDF.js): the PDF is opened ONCE per review; a click only scrolls to the page ----------
// Only the pages looked at are fetched (HTTP range requests), never the whole file (a 573-page PDF is ~1 GB).
const PDFJS_CDN = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/";
let pdfView = null, pdfLinks = null, pdfDoc = null, pdfJob = null, wantPage = 1;

// diagnostics: each viewer step goes to the server (output/client_log.txt) - to find why a PDF does not show
function clog(step, extra) {
  try {
    const box = $("pdfBox");
    const info = { step, job: pdfJob || nativeJob, page: wantPage, ...extra,
                   pages: document.querySelectorAll("#pdfViewer .page").length,
                   canvases: document.querySelectorAll("#pdfViewer canvas").length,
                   box: box ? box.clientWidth + "x" + box.clientHeight : "", dpr: window.devicePixelRatio };
    navigator.sendBeacon("/client-log", JSON.stringify(info));
  } catch (e) { /* diagnostics only */ }
}
window.addEventListener("error", e => clog("js-error", { msg: String(e.message), src: String(e.filename || "") + ":" + e.lineno }));
window.addEventListener("unhandledrejection", e => clog("promise-error", { msg: String(e.reason && (e.reason.message || e.reason)) }));

function pdfMsg(text) { $("pdfMsg").textContent = text || ""; $("pdfMsg").hidden = !text; }

function setupViewer() {
  if (pdfView || !window.pdfjsLib || !window.pdfjsViewer) return pdfView;
  pdfjsLib.GlobalWorkerOptions.workerSrc = PDFJS_CDN + "pdf.worker.min.js";
  const bus = new pdfjsViewer.EventBus();
  pdfLinks = new pdfjsViewer.PDFLinkService({ eventBus: bus });
  // maxCanvasPixels: a page is drawn at most ~8 megapixels (the scans are 35) - sharp at normal zoom, far less memory
  pdfView = new pdfjsViewer.PDFViewer({ container: $("pdfBox"), viewer: $("pdfViewer"), eventBus: bus,
                                        linkService: pdfLinks, textLayerMode: 0, maxCanvasPixels: 8000000 });
  pdfLinks.setViewer(pdfView);
  bus.on("pagesinit", () => {
    pdfView.currentPageNumber = wantPage;
    pdfView.currentScaleValue = "page-width";
    pdfView.currentPageNumber = wantPage;
    pdfMsg("");
    clog("pagesinit", { scale: pdfView.currentScale });
  });
  bus.on("pagechanging", e => { $("pageNo").value = e.pageNumber; });      // scrolling updates the page box
  bus.on("pagerendered", e => {                                            // drawing failed: browser viewer
    if (e.pageNumber === wantPage) clog("drawn", { error: e.error ? String(e.error) : "" });
    drawBoxes(e.pageNumber);                                               // error boxes over the drawn page
    // scroll to the finding box now that the canvas is ready (no black page)
    if (pendingScrollId && e.pageNumber === wantPage && !e.error) {
      const bx = document.querySelector(`.err-box[data-id="${pendingScrollId}"]`);
      if (bx) {
        const pg = bx.closest(".page");
        if (pg) pg.scrollIntoView({ behavior: "smooth", block: "start" }); // show page from top for context
        setTimeout(() => bx.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" }), 400);
      }
      pendingScrollId = null;
    }
    if (e.pageNumber === wantPage && !e.error) prepareAfter(Math.max(selected, 0));  // engine free now: next page
    if (e.error && e.pageNumber === wantPage) useNative(pdfJob, wantPage, "draw error: " + e.error);
  });
  return pdfView;
}

async function loadPdf(id) {
  if (pdfJob === id || nativeJob === id) return;                           // already open: nothing to load
  closePdf();                                                              // old viewer away, then a fresh one
  if (!setupViewer()) { useNative(id, wantPage, "PDF.js script not loaded"); return; }
  pdfJob = id;
  pdfMsg("Loading PDF…");
  clog("open", { ua: navigator.userAgent.slice(-60), pdfjs: !!window.pdfjsLib, viewer: !!window.pdfjsViewer });
  watchPage(wantPage);                                                     // first page drawn, else fallback
  try {
    // '?t=' = a new address on every open: parts of an older copy of the file kept by the browser are never used
    const doc = await pdfjsLib.getDocument({ url: "/view/" + id + "/pdf?t=" + Date.now(), disableAutoFetch: true,
                                             disableStream: true, rangeChunkSize: 262144 }).promise;
    if (pdfJob !== id) { doc.destroy(); return; }                         // another review was opened meanwhile
    pdfDoc = doc;
    clog("doc-opened", { numPages: doc.numPages });
    pdfView.setDocument(doc);
    pdfLinks.setDocument(doc, null);
  } catch (e) {
    if (pdfJob === id) useNative(id, wantPage, "open failed: " + (e.message || e));
  }
}

// Pages are 600 dpi scans (~35 megapixels): the first showing of a page waits for its image to be fetched and
// decoded. While one finding is read, the pages of the next findings are prepared in the background (only a few
// kept, so memory stays small) - the next click then shows at once.
let ready = [];
async function prepare(pages) {
  for (const n of pages) {
    if (!pdfDoc || !n || ready.includes(n)) continue;
    const doc = pdfDoc;
    try {
      const page = await doc.getPage(n);
      await page.getOperatorList();                 // fetches + decodes the page in the worker
      if (doc !== pdfDoc) return;
      ready.push(n);
      while (ready.length > 2) {                    // forget the oldest prepared page (not the one on screen)
        const old = ready.shift();
        if (pdfView && old !== pdfView.currentPageNumber) (await doc.getPage(old)).cleanup();
      }
    } catch (e) { /* not prepared: shown normally when clicked */ }
  }
}
function prepareAfter(i) {                         // only the NEXT finding's page, started once the shown page is drawn
  const rows = shown();
  prepare([rows[i + 1]].filter(Boolean).map(f => Number(f.first_page) || 0));
}

function closePdf() {
  pdfJob = null;
  ready = [];
  clearTimeout(watchTimer);
  if (nativeJob) {                                    // leave the fallback viewer
    nativeJob = null;
    if ($("pdfFrame")) $("pdfFrame").remove();
    $("pdfBox").hidden = false;
    $("vTitle").textContent = "Highlighted PDF";
  }
  // PDF.js 3.11 crashes on setDocument(null) and the viewer is then broken until a page reload (only the FIRST
  // review opened showed its PDF). So the viewer is thrown away and a fresh one is built for the next review.
  const doc = pdfDoc;
  pdfDoc = null; pdfView = null; pdfLinks = null;
  const box = $("pdfBox"), fresh = box.cloneNode(false);              // clean box: the old viewer's scroll
  const inner = document.createElement("div");                         // listeners go away with the old one
  inner.id = "pdfViewer"; inner.className = "pdfViewer";
  fresh.appendChild(inner);
  box.replaceWith(fresh);
  if (doc) { try { doc.destroy(); } catch (e) { /* already closed */ } }
}

function openPage(n) {
  n = Math.max(1, total ? Math.min(total, Number(n) || 1) : Number(n) || 1);
  $("pageNo").value = n;
  wantPage = n;
  clog("goto", { n });
  if (nativeJob) { nativePage(n); return; }                              // fallback viewer in use
  if (pdfDoc && pdfView && pdfView.pagesCount) pdfView.currentPageNumber = n;  // instant jump, no reload
  watchPage(n);
}

// Watchdog: the page should be drawn within a few seconds. If not (e.g. the browser stopped the PDF engine when
// memory ran low), show a message with a button that reopens the viewer on the same page - never a silent grey box.
let watchTimer = null;
function watchPage(n, waited = 0) {
  clearTimeout(watchTimer);
  if (nativeJob) return;
  watchTimer = setTimeout(() => {
    if (!pdfJob || wantPage !== n) return;
    const pg = document.querySelector(`#pdfViewer .page[data-page-number="${n}"]`);
    if (pg && pg.querySelector("canvas")) return;                         // drawn: all fine
    const still = $("pdfMsg").textContent.startsWith("Loading");
    if (still && waited < 30000) { watchPage(n, waited + 8000); return; } // PDF still opening: wait up to ~30 s
    useNative(pdfJob, n, still ? "PDF did not open in 30 s" : "page not drawn in 8 s");
  }, 8000);
}

// Fallback: the browser's own PDF viewer (always works; a click reloads it at the page). Used when the PDF.js
// viewer cannot draw on this PC (blocked script, low memory, ...) - never a silent grey box.
let nativeJob = null;
function useNative(id, n, why) {
  if (!id) return;
  closePdf();
  nativeJob = id;
  $("pdfBox").hidden = true;
  pdfMsg("");
  $("vTitle").textContent = "Highlighted PDF (browser viewer)";
  console.warn("PDF.js viewer not used:", why);
  clog("fallback", { why });
  nativePage(n);
}
function nativePage(n) {
  const old = $("pdfFrame");
  const fr = document.createElement("iframe");
  fr.id = "pdfFrame";
  fr.title = "Highlighted PDF";
  fr.src = "/view/" + nativeJob + "/pdf?marked=1#page=" + n;              // no overlay here: marks burned in
  fr.onload = () => clog("native-loaded", { n });
  if (old) old.replaceWith(fr); else document.querySelector(".pdf-wrap").appendChild(fr);
}
$("prevPage").onclick = () => openPage(Number($("pageNo").value) - 1);
$("nextPage").onclick = () => openPage(Number($("pageNo").value) + 1);
$("pageNo").onchange = () => openPage($("pageNo").value);
$("zoomIn").onclick = () => { if (pdfView && pdfDoc) pdfView.currentScale = Math.min(5, pdfView.currentScale * 1.25); };
$("zoomOut").onclick = () => { if (pdfView && pdfDoc) pdfView.currentScale = Math.max(0.25, pdfView.currentScale / 1.25); };
$("zoomFit").onclick = () => { if (pdfView && pdfDoc) pdfView.currentScaleValue = "page-width"; };
window.addEventListener("resize", () => {
  if (pdfView && pdfDoc && pdfView.currentScaleValue === "page-width") pdfView.currentScaleValue = "page-width";
});

// ---------- new review: back to the start page ----------
function goStart() {
  $("resultView").hidden = true;
  $("newReview").hidden = true;
  $("backBtn").hidden = true;
  $("topbarIn").classList.remove("full");
  $("startView").hidden = false;
  $("status").hidden = true;
  closePdf();
  chosen = null; jobId = null; fileTotal = 0;
  $("file").value = "";
  $("pages").value = "";
  $("pages").placeholder = "All pages — or e.g. 1-30, or 5,9,20-25";
  $("drop").classList.remove("has-file");
  $("fileInfo").hidden = true;
  setDropText("Click to choose a PDF", "or drag and drop it here");
  checkPages();
  loadRecent();
}
// Back / New review / browser Back: all return to the start page
$("backBtn").onclick = () => { if (history.state && history.state.result) history.back(); else goStart(); };
$("newReview").onclick = $("backBtn").onclick;
window.addEventListener("popstate", () => { if (!$("resultView").hidden) goStart(); });

loadRules();
loadRecent();
