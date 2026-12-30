// Selective Search - choose PDF, pick parameters, search, review each value on its page, export to Excel.
// (Shares its code with the BMR Review Agent's page; that app's review parts stay unused here.)
const $ = id => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
let chosen = null, timer = null, jobId = null, total = 0, fileTotal = 0;
let upState = "none", upErr = null;                // the PDF upload: none | reading | done | error (+ its error)
let prepState = "none", prepErr = null, prepTimer = null;   // processing after upload: none | running | ready | error
let all = [], filter = "all", selected = -1;
let decisions = {}, editable = false, clearReasons = [], selId = null;   // reviewer decisions per finding id
// "Search fields" (doc_agent): mode of the result screen, the fields of the parameter list and their values
let mode = "review", templatesN = 0, xvals = [], xfilter = "all", xSel = null;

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

// ---------- error codes (app_errors.py; GET /errors lists them): every error shows message · code · what to do ----------
const CLIENT_ERR = {
  "NET-001": ["The server cannot be reached", "Check that the app is running and the network is up, then try again."],
  "NET-002": ["The server sent an unexpected answer", "Reload the page and try again."],
  "UI-001": ["No PDF uploaded yet", "Upload the BMR in step 1."],
  "UI-002": ["Export locked", "Review every parameter first."],
  "UI-005": ["The PDF is still being processed", "Wait until step 1 says it is ready to search."],
};
class AppErr extends Error {
  constructor(message, code, hint) { super(message); this.code = code || ""; this.hint = hint || ""; }
}
const clientErr = (code, extra) => new AppErr(CLIENT_ERR[code][0] + (extra ? " - " + extra : ""), code, CLIENT_ERR[code][1]);
// fetch + JSON with coded errors: network down -> NET-001, not JSON -> NET-002, API error -> its {detail, code, hint}
async function api(url, opts, fallback) {
  let r, d;
  try { r = await fetch(url, opts); } catch (e) { throw clientErr("NET-001"); }
  try { d = await r.json(); } catch (e) { if (!r.ok) throw clientErr("NET-002", "HTTP " + r.status); throw clientErr("NET-002"); }
  if (!r.ok) {
    const msg = typeof d.detail === "string" ? d.detail : (fallback || "Request failed");
    throw new AppErr(msg, d.code || "HTTP-" + r.status, d.hint || "");
  }
  return d;
}
const asErr = e => e instanceof AppErr ? e : new AppErr((e && e.message) || "Unexpected error", "UI-000", "Reload the page and try again.");
const errLine = e => { e = asErr(e); return e.message + (e.code ? "  [" + e.code + "]" : ""); };
// a status message from a background job: {message, code}
const jobErr = s => new AppErr(s.message || "Stopped with an error", s.code || "JOB-600",
                                "Try again; if it keeps failing, send the code to support.");
// error panel (bottom right): code chip + message + hint; stays until closed or 9 s
function showError(e, title) {
  e = asErr(e);
  let box = $("errPanel");
  if (!box) {
    box = el("div", "err-panel"); box.id = "errPanel"; box.setAttribute("role", "alert");
    document.body.appendChild(box);
  }
  box.textContent = "";
  const head = el("div", "ep-head");
  head.appendChild(el("span", "ep-ic", "!"));
  head.appendChild(el("b", "", title || "Something went wrong"));
  if (e.code) {
    const c = el("button", "ep-code", e.code);
    c.type = "button"; c.title = "Copy the error code";
    c.onclick = () => { navigator.clipboard && navigator.clipboard.writeText(e.code + " " + e.message); c.textContent = "copied"; };
    head.appendChild(c);
  }
  const x = el("button", "ep-x", "×"); x.type = "button"; x.setAttribute("aria-label", "Close");
  x.onclick = () => box.classList.remove("show");
  head.appendChild(x);
  box.appendChild(head);
  box.appendChild(el("div", "ep-msg", e.message));
  if (e.hint) box.appendChild(el("div", "ep-hint", "→ " + e.hint));
  box.classList.remove("show"); void box.offsetWidth; box.classList.add("show");
  clearTimeout(box._h); box._h = setTimeout(() => box.classList.remove("show"), 9000);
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
  if (rest.length) tipBox.appendChild(el("div", "", rest.join(" ")));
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
      card.title = rule.custom ? (rule.rule || rule.name) + "\n(custom rule - not checked automatically)" : rule.rule;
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
    await api("/rules", { method: "POST", headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ name, description, severity }) }, "Could not add the rule");
    $("ruleDlg").close();
    loadRules();
  } catch (err) {
    hint.textContent = errLine(err) + (asErr(err).hint ? " - " + asErr(err).hint : "");
    hint.classList.add("bad");
    $("ruleSave").disabled = false;
  }
});
async function removeRule(id, name) {
  if (!confirm('Remove the custom rule "' + name + '"?')) return;
  try {
    await api("/rules/" + encodeURIComponent(id), { method: "DELETE" }, "Could not remove the rule");
    loadRules();
  } catch (e) { showError(e, "Could not remove the rule"); }
}

// ---------- recent reviews + field searches (listed only; opens on click) ----------
async function loadRecent() {                // the last 5 reviews and the last 5 field searches (server defaults)
  try {
    const reviews = [];                          // this app has selective searches only
    const searches = await fetch("/extract/recent").then(x => x.ok ? x.json() : []).catch(() => []);
    const rows = reviews.concat(searches.map(j => ({ ...j, kind: "fields" })))
      .sort((a, b) => String(b.created || "").localeCompare(String(a.created || "")));
    const box = $("recent");
    box.textContent = "";
    if (!rows.length) { $("recentSec").hidden = true; return; }
    const head = el("div", "rrow head");
    ["File", "Date", "Result", ""].forEach((t, i) => head.appendChild(el("div", i === 1 || i === 2 ? "hide-sm" : "", t)));
    box.appendChild(head);
    rows.forEach(j => {
      const row = el("div", "rrow");
      const fn = el("div", "fname");
      fn.appendChild(el("span", "kind" + (j.kind === "fields" ? " fields" : ""), j.kind === "fields" ? "Selective" : "Review"));
      fn.appendChild(document.createTextNode(j.file));
      if (j.kind === "fields" && j.template) fn.title = j.template;
      row.appendChild(fn);
      row.appendChild(el("div", "hide-sm", String(j.created || "").replace("T", " ").slice(0, 16)));
      const c = el("div", "hide-sm");
      if (j.kind === "fields") c.appendChild(el("span", "pill fields", j.found + " / " + j.fields + " parameters"));
      else c.appendChild(el("span", "pill" + (j.errors ? "" : " ok"), j.errors + " error" + (j.errors === 1 ? "" : "s")));
      row.appendChild(c);
      const b = el("button", "open", "Open");
      b.onclick = () => j.kind === "fields" ? showExtract(j.xid) : showResult(j.job_id, { file: j.file });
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
  chosen = f; jobId = null; fileTotal = 0; upState = "reading";
  prepState = "none"; prepErr = null; clearInterval(prepTimer);
  const mbText = (f.size / 1048576).toFixed(1) + " MB";
  resetPipe();
  $("pfName").textContent = f.name;
  $("pfMeta").textContent = mbText;
  setNode("upload", "run", "Uploading");
  setUp("run", "Uploading the PDF ...", f.name + " · " + mbText);
  setFlow(1);                                        // upload + cache check stay in ①; ② opens only for a new PDF
  $("drop").classList.add("has-file");
  setDropText("Choose another PDF", "or drag and drop it here");
  $("fileInfo").hidden = false;
  $("fiName").textContent = f.name;
  $("fiMeta").textContent = (f.size / 1048576).toFixed(1) + " MB · counting pages ...";
  $("fiPages").textContent = "";
  $("go").disabled = true;
  selCheck();                                        // search looks off; a click says the PDF is still being read
  $("goHint").textContent = "Reading the PDF ...";
  const body = new FormData();
  body.append("file", f);
  try {
    const d = await api("/inspect", { method: "POST", body }, "Upload failed");
    if (chosen !== f) return;                          // another file was picked meanwhile
    jobId = d.job_id; fileTotal = d.total_pages; upState = "done";
    $("fiMeta").textContent = (f.size / 1048576).toFixed(1) + " MB · uploaded";
    $("fiPages").textContent = "";
    $("fiPages").appendChild(el("b", "", String(fileTotal)));
    $("fiPages").appendChild(el("small", "", "pages"));
    $("pages").placeholder = "All " + fileTotal + " pages — or e.g. 1-" + Math.min(30, fileTotal) + ", or 5,9";
    checkPages();
    renderPick();                                      // page numbers are now checked against the real page count
    $("pfMeta").textContent = mbText + " · " + fileTotal + " pages";
    setNode("upload", "done", fileTotal + " pages");
  } catch (e) {
    if (chosen !== f) return;
    upState = "error"; upErr = asErr(e);
    setNode("upload", "err", "Failed");
    setUp("bad", "Upload failed [" + upErr.code + "]", upErr.message + (upErr.hint ? " - " + upErr.hint : ""));
    $("fiMeta").textContent = errLine(upErr);
    $("goHint").textContent = "Upload failed [" + upErr.code + "] - " + (upErr.hint || "choose the PDF again");
    selCheck();
    showError(upErr, "Upload failed");
    return;
  }
  checkPdf(f);
}

// step 1b: right after the upload - already processed (cache found by the PDF's content)? skip straight to the
// parameters; else OCR (Azure DI) + search index run now, with their progress shown in step 1
// ---------- 3-stage flow on the start page: ① upload -> ② process -> ③ search ----------
let flowAt = 1, prepCached = false, flowTimer = null;
function setFlow(n) {
  flowAt = n;
  ["stUpload", "stProcess", "stSearch"].forEach((id, i) => { $(id).hidden = i + 1 !== n; });
  const reach = { 1: true, 2: !!chosen, 3: prepState === "ready" };
  const done = { 1: upState === "done", 2: prepState === "ready", 3: false };
  document.querySelectorAll("#rail li").forEach(li => {
    const s = Number(li.dataset.st);
    li.classList.toggle("on", s === n);
    li.classList.toggle("done", done[s] && s !== n);
    li.querySelector(".rail-btn").disabled = !reach[s];
  });
}
document.querySelectorAll("#rail .rail-btn").forEach(b => { b.onclick = () => setFlow(Number(b.dataset.go)); });

// status line in ① under the file (upload + cache check): kind = run | ok | bad | null (hidden)
function setUp(kind, title, msg) {
  const box = $("upStatus");
  box.hidden = !kind;
  box.className = "up-status" + (kind ? " " + kind : "");
  $("usIc").textContent = kind === "ok" ? "✓" : kind === "bad" ? "!" : "";
  $("usTitle").textContent = title || "";
  $("usMsg").textContent = msg || "";
}
// status header of ② : kind = run | ok | bad
function setPrep(kind, title, msg) {
  const box = $("prepBox");
  box.className = "prep" + (kind ? " " + kind : "");
  $("prepIc").textContent = kind === "ok" ? "✓" : kind === "bad" ? "!" : "";
  $("prepTitle").textContent = title || "";
  $("prepMsg").textContent = msg || "";
}
// overall processing bar of ② (only grows): cache 5% · OCR 8-85% · map 90% · index 96% · done 100%
let procPct = 0;
function setProc(p) {
  procPct = Math.max(procPct, Math.min(100, Math.round(p)));
  $("prepFill").style.width = procPct + "%";
  $("prepPct").textContent = procPct + "%";
}
// rail step 2 says "skipped" for a cached PDF
const RAIL2 = document.querySelector('#rail li[data-st="2"] small').textContent;
function railSkipped(on) {
  const li = document.querySelector('#rail li[data-st="2"]');
  li.classList.toggle("skipped", on);
  li.querySelector("small").textContent = on ? "Skipped - already processed" : RAIL2;
}

// the pipeline of ② : upload -> cache check -> OCR -> document map -> search index
const PIPE = ["upload", "cache", "ocr", "map", "index"];
const PIPE_DONE = { upload: "Uploaded", cache: "New PDF", ocr: "Read", map: "Built", index: "Ready" };
const pnode = n => $("pipe").querySelector(`li[data-n="${n}"]`);
const PIPE_SUB = {};
PIPE.forEach(n => { PIPE_SUB[n] = pnode(n).querySelector("small").textContent; });
let pipeAt = 0;
function setNode(n, state, tag, sub) {
  const li = pnode(n);
  li.className = state || "";
  li.querySelector(".pn-tag").textContent = tag || "";
  if (sub !== undefined) li.querySelector("small").textContent = sub;
}
function resetPipe() {
  PIPE.forEach(n => setNode(n, "", "", PIPE_SUB[n]));
  pipeAt = 0;
  $("ocrBar").hidden = true; $("ocrBar").firstElementChild.style.width = "0";
  $("scanDoc").className = "scan";
  $("procNext").hidden = true;
  clearTimeout(flowTimer);
  procPct = 0; $("prepFill").style.width = "0"; $("prepPct").textContent = "0%";
  railSkipped(false);
  setUp(null);
}
// every step before i is done (a skipped one stays skipped), step i runs; never goes back
function pipeTo(i, tag) {
  i = Math.max(i, pipeAt);
  PIPE.forEach((n, k) => {
    const c = pnode(n).className;
    if (k < i && c !== "skip" && c !== "done") setNode(n, "done", PIPE_DONE[n]);
  });
  if (i < PIPE.length && pnode(PIPE[i]).className !== "skip") setNode(PIPE[i], "run", tag || "Working");
  pipeAt = i;
}
// the server's progress line -> which step is running (Azure "[k/n]" -> OCR percentage)
function pipeFromMessage(m) {
  m = m || "";
  if (/Waiting to process/i.test(m)) { setProc(5); return pipeTo(2, "Queued"); }
  if (/Search index|Meaning vectors/i.test(m)) { setProc(96); return pipeTo(4, "Building"); }
  if (/Document map/i.test(m)) { setProc(92); return pipeTo(4, "Building"); }
  if (/pages read earlier|using saved/i.test(m)) {
    if (pipeAt <= 2) setNode("ocr", "skip", "Done earlier", "Pages were read before - not read again");
    setProc(88);
    return pipeTo(3, "Building");
  }
  if (/Azure result saved|billed this run|Merged/i.test(m)) { setProc(88); return pipeTo(3, "Building"); }
  if (pipeAt > 2) return;
  const k = /\[(\d+)\/(\d+)\]/.exec(m);
  if (k) {
    const pct = Math.round(100 * Number(k[1]) / Number(k[2]));
    $("ocrBar").hidden = false; $("ocrBar").firstElementChild.style.width = pct + "%";
    setProc(8 + 0.77 * pct);
    return pipeTo(2, pct + "%");
  }
  setProc(8);
  pipeTo(2, "Reading");
}

// (named checkPdf: the PDF viewer further down has its own prepare(pages) - one name would replace the other)
async function checkPdf(f) {
  const mb = (f.size / 1048576).toFixed(1) + " MB · ";
  prepState = "running"; prepErr = null; prepCached = false;
  $("fiMeta").textContent = mb + "uploaded";
  pipeTo(1, "Checking");
  setUp("run", "Checking the PDF ...", "Has this PDF been processed before?");
  selCheck();
  let shown = false;                                   // ② opened for this PDF (a new one)
  const onState = s => {
    if (chosen !== f) { clearInterval(prepTimer); return true; }   // another file was picked meanwhile
    if (s.state === "ready") {
      clearInterval(prepTimer);
      prepState = "ready"; prepCached = !!s.cached;
      $("ocrBar").hidden = true;
      $("scanDoc").className = "scan ok";
      $("fiMeta").textContent = mb + (s.cached ? "already processed" : "processed");
      selCheck();
      if (s.cached && !shown) {                        // CACHED: no processing screen - the parameters open at once
        setNode("cache", "done", "Processed before", "This PDF was processed earlier");
        ["ocr", "map", "index"].forEach(n => setNode(n, "skip", "Done earlier"));
        pipeAt = PIPE.length;
        setPrep("ok", "Already processed - ready to search", "This PDF was processed before.");
        railSkipped(true);
        setUp("ok", "Already processed - opening the search", "No need to read the pages again.");
        toast("⚡ Already processed - opening the search");
        clearTimeout(flowTimer);
        flowTimer = setTimeout(() => { if (chosen === f) goToSearch(); }, 450);
        return true;
      }
      pipeTo(PIPE.length);                             // NEW PDF: processing finished on ②
      setProc(100);
      setPrep("ok", "Processed - ready to search", "OCR and search index are saved - next time this PDF opens instantly.");
      setUp("ok", "Processed - ready to search", "");
      $("procNext").hidden = false;
      setFlow(2);
      clearTimeout(flowTimer);                         // ③ opens by itself a moment later (or with the button)
      flowTimer = setTimeout(() => { if (chosen === f && flowAt === 2) goToSearch(); }, 1600);
      return true;
    }
    if (s.state === "error" || s.state === "none") {
      clearInterval(prepTimer);
      prepState = "error"; prepErr = s.state === "error" ? jobErr(s) : new AppErr("Processing did not start", "JOB-605", "Choose the PDF again.");
      setNode(PIPE[Math.min(pipeAt, PIPE.length - 1)], "err", "Failed");
      $("scanDoc").className = "scan bad";
      setPrep("bad", "Processing failed [" + prepErr.code + "]", prepErr.message);
      setUp("bad", "Processing failed [" + prepErr.code + "]", prepErr.message);
      selCheck();
      showError(prepErr, "Processing the PDF failed");
      return true;
    }
    // NEW PDF (not in cache): ② opens with the processing bar while Azure DI reads it
    if (pipeAt < 2) setNode("cache", "done", "New PDF", "First time for this PDF - it is read once and saved");
    setProc(5);
    pipeFromMessage(s.message);
    setPrep("run", "Processing the PDF ...", s.message || "Starting ...");
    setUp("run", "New PDF - processing ...", "Azure Document Intelligence is reading the pages");
    if (!shown) { shown = true; setFlow(2); }
    selCheck();
    return false;
  };
  try {
    if (onState(await api("/extract/prepare/" + jobId, { method: "POST" }, "Processing failed"))) return;
  } catch (e) { onState({ state: "error", message: asErr(e).message, code: asErr(e).code }); return; }
  const id = jobId;
  clearInterval(prepTimer);
  prepTimer = setInterval(async () => {
    try { onState(await api("/extract/prepare/" + id, undefined, "Status failed")); }
    catch (e) { if (chosen === f) onState({ state: "error", message: asErr(e).message, code: asErr(e).code }); }
  }, 2000);
}
// the PDF is ready: ③ opens - file summary, parameters, search button
function goToSearch() {
  if (prepState !== "ready" || !chosen) return;
  clearTimeout(flowTimer);
  $("rsName").textContent = chosen.name;
  $("rsMeta").textContent = fileTotal + " pages · " + (chosen.size / 1048576).toFixed(1) + " MB";
  $("rsBadge").textContent = prepCached ? "⚡ Already processed" : "✓ Processed now";
  $("rsBadge").className = "rs-badge" + (prepCached ? "" : " new");
  $("paramPicker").open = true;
  setFlow(3);
  $("rail").scrollIntoView({ behavior: "smooth", block: "start" });
}
$("procNext").onclick = goToSearch;
const chooseAnother = () => { setFlow(1); $("file").value = ""; $("file").click(); };
$("procBack").onclick = chooseAnother;
$("rsChange").onclick = chooseAnother;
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
// page(s) of one parameter (Selective search): '12', '12-14', '11, 107'; blank = whole PDF
function fieldPagesError(text) {
  const t = String(text || "").trim();
  if (!t) return null;
  if (!/^\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*$/.test(t)) return "Write pages like 12, 12-14 or 11, 107";
  for (const part of t.split(",")) {
    const [a, b] = part.split("-").map(s => Number(s.trim()));
    const hi = b || a;
    if (a < 1 || a > hi) return "Pages start at 1, ranges go low-high";
    if (hi - a > 20) return "At most 21 pages in one range";
    if (fileTotal && hi > fileTotal) return "The PDF has " + fileTotal + " pages";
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
  selCheck();
}
$("pages").oninput = checkPages;

// Selective search: ready when a PDF is uploaded, at least one parameter is selected and every page box is valid
// why the search cannot start yet: {code, msg, hint} - shown in a pop-up over the button when it is clicked
function searchBlock() {
  const bad = pickedFields().filter(f => fieldPagesError(f.pages)).length;
  if (!jobId) {
    if (upState === "reading") return { code: "UI-004", msg: "The PDF is still being read", hint: "Wait a moment - the search can start once the page count is shown in step 1." };
    if (upState === "error") return { code: (upErr && upErr.code) || "UP-102", msg: "Upload failed" + (upErr ? ": " + upErr.message : ""),
                                      hint: (upErr && upErr.hint) || "Choose the PDF again in step 1." };
    return { code: "UI-001", msg: "No PDF uploaded yet", hint: "Upload the BMR PDF in step 1 (left)." };
  }
  if (prepState === "running") return { code: "UI-005", msg: "The PDF is still being processed", hint: "OCR and the search index are being built - the search can start as soon as step 1 says it is ready." };
  if (prepState === "error") return { code: (prepErr && prepErr.code) || "JOB-605", msg: "Processing the PDF failed" + (prepErr ? ": " + prepErr.message : ""),
                                      hint: (prepErr && prepErr.hint) || "Choose the PDF again in step 1." };
  if (bad) return { code: "SS-408", msg: "Page numbers of " + bad + " parameter" + (bad > 1 ? "s are" : " is") + " not valid",
                    hint: "Fix the red page boxes - pages like 12, 12-14 or 11, 107, within the " + fileTotal + " pages of the PDF." };
  if (!canSearch()) return { code: "SS-406", msg: "No parameter selected", hint: "Tick at least one parameter in step 2, or add one." };
  return null;
}
function selCheck() {
  const n = pickedFields().length, why = searchBlock();
  $("search").disabled = false;                      // stays clickable: a click while blocked opens the pop-up
  $("search").classList.toggle("off", !!why);
  $("search").setAttribute("aria-disabled", String(!!why));
  $("selHint").classList.remove("bad", "wait");
  $("selHint").textContent = why ? (why.code === "UI-004" ? "Reading the PDF ..." : why.code === "UI-005" ? "Processing the PDF ..." : "") : "Ready - " + (n ? n + " parameter" + (n > 1 ? "s" : "") : "all parameters") + " · " + fileTotal + "-page PDF";
  if (!why) hideSearchPop();
  else if ($("searchPop") && !$("searchPop").hidden) showSearchPop(why);   // open pop-up follows the change
}
function showSearchPop(why) {
  let pop = $("searchPop");
  if (!pop) {
    pop = el("div", "search-pop"); pop.id = "searchPop"; pop.setAttribute("role", "alert");
    $("search").parentElement.appendChild(pop);
  }
  pop.textContent = "";
  const head = el("div", "sp-head");
  head.appendChild(el("span", "ep-ic", "!"));
  head.appendChild(el("b", "", why.msg));
  head.appendChild(el("span", "sp-code", why.code));
  const x = el("button", "ep-x", "×"); x.type = "button"; x.setAttribute("aria-label", "Close"); x.onclick = hideSearchPop;
  head.appendChild(x);
  pop.appendChild(head);
  pop.appendChild(el("div", "sp-hint", "→ " + why.hint));
  if (pop.hidden || pop.dataset.code !== why.code) {  // shake when it opens or the reason changes, not on every key
    pop.classList.remove("shake"); void pop.offsetWidth; pop.classList.add("shake");
  }
  pop.dataset.code = why.code;
  pop.hidden = false;
  clearTimeout(pop._h); pop._h = setTimeout(hideSearchPop, 7000);
}
function hideSearchPop() { if ($("searchPop")) $("searchPop").hidden = true; }

// ---------- landing page: two tabs - BMR Review | Selective search (ONE upload, shown in the open tab) ----------
let startMode = "review";
function setStart(m) {
  startMode = m;
  const sel = m === "sel";
  $("tabReview").classList.toggle("on", !sel);
  $("tabSel").classList.toggle("on", sel);
  $("tabReview").setAttribute("aria-selected", String(!sel));
  $("tabSel").setAttribute("aria-selected", String(sel));
  $("reviewPane").hidden = sel;
  $("selPane").hidden = !sel;
  $("howSec").hidden = sel;                          // review-only sections
  $("rulesSec").hidden = sel;
  const slot = $(sel ? "upSlotSel" : "upSlotReview");  // the uploaded PDF moves along with the tab
  slot.appendChild($("drop"));
  slot.appendChild($("fileInfo"));
  checkPages();
}
$("tabReview").onclick = () => setStart("review");
$("tabSel").onclick = () => setStart("sel");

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
  $("search").disabled = true;
  $("goHint").textContent = "Review running - keep this page open";
  $("status").hidden = false;
  $("steps").hidden = false;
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
    const data = await api("/start/" + jobId, { method: "POST", body }, "Start failed");
    $("state").textContent = "Reviewing " + data.file + " (pages: " + data.pages + " of " + data.total_pages + ")";
    setBadge("running");
    setStep(1);
    poll(data.job_id);
  } catch (e) { fail(e); }
};

function poll(id) {
  clearInterval(timer);
  timer = setInterval(async () => {
    try {
      const s = await api("/status/" + id, undefined, "Status failed");
      $("msg").textContent = s.message || "";
      const step = stepFrom(s.message);
      if (step) setStep(step);
      if (s.state === "done") { clearInterval(timer); setStep(5); showResult(id, s); }
      else if (s.state === "error") { clearInterval(timer); fail(jobErr(s)); }
    } catch (e) { clearInterval(timer); fail(e); }
  }, 2000);
}

// the progress card: the error with its code and what to do
function fail(e) {
  e = typeof e === "string" ? new AppErr(e, "", "") : asErr(e);
  $("bar").style.display = "none";
  $("state").className = "error";
  $("state").textContent = "Error: " + e.message;
  if (e.code) { const c = el("span", "err-code", e.code); $("state").appendChild(c); }
  $("msg").textContent = e.hint ? "→ " + e.hint : "";
  setBadge("error", "error");
  checkPages();
  $("goHint").textContent = "Fix the problem and try again" + (e.code ? " [" + e.code + "]" : "");
  if (startMode === "sel" && !$("startView").hidden)  // selective search: the error pops up over the Search button
    showSearchPop({ code: e.code || "JOB-602", msg: e.message, hint: e.hint || "Fix the problem and search again." });
}
// at least one field chosen (from the list, or typed); with no picker loaded the whole list is searched
function canSearch() { return xpick.length ? pickedFields().length > 0 : !!(templatesN && $("tpl").value); }

// ---------- Search fields: parameter lists, start, progress ----------
async function loadTemplates() {
  const sel = $("tpl");
  try {
    const rows = await api("/extract/templates", undefined, "Parameter lists not available");
    sel.textContent = "";
    rows.forEach(t => { sel.appendChild(el("option", "", t.name + (t.fields ? " (" + t.fields + " fields)" : ""))).value = t.id; });
    if (!rows.length) sel.appendChild(el("option", "", "No parameter list in doc_agent/templates [SS-405]")).value = "";
    templatesN = rows.length;
  } catch (e) {
    sel.textContent = "";
    sel.appendChild(el("option", "", "Selective search is not available on this server [" + asErr(e).code + "]")).value = "";
    templatesN = 0;
  }
  $("tplBox").hidden = templatesN === 1;             // one parameter list: nothing to choose
  await loadFields();
}
$("tpl").onchange = loadFields;

// ---------- parameter table: the configured parameters (page + section editable) + parameters added by the user ----------
// one per Excel row: {id, name, stage, pages, section, on, custom, pages0, section0}  (…0 = as configured)
let xpick = [];
async function loadFields() {
  const custom = xpick.filter(f => f.custom);       // added parameters stay when another list is chosen
  xpick = [];
  const id = $("tpl").value;
  if (id) {
    try {
      const r = await fetch("/extract/templates/" + encodeURIComponent(id) + "/fields");
      if (r.ok) xpick = (await r.json()).map(f => ({ ...f, pages: f.pages || "", section: f.section || "", on: true,
                                                      pages0: f.pages || "", section0: f.section || "",
                                                      critical: !!f.critical, critical0: !!f.critical }));
    } catch (e) { /* table stays empty: the whole list is searched */ }
  }
  xpick = xpick.concat(custom.filter(c => !xpick.some(f => f.name.toLowerCase() === c.name.toLowerCase())));
  renderPick();
}
function pickedFields() { return xpick.filter(f => f.on); }
const normPg = t => String(t || "").replace(/\s+/g, "").replace(/,/g, ", ");
const pgChanged = f => !f.custom && normPg(f.pages) !== normPg(f.pages0);
const secChanged = f => !f.custom && String(f.section || "").trim() !== String(f.section0 || "").trim();
const critChanged = f => !f.custom && !!f.critical !== !!f.critical0;
const pickText = f => (f.name + " " + (f.stage || "") + " " + (f.section || "")).toLowerCase();

function cellInput(f, key, ph, max) {                // page / section box of one row, edited in place
  const i = document.createElement("input");
  i.type = "text"; i.maxLength = max; i.placeholder = ph; i.value = f[key] || "";
  const mark = () => {
    const err = key === "pages" ? fieldPagesError(f.pages) : null;
    i.classList.toggle("bad", !!err);
    i.classList.toggle("chg", !err && (key === "pages" ? pgChanged(f) : secChanged(f)));
    i.title = err || (key === "pages" ? (f.custom && !f.pages ? "Blank = searched in the whole PDF" : "")
                                     : (f.section || ""));
  };
  i.oninput = () => { f[key] = i.value; mark(); markRow(f); selCheck(); };
  mark();
  return i;
}
function markRow(f) {                                // show / hide the reset button when page or section changed
  const tr = $("xList").querySelector(`tr[data-k="${CSS.escape(f.name)}"]`);
  const rs = tr && tr.querySelector("button.reset");
  if (rs) rs.hidden = !(pgChanged(f) || secChanged(f));
}
function renderPick() {
  const box = $("xList"), q = $("xFilter").value.trim().toLowerCase();
  box.textContent = "";
  const rows = xpick.filter(f => !q || pickText(f).includes(q));
  if (!rows.length) {
    const tr = el("tr"), td = el("td", "none", xpick.length ? "No parameter matches the filter." : "No parameters - add one below.");
    td.colSpan = 5; tr.appendChild(td); box.appendChild(tr);
  }
  let stage = null;
  rows.forEach(f => {
    const st = f.custom ? "Added parameters" : (f.stage || "");
    if (st !== stage) {                              // stage titles of the list (Dispensing, Co-sift I, ...)
      stage = st;
      if (st) { const h = el("tr", "stage"), td = el("td", "", st); td.colSpan = 5; h.appendChild(td); box.appendChild(h); }
    }
    const tr = el("tr", f.on ? "" : "off");
    tr.dataset.k = f.name;
    const c0 = el("td");
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.checked = f.on;
    cb.setAttribute("aria-label", "Search " + f.name);
    cb.onchange = () => { f.on = cb.checked; tr.classList.toggle("off", !f.on); pickCount(); };
    c0.appendChild(cb);
    const c1 = el("td");
    c1.appendChild(el("span", "pname", f.name));
    if (f.custom) c1.appendChild(el("span", "tag-new", "added"));
    const ct = el("button", "crit-tog" + (f.critical ? " on" : ""), "critical");   // OC-04
    ct.type = "button";
    ct.setAttribute("aria-pressed", f.critical ? "true" : "false");
    ct.title = f.critical ? "Critical field: always checked one by one (click to unmark)"
                          : "Mark as critical: always checked one by one, never accepted in bulk";
    ct.onclick = () => { f.critical = !f.critical; renderPick(); };
    c1.appendChild(ct);
    const c2 = el("td"); c2.appendChild(cellInput(f, "pages", f.custom ? "whole PDF" : "page(s)", 40));
    const c3 = el("td"); c3.appendChild(cellInput(f, "section", "BMR section", 160));
    const c4 = el("td", "c-act");
    if (f.custom) {
      const del = el("button", "", "×");
      del.type = "button"; del.title = "Remove this added parameter";
      del.onclick = () => { xpick = xpick.filter(x => x !== f); renderPick(); };
      c4.appendChild(del);
    } else {
      const rs = el("button", "reset", "↺");
      rs.type = "button"; rs.title = "Back to the configured page and section";
      rs.hidden = !(pgChanged(f) || secChanged(f));
      rs.onclick = () => { f.pages = f.pages0; f.section = f.section0; renderPick(); };
      c4.appendChild(rs);
    }
    [c0, c1, c2, c3, c4].forEach(c => tr.appendChild(c));
    box.appendChild(tr);
  });
  pickCount();
}
function pickCount() {
  const n = pickedFields().length, all = xpick.length;
  $("xpickCount").textContent = n === all ? "All " + all : n + " of " + all;
  checkPages();
}
function setAll(on) {                              // Select all / Clear act on the rows shown by the filter
  const q = $("xFilter").value.trim().toLowerCase();
  xpick.forEach(f => { if (!q || pickText(f).includes(q)) f.on = on; });
  renderPick();
}
function addField() {
  const name = $("xNew").value.replace(/\s+/g, " ").trim();
  const pages = $("xNewPg").value.trim(), section = $("xNewSec").value.replace(/\s+/g, " ").trim();
  if (!name) { $("xNew").focus(); return; }
  const err = fieldPagesError(pages);
  $("xNewPg").classList.toggle("bad", !!err);
  $("xNewPg").title = err || "";
  if (err) { $("xNewPg").focus(); return; }
  const have = xpick.find(f => f.name.toLowerCase() === name.toLowerCase());
  if (have) {                                        // already in the list: select it, use the page / section given
    have.on = true;
    if (pages) have.pages = pages;
    if (section) have.section = section;
  } else xpick.push({ name, stage: "", pages, section, on: true, custom: true });
  ["xNew", "xNewPg", "xNewSec"].forEach(id => { $(id).value = ""; });
  $("xFilter").value = "";
  renderPick();
  const wrap = $("xList").closest(".ptab-wrap");
  if (!have) wrap.scrollTop = wrap.scrollHeight;     // show the new row
  $("xNew").focus();
}
$("xAll").onclick = () => setAll(true);
$("xNone").onclick = () => setAll(false);
$("xFilter").oninput = renderPick;
$("xAdd").onclick = addField;
["xNew", "xNewPg", "xNewSec"].forEach(id => {
  $(id).onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); addField(); } };
});
$("xNewPg").oninput = () => $("xNewPg").classList.remove("bad");

$("search").onclick = async () => {
  const why = searchBlock();
  if (why) { showSearchPop(why); return; }           // not ready: say why, over the button
  hideSearchPop();
  $("go").disabled = true;
  $("search").disabled = true;
  $("selHint").textContent = "Selective search running - keep this page open";
  $("status").hidden = false;
  $("steps").hidden = true;                          // the review's steps do not apply here: the message tells the field
  $("bar").style.display = "block";
  $("state").className = "";
  $("state").textContent = "Starting selective search ...";
  $("msg").textContent = "";
  setBadge("starting");
  $("status").scrollIntoView({ behavior: "smooth", block: "center" });
  const body = new FormData();
  body.append("template", $("tpl").value);
  const picked = pickedFields();
  // all configured rows unchanged -> the server reads the whole list; else each chosen row, with the page / section
  // the user set (they replace the configured ones) and the added parameters
  // the critical flag goes along when it differs from the list (or for an added parameter)
  if (xpick.length && (picked.length < xpick.length ||
                       picked.some(f => f.custom || pgChanged(f) || secChanged(f) || critChanged(f))))
    body.append("fields", JSON.stringify(picked.map(f => {
      if (f.custom) return { name: f.name, pages: f.pages.trim(), section: f.section.trim(), critical: !!f.critical };
      const o = { id: f.id };
      if (pgChanged(f) || secChanged(f)) Object.assign(o, { pages: f.pages.trim(), section: f.section.trim() });
      if (critChanged(f)) o.critical = !!f.critical;
      return Object.keys(o).length > 1 ? o : f.id;
    })));
  try {
    const d = await api("/extract/start/" + jobId, { method: "POST", body }, "Start failed");
    $("state").textContent = "Searching " + d.file + " · " + d.template;
    setBadge("running");
    pollExtract(d.xid);
  } catch (e) { fail(e); }
};

// queued / running -> progress on the start page; partial (reference pages done) -> results open, the whole-PDF
// search goes on and its values are added when it is done
function pollExtract(id) {
  clearInterval(timer);
  timer = setInterval(async () => {
    try {
      const s = await api("/extract/status/" + id, undefined, "Status failed");
      const open = mode === "extract" && xid === id && !$("resultView").hidden;
      if (open) showBanner(s.state === "partial" ? "Reviewing can start · " + (s.message || "searching the whole PDF ...") : "");
      else $("msg").textContent = s.message || "";
      if (s.state === "partial" && !open) { setBadge("partial", "done"); showExtract(id); }
      else if (s.state === "done") {
        clearInterval(timer);
        if (open) {                                    // done; with a code = the whole-PDF part stopped (JOB-603)
          showBanner(s.code ? errLine(jobErr(s)) + " - the reference-page values can still be reviewed" : "", !!s.code);
          refreshExtract();
        } else { setBadge("done", "done"); showExtract(id); }
      } else if (s.state === "error") { clearInterval(timer); if (open) showBanner("Error: " + errLine(jobErr(s)), true); else fail(jobErr(s)); }
    } catch (e) { clearInterval(timer); if (!(mode === "extract" && xid === id)) fail(e); else showError(e, "Search status not available"); }
  }, 2000);
}

// ---------- result screen: review (findings) or field search (reference-guided parameters) ----------
function setMode(m) {
  mode = m;
  const x = m === "extract";
  $("cntErrBox").hidden = x;
  ["cntFoundBox", "cntChkBox", "cntRevBox", "cntMissBox", "xRing", "xSearchBox", "xWhoBox"].forEach(id => { $(id).hidden = !x; });
  xq = ""; $("xSearch").value = ""; $("xSearchN").textContent = "";
  $("dlPdf").hidden = x; $("dlDoc").hidden = x; $("dlXls").hidden = !x; $("xMatrixBtn").hidden = !x;
  $("fTitle").textContent = x ? "Parameters" : "Findings";
  const cols = $("fCols");
  cols.textContent = "";
  cols.className = "f-cols" + (x ? " x" : "");
  cols.hidden = x;                                   // the parameter cards carry their own layout
  if (!x) ["Page", "Rule", "Error / Reason"].forEach(t => cols.appendChild(el("div", "", t)));
  $("fFoot").textContent = "";
  if (x) {                                           // keyboard help for the review
    $("fFoot").appendChild(document.createTextNode("Keys: "));
    [["C", "correct"], ["W", "wrong"], ["U", "under review"], ["E", "edit"], ["J / K", "next / previous"], ["/", "search"]].forEach(([k, t], i) => {
      if (i) $("fFoot").appendChild(document.createTextNode(" · "));
      $("fFoot").appendChild(el("kbd", "", k));
      $("fFoot").appendChild(document.createTextNode(" " + t));
    });
  } else $("fFoot").textContent = "Click a finding to show its box on the page · Clear an error and its box goes away";
  $("vTitle").textContent = x ? "PDF" : "Highlighted PDF";
  $("fCleared").hidden = true;
  const old = document.querySelector(".x-banner");
  if (old) old.remove();
}

// state of the field search on screen
let xid = null, xitems = [], xwhole = {}, xreview = {}, xmeta = {}, xItem = null, xEdit = null, xOpen = {};
const xById = {};                                    // value id -> value (reference pages + whole PDF)
const vkey = v => String(v.value || "").replace(/[\s,]/g, "").toLowerCase() + "|" + v.page;

async function fetchExtract(id) {
  const data = await api("/extract/result/" + id, undefined, "Result not found");
  return data;
}
function takeExtract(data) {
  xmeta = data.meta || {};
  xitems = data.items || [];
  xwhole = data.whole || {};
  xreview = data.review || {};
  Object.keys(xById).forEach(k => delete xById[k]);
  xvals = [];
  xitems.forEach(it => it.values.forEach(v => { v.item = it; xById[v.id] = v; xvals.push(v); }));
  Object.values(xwhole).forEach(w => w.values.forEach(v => { v.whole = w; xById[v.id] = v; }));
}

async function showExtract(id) {
  let data;
  try { data = await fetchExtract(id); } catch (e) { showError(e, "Could not open the search"); return; }
  setMode("extract");
  xid = id; xItem = null; xSel = null; xEdit = null; xOpen = {}; xfilter = "all";
  xWasReady = null;                                  // no "ready" toast for a search opened already complete
  takeExtract(data);
  total = Number(xmeta.total_pages) || 0;
  $("sumFile").textContent = xmeta.file || "";
  $("dlXls").href = "/extract/download/" + id;        // locked until every parameter is reviewed (xCounts)
  $("pageOf").textContent = total ? "of " + total : "";
  xRefresh();
  const first = xitems.find(it => it.values.length);
  if (first) selectItem(first, true); else openPage(1);
  loadPdf(id);
  $("startView").hidden = true;
  $("resultView").hidden = false;
  $("newReview").hidden = false;
  $("homeBtn").hidden = false;                       // selective search: way back to the home page
  $("topbarIn").classList.add("full");
  window.scrollTo(0, 0);
  if (xmeta.state === "partial" || xmeta.whole_state === "running") {
    showBanner("Reviewing can start · the whole-PDF search is still running ...");
    pollExtract(id);
  } else if (xmeta.whole_state === "error") showBanner("The whole-PDF search did not finish - only the reference-page values are shown.", true);
}
async function refreshExtract() {                   // whole-PDF values arrived: same screen, more data
  try { takeExtract(await fetchExtract(xid)); } catch (e) { return; }
  $("sumMeta").textContent = metaLine();
  xRefresh();
  drawAllBoxes();
}
function showBanner(text, err) {
  let b = document.querySelector(".x-banner");
  if (!text) { if (b) b.remove(); return; }
  if (!b) { b = el("div", "x-banner"); $("fCols").after(b); }
  b.className = "x-banner" + (err ? " err" : "");
  b.textContent = text;
}
function metaLine() {
  return [xmeta.template_name ? "Fields: " + xmeta.template_name : "",
          xmeta.time_s ? "Time: " + xmeta.time_s + " s" : xmeta.time_ref_s ? "Reference pages: " + xmeta.time_ref_s + " s" : ""]
    .filter(Boolean).join(" · ");                    // Azure cost / LLM tokens: printed in the server console only
}

// ---- one parameter's state
const bestOf = it => it.values.find(v => v.best) || it.values[0] || null;
function chosenOf(it) { const r = xreview[it.id]; return (r && r.vid && xById[r.vid]) || bestOf(it); }
function stateOf(it) {
  const r = xreview[it.id];
  if (r) return r.decision;                          // correct | wrong | edited | review (under review)
  const b = bestOf(it);
  if (!b) return "missing";
  // the agent decides (config.ini [answer] min_confidence / min_confidence_printed, ambiguity, calculation)
  return b.status === "found" ? "open" : "check";
}
const DONE = ["correct", "edited", "wrong", "review"];   // a decision was taken (export needs one for every parameter)
const isDone = it => DONE.includes(stateOf(it));
const STATE_TEXT = { correct: "✓ Correct", edited: "✎ Edited", wrong: "✗ Wrong", review: "⚑ Under review",
                     open: "", check: "To review", missing: "Not found" };
function elsewhere(it) {                             // whole-PDF values that are not already a suggestion
  const w = xwhole[(it.term || "").toLowerCase()];
  if (!w) return null;
  const mine = new Set(it.values.map(vkey));
  return w.values.filter(v => !mine.has(vkey(v)));
}
// confidence: a small meter + %, coloured by level (high >= 90 %, medium >= 80 %, low below)
const confTier = c => c == null ? "na" : c >= 0.9 ? "hi" : c >= 0.8 ? "mid" : "lo";
function confChip(v) {
  const c = v.confidence;
  const s = el("span", "conf " + confTier(c));
  const m = el("span", "meter"), f = document.createElement("i");
  f.style.width = (c == null ? 0 : Math.round(c * 100)) + "%";
  m.appendChild(f);
  s.appendChild(el("span", "lbl", "Confidence"));
  s.appendChild(m);
  s.appendChild(el("span", "", c == null ? "–" : Math.round(c * 100) + "%"));
  s.title = "Confidence of the text this value was read from" + (v.handwritten ? " (handwritten)" : "") +
            (c == null ? "" : " · " + { hi: "high", mid: "medium", lo: "low - check on the PDF" }[confTier(c)]);
  return s;
}

function xRefresh() { xCounts(); buildXChips(); renderFields(); }
let xWasReady = false;
function xCounts() {
  const n = s => xitems.filter(it => stateOf(it) === s).length;
  const done = xitems.filter(isDone).length, totalN = xitems.length;
  $("cntFound").textContent = done;
  $("cntFoundTxt").textContent = "of " + totalN + " reviewed";
  const todo = xitems.filter(it => inFilter(it, "todo")).length;
  $("cntChk").textContent = todo;
  $("cntChkBox").hidden = !todo;
  $("cntRev").textContent = n("review");
  $("cntRevBox").hidden = !n("review");
  $("cntMiss").textContent = n("missing");
  $("cntMissBox").hidden = !n("missing");
  $("sumMeta").textContent = metaLine();
  drawRing({ correct: n("correct") + n("edited"), review: n("review"), wrong: n("wrong") }, done, totalN);
  // export: only when every parameter has a decision (correct, edited, wrong or under review)
  const left = totalN - done;
  $("dlXls").classList.toggle("locked", left > 0);
  $("dlXls").classList.toggle("ready", left === 0 && totalN > 0);
  $("dlXls").setAttribute("aria-disabled", String(left > 0));
  $("dlXls").title = left > 0 ? "Review every parameter to export - " + left + " left"
                              : "The reference Excel filled with the reviewed values (+ Confidence and Review columns)";
  if (left === 0 && totalN > 0 && !xWasReady && xWasReady !== null)
    toast("All " + totalN + " parameters reviewed" + (n("review") ? " · " + n("review") + " under review" : "") + " - Excel ready to export");
  xWasReady = left === 0 && totalN > 0;
}
// progress ring in the summary: green = correct / edited, amber = under review, red = wrong, grey = left
function drawRing(parts, done, totalN) {
  const ring = $("xRing");
  ring.hidden = mode !== "extract";
  if (ring.hidden) return;
  const pct = k => totalN ? 100 * parts[k] / totalN : 0;
  const a = pct("correct"), b = a + pct("review"), c = b + pct("wrong");
  ring.style.setProperty("--ring", `conic-gradient(var(--ok) 0 ${a}%, #f0a500 ${a}% ${b}%, var(--err) ${b}% ${c}%, #e7edf2 ${c}% 100%)`);
  $("xRingPct").textContent = (totalN ? Math.round(100 * done / totalN) : 0) + "%";
  ring.title = `${parts.correct} correct / edited · ${parts.review} under review · ${parts.wrong} wrong · ${totalN - done} left`;
}
// ---------- OCR confidence matrix: every detected value with its OCR confidence, by band x printed / handwritten ----------
// No correct values needed: it shows how sure the OCR was about what it read, not whether the value is right.
const MTX_BANDS = [
  ["hi", "≥ 95%", "very high", c => c != null && c >= 0.95],
  ["g", "90 – 95%", "high", c => c != null && c >= 0.9 && c < 0.95],
  ["mid", "80 – 90%", "medium", c => c != null && c >= 0.8 && c < 0.9],
  ["lo", "< 80%", "low - check on the PDF", c => c != null && c < 0.8],
  ["na", "No score", "calculated / not read by OCR", c => c == null],
];
let mtxPick = null;                                   // {band, type} cell picked in the grid, or null = all
function mtxRows() {                                  // one row per parameter: the value shown for it (chosen / best)
  return xitems.map((it, i) => {
    const v = chosenOf(it);
    const c = v ? v.confidence : null;
    const band = !v ? "nf" : (MTX_BANDS.find(b => b[3](c)) || MTX_BANDS[4])[0];
    return { n: i + 1, it, v, conf: c, band, type: !v ? "-" : v.handwritten ? "hw" : "pr" };
  });
}
function openMatrix() {
  mtxPick = null;
  renderMatrix();
  $("mtxDlg").showModal();
}
function renderMatrix() {
  const rows = mtxRows(), N = rows.length;
  const scored = rows.filter(r => r.conf != null);
  const mean = scored.length ? scored.reduce((s, r) => s + r.conf, 0) / scored.length : null;
  $("mtxSub").textContent = (xmeta.file || "") + " · " + N + " parameters · " + scored.length + " with an OCR score" +
    (mean != null ? " · mean " + Math.round(mean * 1000) / 10 + "%" : "") +
    " · " + rows.filter(r => r.band === "hi").length + " at 95% or more";
  // grid: band rows x Printed | Handwritten | Total | share
  const g = $("mtxGrid");
  g.textContent = "";
  const hr = el("tr");
  ["OCR confidence", "Printed", "Handwritten", "Total", "Share of parameters"].forEach(t => hr.appendChild(el("th", "", t)));
  g.appendChild(hr);
  const bands = MTX_BANDS.map(b => [b[0], b[1], b[2]]).concat([["nf", "Not found", "no value detected"]]);
  const cell = (band, type, list) => {
    const td = el("td");
    const b = el("button", "cell" + (!list.length ? " zero" : "") +
                 (mtxPick && mtxPick.band === band && mtxPick.type === type ? " on" : ""));
    b.type = "button";
    b.appendChild(el("b", "", String(list.length)));
    b.appendChild(el("span", "", N ? Math.round(100 * list.length / N) + "%" : "0%"));
    if (list.length) b.onclick = () => { mtxPick = { band, type }; renderMatrix(); };
    td.appendChild(b);
    return td;
  };
  bands.forEach(([key, label, sub]) => {
    const inBand = rows.filter(r => r.band === key);
    const tr = el("tr");
    const th = el("td"), lab = el("div", "band");
    lab.appendChild(el("i", "b-" + (key === "nf" ? "na" : key)));
    lab.appendChild(el("span", "", label));
    lab.appendChild(el("small", "", sub));
    th.appendChild(lab);
    tr.appendChild(th);
    tr.appendChild(key === "nf" ? el("td", "", "–") : cell(key, "pr", inBand.filter(r => r.type === "pr")));
    tr.appendChild(key === "nf" ? el("td", "", "–") : cell(key, "hw", inBand.filter(r => r.type === "hw")));
    tr.appendChild(cell(key, "all", inBand));
    const sh = el("td"), sd = el("div", "share"), bar = el("div", "sbar"), fi = document.createElement("i");
    fi.className = "b-" + (key === "nf" ? "na" : key);
    fi.style.width = (N ? 100 * inBand.length / N : 0) + "%";
    bar.appendChild(fi); sd.appendChild(bar); sh.appendChild(sd);
    tr.appendChild(sh);
    g.appendChild(tr);
  });
  const tot = el("tr", "tot");
  tot.appendChild(el("td", "", "  Total"));
  tot.firstChild.style.padding = "9px 12px";
  [["pr", rows.filter(r => r.type === "pr")], ["hw", rows.filter(r => r.type === "hw")], ["all", rows]].forEach(([t, l]) => {
    const td = el("td", "", String(l.length)); td.style.padding = "9px 10px"; tot.appendChild(td);
  });
  tot.appendChild(el("td", "", ""));
  g.appendChild(tot);

  // list: every parameter (or the picked cell) - detected value + its OCR confidence
  const pick = mtxPick;
  const shown = rows.filter(r => !pick || (r.band === pick.band && (pick.type === "all" || r.type === pick.type)))
                    .sort((a, b) => (a.conf == null) - (b.conf == null) || (a.conf || 0) - (b.conf || 0) || a.n - b.n);
  const bandName = k => (bands.find(b => b[0] === k) || [])[1];
  $("mtxListTitle").textContent = pick ? bandName(pick.band) + (pick.type === "pr" ? " · printed" : pick.type === "hw" ? " · handwritten" : "") +
                                         " - " + shown.length + " value" + (shown.length === 1 ? "" : "s")
                                       : "All detected values - lowest confidence first";
  $("mtxAll").hidden = !pick;
  const t = $("mtxList");
  t.textContent = "";
  const h = el("tr");
  ["#", "Parameter", "Detected value", "Page", "OCR confidence", "Type", "Review"].forEach(x => h.appendChild(el("th", "", x)));
  t.appendChild(h);
  shown.forEach(r => {
    const tr = el("tr", "row");
    tr.title = "Show it on the PDF";
    tr.appendChild(el("td", "stg", String(r.n)));
    const p = el("td"); p.appendChild(el("div", "", r.it.name)); if (r.it.stage) p.appendChild(el("div", "stg", r.it.stage));
    tr.appendChild(p);
    tr.appendChild(el("td", "val", r.v ? (r.v.text || r.v.value) : "– not found –"));
    tr.appendChild(el("td", "", r.v && r.v.page ? "p." + r.v.page : "–"));
    const c = el("td"); if (r.v) c.appendChild(confChip(r.v)); else c.textContent = "–";
    tr.appendChild(c);
    const ty = el("td");
    if (r.type !== "-") ty.appendChild(el("span", "typ" + (r.type === "hw" ? " hw" : ""), r.type === "hw" ? "handwritten" : "printed"));
    tr.appendChild(ty);
    tr.appendChild(el("td", "stg", STATE_TEXT[stateOf(r.it)] || "not reviewed"));
    tr.onclick = () => { $("mtxDlg").close(); xfilter = "all"; setQuery(""); selectItem(r.it); };
    t.appendChild(tr);
  });
}
$("xMatrixBtn").addEventListener("click", e => { e.preventDefault(); if (mode === "extract") openMatrix(); });
$("mtxClose").onclick = () => $("mtxDlg").close();
$("mtxAll").onclick = () => { mtxPick = null; renderMatrix(); };
$("mtxDlg").addEventListener("click", e => { if (e.target === $("mtxDlg")) $("mtxDlg").close(); });   // click outside

function toast(text) {
  let t = $("xToast");
  if (!t) { t = el("div", "x-toast"); t.id = "xToast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.textContent = text;
  t.classList.remove("show"); void t.offsetWidth; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 3600);
}
$("dlXls").addEventListener("click", e => {
  if (mode === "extract" && $("dlXls").classList.contains("locked")) {
    e.preventDefault();
    const left = xitems.filter(it => !isDone(it)).length;
    showError(new AppErr("Review every parameter before exporting - " + left + " not reviewed yet", "PR-505",
      "Mark each one Correct, Wrong, Under review or Edit it (\"Accept\" buttons do several at once)."), "Export locked");
  }
});

// "To review" = every undecided value NOT covered by "Accept verified" (>= 90 %): flagged / low-confidence ones
// (state "check") and also 80-90 % ones - so the two bulk buttons together reach every suggestion
const verified = it => stateOf(it) === "open" && bestOf(it) && (bestOf(it).confidence || 0) >= 0.9;
const XFILTERS = [["all", "All"], ["todo", "To review"], ["review", "Under review"], ["missing", "Not found"], ["done", "Reviewed"]];
function inFilter(it, f) {
  const s = stateOf(it);
  return f === "all" || (f === "todo" && (s === "check" || (s === "open" && !verified(it)))) || f === s ||
         (f === "done" && DONE.includes(s));
}

// search box over the parameter list: every word typed must appear in the parameter's name, stage, section,
// reference page, unit, value or state
let xq = "";
const xWords = () => xq.toLowerCase().split(/\s+/).filter(Boolean);
function matchQ(it) {
  const words = xWords();
  if (!words.length) return true;
  const ch = chosenOf(it), r = xreview[it.id] || {};
  const hay = [it.name, it.stage, it.section_ref, it.pages_ref_text, it.unit_ref, ch && ch.text, ch && ch.value,
               r.value, STATE_TEXT[stateOf(it)], it.critical && "critical"].filter(Boolean).join(" ").toLowerCase();
  return words.every(w => hay.includes(w));
}
const shownX = it => inFilter(it, xfilter) && matchQ(it);  // what the list shows: filter chip + search
function markQ(text) {                                     // the parameter name with the searched words highlighted
  const words = xWords().map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const box = document.createDocumentFragment();
  if (!words.length) { box.appendChild(document.createTextNode(text)); return box; }
  String(text).split(new RegExp("(" + words.join("|") + ")", "gi")).forEach((part, i) => {
    box.appendChild(i % 2 ? el("mark", "xq", part) : document.createTextNode(part));
  });
  return box;
}
function setQuery(q) {
  xq = q;
  if ($("xSearch").value !== q) $("xSearch").value = q;
  buildXChips();
  renderFields();
}
$("xSearch").addEventListener("input", e => setQuery(e.target.value));
$("xSearch").addEventListener("keydown", e => {
  if (e.key === "Escape") { e.preventDefault(); setQuery(""); $("xSearch").blur(); }
  if (e.key === "Enter") {                                 // Enter: open the first match
    e.preventDefault();
    const first = xitems.find(shownX);
    if (first) { selectItem(first); $("xSearch").blur(); }
  }
});
function buildXChips() {
  const box = $("chips");
  box.textContent = "";
  XFILTERS.forEach(([key, label]) => {
    const count = xitems.filter(it => inFilter(it, key) && matchQ(it)).length;
    if (key !== "all" && key !== "todo" && !count) return;
    const b = el("button", "chip" + (xfilter === key ? " on" : "") + (key === "todo" ? " chk-chip" : "") + (key === "review" ? " rev-chip" : ""), label);
    b.appendChild(el("span", "", String(count)));
    b.onclick = () => { xfilter = key; setQuery(xq); };
    box.appendChild(b);
  });
}

function renderFields() {
  const list = $("fList");
  const top = list.parentElement.scrollTop;
  list.textContent = "";
  // progress + quick accept
  const done = xitems.filter(isDone).length;
  const prog = el("div", "x-prog");
  const bar = el("div", "pbar"), fillEl = document.createElement("i");
  fillEl.style.width = (xitems.length ? 100 * done / xitems.length : 0) + "%";
  bar.appendChild(fillEl);
  prog.appendChild(bar);
  const t = el("span", "ptxt");
  t.appendChild(el("b", "", done + " / " + xitems.length));
  t.appendChild(document.createTextNode(" reviewed"));
  prog.appendChild(t);
  const easy = xitems.filter(verified);
  if (easy.length) {
    const b = el("button", "", "✓ Accept " + easy.length + " verified");
    b.title = "Mark as correct every suggestion not reviewed yet that was found in the text with confidence of 90% or more";
    b.onclick = () => acceptVerified(easy);
    prog.appendChild(b);
  }
  // "To review" tab: accept every suggestion in this list at once
  if (xfilter === "todo") {
    // with a search: only the parameters shown; critical fields never in bulk (OC-04)
    const all = xitems.filter(it => shownX(it) && bestOf(it) && !it.critical);
    const crit = xitems.filter(it => shownX(it) && bestOf(it) && it.critical).length;
    if (all.length) {
      const b = el("button", "", "✓ Accept all " + all.length);
      b.title = "Mark as correct the suggested value of every parameter in this list" +
                (crit ? " - except " + crit + " critical field" + (crit > 1 ? "s" : "") + " (check those one by one)" : "");
      b.onclick = () => acceptVerified(all, "Mark all " + all.length + " suggestions in this list as correct?\n" +
        "Includes values with low confidence - check them on the PDF if unsure.");
      prog.appendChild(b);
    }
  }
  list.appendChild(prog);

  const rows = xitems.filter(shownX);
  $("xSearchN").textContent = xWords().length ? rows.length + " / " + xitems.filter(it => inFilter(it, xfilter)).length : "";
  if (!rows.length) {
    list.appendChild(el("div", "f-empty", xWords().length ? "No parameter matches \"" + xq.trim() + "\"." : "No parameters in this filter."));
    return;
  }
  let stage = null;
  rows.forEach(it => {
    if ((it.stage || "") !== stage) {                // stage titles of the Excel (Dispensing, Co-sift I, ...) + their progress
      stage = it.stage || "";
      if (stage) {
        const inStage = xitems.filter(x => (x.stage || "") === stage), sd = inStage.filter(isDone).length;
        const h = el("div", "x-stage" + (sd === inStage.length ? " full" : ""));
        h.appendChild(el("span", "st-name", stage));
        const sb = el("span", "st-bar"), si = document.createElement("i");
        si.style.width = (100 * sd / inStage.length) + "%";
        sb.appendChild(si);
        h.appendChild(sb);
        h.appendChild(el("span", "st-n", sd === inStage.length ? "✓ " + sd + "/" + inStage.length : sd + "/" + inStage.length));
        list.appendChild(h);
      }
    }
    list.appendChild(itemCard(it));
  });
  list.parentElement.scrollTop = top;
}

function itemCard(it) {
  const st = stateOf(it), ch = chosenOf(it), rev = xreview[it.id] || {};
  const card = el("div", "xi s-" + st + (it.id === xItem ? " cur" : ""));
  card.dataset.item = it.id;
  const head = el("div", "xi-head");
  const nm = el("div", "xi-name");
  nm.appendChild(markQ(it.name));
  if (it.critical) {
    const cb = el("span", "crit-tag", "Critical");
    cb.title = "Critical field: checked one by one - never accepted in bulk";
    nm.appendChild(cb);
  }
  const ref = [it.pages_ref_text ? "ref p." + it.pages_ref_text : (it.custom ? "whole PDF" : ""),
               it.section_ref, it.unit_ref ? "unit " + it.unit_ref : ""].filter(Boolean).join(" · ");
  if (ref) nm.appendChild(el("span", "xi-ref", ref));
  head.appendChild(nm);
  if (STATE_TEXT[st]) {                              // high confidence: no tag
    const tag = el("span", "xi-state s-" + st, STATE_TEXT[st]);
    const r = xreview[it.id];
    if (r && r.by) tag.title = "By " + r.by + (r.at ? " · " + r.at.replace("T", " ") : "") + (r.bulk ? " · bulk accept" : "");
    head.appendChild(tag);
  }
  head.onclick = () => selectItem(it);
  card.appendChild(head);

  if (st === "edited") {
    const e = el("div", "xi-edited");
    e.appendChild(document.createTextNode("Reviewer value: "));
    e.appendChild(el("b", "", rev.value));
    if (rev.page) e.appendChild(document.createTextNode(" · p." + rev.page));
    if (ch) e.appendChild(el("small", "", "  (suggestion was " + ch.text + ")"));
    card.appendChild(e);
  }
  if (ch && st !== "edited") card.appendChild(valueRow(it, ch, false));
  if (!it.values.length && !(rev.vid && xById[rev.vid])) {
    card.appendChild(el("div", "xi-none", it.note || ("Not found on page " + (it.pages_ref_text || "?"))));
  }

  // actions
  if (st === "review") {
    const n = el("div", "xi-rev");
    n.appendChild(el("b", "", "⚑ Under review"));
    n.appendChild(document.createTextNode(" · the suggested value is exported with a highlighted Review cell"));
    card.appendChild(n);
  }

  // actions: C / W / U / E on the keyboard do the same for the current parameter
  if (xEdit === it.id) card.appendChild(editForm(it, ch, rev));
  else {
    const act = el("div", "xi-act");
    if (st === "correct" || st === "edited" || st === "wrong") {
      act.appendChild(btnX("undo", "↺ Undo", () => xDecide(it, { decision: null })));
      act.appendChild(btnX("ed", "✎ Edit", () => { xEdit = it.id; renderFields(); }));
    } else {
      if (ch) act.appendChild(btnX("ok", "✓ Correct", () => xDecide(it, { decision: "correct", vid: ch.id }, true), "C"));
      act.appendChild(btnX("bad", "✗ Wrong", () => xDecide(it, { decision: "wrong" }, true), "W"));
      if (ch && st !== "review")
        act.appendChild(btnX("rev", "⚑ Under review", () => xDecide(it, { decision: "review", vid: ch.id }, true), "U"));
      act.appendChild(btnX("ed", ch ? "✎ Edit" : "✎ Enter value", () => { xEdit = it.id; renderFields(); }, "E"));
      if (st === "review") act.appendChild(btnX("undo", "↺ Undo", () => xDecide(it, { decision: null })));
    }
    card.appendChild(act);
  }

  // other suggestions: more places on the reference page(s), and the whole PDF
  const others = it.values.filter(v => v !== ch);
  const away = elsewhere(it);
  const more = el("div", "xi-more");
  const o = xOpen[it.id] || {};
  if (others.length) more.appendChild(toggle(it, "more", (o.more ? "▾ " : "▸ ") + others.length + " more on the reference page" + (others.length > 1 ? "s" : "")));
  if (away && away.length) more.appendChild(toggle(it, "away", (o.away ? "▾ " : "▸ ") + away.length + " elsewhere in the PDF"));
  else if (xmeta.whole && !Object.keys(xwhole).length && xmeta.whole_state === "running") more.appendChild(el("span", "xi-ref", "whole-PDF search running ..."));
  if (more.childNodes.length) card.appendChild(more);
  if (o.more && others.length) card.appendChild(valueList(it, others));
  if (o.away && away && away.length) card.appendChild(valueList(it, away));
  return card;
}
function btnX(cls, text, fn, key) {
  const b = el("button", cls, text);
  b.type = "button";
  b.onclick = e => { e.stopPropagation(); fn(); };
  if (key) { b.appendChild(el("kbd", "", key)); b.title = "Shortcut: " + key; }
  return b;
}
function toggle(it, key, text) {
  const b = btnX((xOpen[it.id] || {})[key] ? "on" : "", text, () => {
    xOpen[it.id] = { ...(xOpen[it.id] || {}), [key]: !(xOpen[it.id] || {})[key] };
    renderFields();
  });
  return b;
}
function valueList(it, vals) {
  const box = el("div", "xi-list");
  vals.slice(0, 60).forEach(v => box.appendChild(valueRow(it, v, true)));
  if (vals.length > 60) box.appendChild(el("div", "lim", "+ " + (vals.length - 60) + " more"));
  return box;
}

// one value: page, value, OCR confidence, flags, evidence; click = show it on the PDF
function valueRow(it, v, alt) {
  const r = el("div", "xi-sug" + (alt ? " alt" : "") + (v.id === xSel ? " sel" : ""));
  r.tabIndex = 0;
  r.setAttribute("role", "button");
  r.dataset.id = v.id;
  r.appendChild(el("div", "f-page", "p." + (v.page || "?")));
  const tx = el("div");
  const line = el("div", "xi-val");
  line.appendChild(el("span", "", v.text || v.value));
  line.appendChild(confChip(v));
  if (alt) {
    const use = el("button", "use", "Use this");
    use.type = "button";
    use.title = "This is the correct value for " + it.name;
    use.onclick = e => { e.stopPropagation(); xDecide(it, { decision: "correct", vid: v.id }, true); };
    line.appendChild(use);
  }
  tx.appendChild(line);
  // short: page (left), value + OCR confidence (above), section; no evidence text
  const section = v.section || it.section_ref || "";
  if (section) tx.appendChild(el("div", "x-where", "Section: " + section));
  if (v.calc) {                                      // calculated: the formula + the written values it used (boxed)
    const fl = el("div", "x-flags");
    fl.appendChild(el("span", "x-flag calc", "calculated: " + v.calc));
    tx.appendChild(fl);
  }
  // why this value needs a check: the agent's reasons (confidence, other values, critical, overwriting ...)
  const why = String(v.note || "").split("; ").filter(n => n && !n.startsWith("calculated:"));
  if (v.integrity || (v.status === "needs_review" && why.length)) {
    const fl = el("div", "x-flags");
    if (v.integrity) {                               // OC-05: the scan shows the value was changed
      const g = el("span", "x-flag gdp", { overwritten: "⚠ Overwritten?", single_line_strike: "⚠ Corrected (struck)",
                                            scribbled: "⚠ Scribbled out" }[v.integrity.method] || "⚠ Changed");
      g.title = "Seen on the scan: " + (v.integrity.old_value || "?") + " → " + (v.integrity.new_value || "?") +
                (v.integrity.evidence ? " - " + v.integrity.evidence : "");
      fl.appendChild(g);
    }
    if (v.status === "needs_review") why.forEach(n => fl.appendChild(el("span", "x-flag why", n)));
    tx.appendChild(fl);
  }
  r.appendChild(tx);
  r.onclick = () => selectValue(v, false, it);
  r.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectValue(v, false, it); } };
  return r;
}

function editForm(it, ch, rev) {
  const f = el("div", "xi-edit");
  const v = document.createElement("input");
  v.className = "v"; v.placeholder = "Correct value"; v.maxLength = 200;
  v.value = rev.value || (ch ? ch.value : "");
  const p = document.createElement("input");
  p.className = "p"; p.type = "number"; p.min = 1; p.placeholder = "Page";
  p.value = rev.page || (ch ? ch.page : (it.pages_ref || [])[0] || "");
  const save = async () => {
    if (!v.value.trim()) { v.focus(); return; }
    xEdit = null;
    await xDecide(it, { decision: "edited", value: v.value.trim(), page: p.value || null, vid: ch ? ch.id : null }, true);
  };
  const cancel = () => { xEdit = null; renderFields(); };
  [v, p].forEach(i => { i.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); save(); } if (e.key === "Escape") cancel(); }; });
  f.appendChild(v); f.appendChild(p);
  f.appendChild(btnX("save", "Save", save));
  f.appendChild(btnX("", "Cancel", cancel));
  setTimeout(() => { v.focus(); v.select(); }, 0);
  return f;
}

// ---- OC-07 audit trail: the reviewer's name goes with every decision (kept in this browser)
const WHO_KEY = "bmr.reviewer";
try { $("xWho").value = localStorage.getItem(WHO_KEY) || ""; } catch (e) { /* storage blocked: typed each time */ }
$("xWho").oninput = () => {
  $("xWho").classList.remove("bad");
  try { localStorage.setItem(WHO_KEY, $("xWho").value.trim()); } catch (e) { /* not kept */ }
};
function reviewer() {                                // the name, or null after asking for it
  const who = $("xWho").value.replace(/\s+/g, " ").trim();
  if (who) return who;
  $("xWho").classList.add("bad");
  $("xWho").focus();
  showError(new AppErr("Enter your name before reviewing", "PR-507",
    "Every decision is recorded with the reviewer's name (audit trail). Type it in the Reviewer box."), "Who is reviewing?");
  return null;
}

async function xDecide(it, body, next) {
  const by = reviewer();
  if (!by) return;
  try {
    const d = await api("/extract/review/" + xid, { method: "POST", headers: { "Content-Type": "application/json" },
                                                  body: JSON.stringify({ by, item: it.id, ...body }) }, "Not saved");
    xreview = d.review || {};
  } catch (e) { showError(e, "Could not save the decision"); return; }
  if (body.vid && xById[body.vid]) xSel = body.vid;
  xRefresh();
  if (next && body.decision) {                       // go on with the next parameter still to review
    const i = xitems.indexOf(it);
    const nxt = xitems.slice(i + 1).concat(xitems.slice(0, i)).find(x => ["open", "check", "missing"].includes(stateOf(x)) && shownX(x));
    if (nxt) selectItem(nxt);
  }
  drawAllBoxes();
}
// keyboard review of the current parameter: C correct · W wrong · U under review · E edit · J / K (or arrows) move
document.addEventListener("keydown", e => {
  if (mode !== "extract" || $("resultView").hidden || e.ctrlKey || e.metaKey || e.altKey || $("mtxDlg").open) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable) return;
  if (e.key === "/") { e.preventDefault(); $("xSearch").focus(); $("xSearch").select(); return; }
  const rows = xitems.filter(shownX);
  const it = xitems.find(x => x.id === xItem);
  const k = e.key.toLowerCase();
  if (k === "j" || k === "k" || e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (!rows.length) return;
    e.preventDefault();
    const i = rows.indexOf(it), d = (k === "k" || e.key === "ArrowUp") ? -1 : 1;
    selectItem(rows[i < 0 ? 0 : (i + d + rows.length) % rows.length]);
    return;
  }
  if (!it) return;
  const st = stateOf(it), ch = chosenOf(it), open = !["correct", "edited", "wrong"].includes(st);
  if (k === "c" && open && ch) xDecide(it, { decision: "correct", vid: ch.id }, true);
  else if (k === "w" && open) xDecide(it, { decision: "wrong" }, true);
  else if (k === "u" && open && ch && st !== "review") xDecide(it, { decision: "review", vid: ch.id }, true);
  else if (k === "e") { xEdit = it.id; renderFields(); }
  else return;
  e.preventDefault();
});

async function acceptVerified(list, question) {
  const by = reviewer();
  if (!by) return;
  if (!confirm(question || ("Mark " + list.length + " suggestions as correct?\nOnly values found in the text with confidence of 90% or more, not reviewed yet."))) return;
  try {
    const d = await api("/extract/review/" + xid, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ by, bulk: list.map(it => ({ item: it.id, decision: "correct", vid: bestOf(it).id })) }) }, "Not saved");
    xreview = d.review || {};
  } catch (e) { showError(e, "Could not save the decisions"); return; }
  xRefresh();
}

function selectItem(it, quiet) {
  xItem = it.id;
  const v = chosenOf(it);
  xSel = v ? v.id : null;
  const rev = xreview[it.id];
  const page = (rev && rev.decision === "edited" && rev.page) || (v && boxAt(v)[0]) || (it.pages_ref || [])[0] || 1;
  document.querySelectorAll("#fList .xi").forEach(c => c.classList.toggle("cur", c.dataset.item === it.id));
  document.querySelectorAll("#fList .xi-sug").forEach(c => c.classList.toggle("sel", c.dataset.id === xSel));
  openPage(page);
  drawAllBoxes();
  const card = $("fList").querySelector(`.xi[data-item="${it.id}"]`);
  if (card && !quiet) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  if (v && boxAt(v)[1]) scrollToBox(boxAt(v)[1]);
}
// where a value is shown: its own box, else (a calculated result that is not written) the first value it used
function boxAt(v) {
  if (v.bbox) return [v.page, v.id];
  const i = (v.inputs || [])[0];
  return i ? [i.page, v.id + "#0"] : [v.page, null];
}
function selectValue(v, fromBox, it) {
  it = it || v.item || xitems.find(x => x.id === xItem);
  if (it && xItem !== it.id) xItem = it.id;
  xSel = v.id;
  document.querySelectorAll("#fList .xi").forEach(c => c.classList.toggle("cur", c.dataset.item === xItem));
  document.querySelectorAll("#fList .xi-sug").forEach(c => c.classList.toggle("sel", c.dataset.id === v.id));
  if (!fromBox) openPage(boxAt(v)[0] || 1);         // a click on a box: the page is already on screen
  drawAllBoxes();
  if (boxAt(v)[1] && !fromBox) scrollToBox(boxAt(v)[1]);
}
function scrollToBox(id) {
  setTimeout(() => {                                 // bring the box into view once the page is there
    const bx = document.querySelector(`.val-box[data-id="${CSS.escape(id)}"]`);
    if (bx) bx.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
  }, 350);
}
// boxes on the PDF, all in ONE colour: every place of the selected parameter's value on the page (the selected
// one has a thicker border); a calculated value also boxes each written value it was worked out from
function drawValueBoxes(n, layer) {
  const pct = b => ({ left: b[0] / 10 + "%", top: b[1] / 10 + "%", width: (b[2] - b[0]) / 10 + "%", height: (b[3] - b[1]) / 10 + "%" });
  const it = xitems.find(x => x.id === xItem);
  const show = new Map();                            // value id -> [value, item]
  if (it) {
    it.values.forEach(v => show.set(v.id, [v, it]));
    const ch = chosenOf(it);
    if (ch && !show.has(ch.id)) show.set(ch.id, [ch, it]);
  }
  const sel = xById[xSel];
  if (sel && !show.has(sel.id)) show.set(sel.id, [sel, it]);
  const tipOf = (owner, label, conf, where) => (owner ? owner.name + (owner.stage ? " (" + owner.stage + ")" : "") : "") +
    " = " + label + (conf != null ? "  ·  confidence " + Math.round(conf * 100) + "%" : "") + (where ? "\n" + where : "");
  const add = (box, id, v, owner, tip) => {
    const b = el("div", "val-box" + (v.id === xSel ? " sel" : ""));
    b.dataset.id = id;
    b.dataset.tip = tip;
    Object.assign(b.style, pct(box));
    b.onclick = () => {                              // click a box: its parameter + value are selected in the list
      if (owner && !shownX(owner)) { xfilter = "all"; if (!matchQ(owner)) xq = $("xSearch").value = ""; buildXChips(); renderFields(); }
      if (owner && owner.id !== xItem) { xItem = owner.id; renderFields(); }
      selectValue(v, true, owner);
      const card = $("fList").querySelector(`.xi[data-item="${xItem}"]`);
      if (card) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    layer.appendChild(b);
  };
  show.forEach(([v, owner]) => {
    if (v.bbox && Number(v.page) === n) add(v.bbox, v.id, v, owner, tipOf(owner, v.text || v.value, v.confidence, v.where));
    (v.inputs || []).forEach((x, k) => {             // calculated: the values used, boxed the same way
      if (x.bbox && Number(x.page) === n)
        add(x.bbox, v.id + "#" + k, v, owner, tipOf(owner, (v.text || v.value) + "  ·  uses " + x.value, x.confidence, v.calc));
    });
  });
}

// export: ONE "Export Excel" - unlocked once every parameter is reviewed (correct, edited or wrong); downloads at once.

// ---------- result: findings list + PDF viewer ----------
async function showResult(id, s) {
  setMode("review");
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
    tag.dataset.tip = ruleTip(f.rule);                                       // hover: what the rule checks
    rl.appendChild(tag);
    if (sevKey(f.severity)) {                                   // quiet line like the rule cards: dot + severity
      const sv = el("div", "f-sev");
      sv.appendChild(el("span", "dot " + sevKey(f.severity)));
      sv.appendChild(document.createTextNode(f.severity));
      rl.appendChild(sv);
    }
    b.appendChild(rl);
    const tx = el("div");
    tx.appendChild(el("div", "f-err", f.error));
    tx.appendChild(el("div", "f-why", f.reason));
    if (f.finding) {
      const fd = el("div", "f-found");
      fd.appendChild(el("b", "", "Read on page: "));
      fd.appendChild(document.createTextNode(f.finding));
      tx.appendChild(fd);
    }
    if (f.rule_text || f.source) {                            // what the finding was checked against
      tx.appendChild(el("div", "f-sop", "Checked against: " + [f.rule + " " + (f.rule_text || ""), f.source]
        .filter(x => x && x.trim()).join(" · ")));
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

function selectFinding(f) {
  selId = f.id;
  renderList();
  openPage(f.first_page || 1);
  drawAllBoxes();
  if (f.bbox) setTimeout(() => {                    // bring the box into view once the page is there
    const bx = document.querySelector(`.err-box[data-id="${f.id}"]`);
    if (bx) bx.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
  }, 350);
}

// ---------- clear / confirm / undo (saved on the server: decisions.json) ----------
async function decide(f, body) {
  try {
    const d = await api("/decision/" + jobId + "/" + f.id, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, "Not saved");
    decisions = d.decisions || {};
    if (body.status === "cleared" && selId === f.id) selId = null;
    updateCount(); buildChips(); renderList(); drawAllBoxes();
    return true;
  } catch (e) { showError(e, "Could not save the decision"); return false; }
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
  if (mode === "extract") { drawValueBoxes(n, layer); return; }   // field search: the values found
  if (!editable) return;                            // older review: its PDF already has the marks burned in
  live().filter(f => f.bbox && Number(f.first_page) === n).forEach(f => {
    const [x0, y0, x1, y1] = f.bbox;
    const b = el("div", "err-box" + (status(f) === "confirmed" ? " conf" : "") + (f.id === selId ? " sel" : "")
                       + (sevKey(f.severity) ? " sev-" + sevKey(f.severity) : ""));
    b.dataset.id = f.id;
    b.dataset.tip = f.rule + " · " + f.error + "\n" + f.reason;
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
    if (e.pageNumber === wantPage && !e.error) prepareAfter(Math.max(selected, 0));  // engine free now: next page
    if (e.error && e.pageNumber === wantPage) useNative(pdfJob, wantPage, "draw error: " + e.error);
  });
  return pdfView;
}

// review: the clean scan of the review job; field search: the PDF the search ran on
function pdfUrl(id) { return mode === "extract" ? "/extract/pdf/" + id : "/view/" + id + "/pdf"; }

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
    const doc = await pdfjsLib.getDocument({ url: pdfUrl(id) + "?t=" + Date.now(), disableAutoFetch: true,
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
  if (mode === "extract") {
    const next = xvals[xvals.findIndex(v => v.id === xSel) + 1];
    prepare(next ? [Number(next.page) || 0] : []);
    return;
  }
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
    $("vTitle").textContent = mode === "extract" ? "PDF" : "Highlighted PDF";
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
  fr.src = mode === "extract" ? pdfUrl(nativeJob) + "#page=" + n             // field search: page only (no boxes)
                              : "/view/" + nativeJob + "/pdf?marked=1#page=" + n;   // no overlay here: marks burned in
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
$("newReview").onclick = () => {
  $("resultView").hidden = true;
  $("newReview").hidden = true;
  $("homeBtn").hidden = true;
  $("topbarIn").classList.remove("full");
  $("startView").hidden = false;
  $("status").hidden = true;
  $("steps").hidden = false;
  closePdf();
  chosen = null; jobId = null; fileTotal = 0; upState = "none";
  prepState = "none"; prepErr = null; clearInterval(prepTimer);
  resetPipe(); setPrep("run", "Processing the PDF ...", "");
  xid = null; xitems = []; xwhole = {}; xreview = {}; xvals = []; xSel = null; xItem = null; xEdit = null;
  clearInterval(timer);
  $("file").value = "";
  $("pages").value = "";
  $("pages").placeholder = "All pages — or e.g. 1-30, or 5,9,20-25";
  $("drop").classList.remove("has-file");
  $("fileInfo").hidden = true;
  setDropText("Click to choose a PDF", "or drag and drop it here");
  setStart("sel");                                     // the only tool in this app
  setFlow(1);                                          // back to ① upload
  renderPick();                                       // no PDF now: page boxes checked again without a page count
  loadRecent();
};
$("homeBtn").onclick = () => $("newReview").onclick();   // same reset: back to the home page

setStart("sel");                                       // opens straight in Selective search (no rules / review tab)
setFlow(1);                                            // ① upload -> ② process -> ③ search
loadRecent();
loadTemplates();
