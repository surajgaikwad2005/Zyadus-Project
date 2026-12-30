"""
core/cost.py - what each run costs: Azure Document Intelligence pages and LLM tokens.

Every billable event is appended to ONE ledger file, cache/costs.jsonl (one JSON object per line,
never rewritten):

    {"at": ..., "kind": "azure_di", "doc": <sha256[:16]>, "file": ..., "chunk": ..., "pages": 5,
     "model": "prebuilt-layout", "features": ["keyValuePairs"], "usd": 0.05}
    {"at": ..., "kind": "llm", "doc": ..., "file": ..., "run": <xid>, "calls": 40,
     "input_tokens": 120000, "output_tokens": 9000, "model": ..., "usd": 0.0}

Prices come from config.ini [costs] - set them to YOUR Azure price sheet (region / agreement).
The Azure portal stays the source of truth: resource -> Monitoring -> Metrics -> "Processed Pages".

Billing rules used (learn.microsoft.com, Document Intelligence service limits / add-on capabilities):
  * a PDF page counts as one page; only the pages sent are billed (we send chunk PDFs)
  * keyValuePairs, barcodes, languages: free;  ocrHighResolution, formulas, styleFont: add-on price;
    queryFields: its own price
"""
import json
import threading
from datetime import datetime
from pathlib import Path

PAID_ADDONS = {"ocrhighresolution", "formulas", "stylefont"}      # billed at the add-on rate, each
QUERY_FIELDS = "queryfields"                                        # billed at its own rate

_lock = threading.Lock()


def ledger_path(cfg):
    return Path(cfg.CACHE_DIR) / "costs.jsonl"


def azure_usd_per_page(cfg, model, features):
    """Estimated price of ONE page analysed with this model + feature list."""
    model = (model or "").lower()
    per_1000 = cfg.COST_AZURE_READ if model == "prebuilt-read" else cfg.COST_AZURE_PREBUILT
    for f in features or []:
        f = f.lower()
        if f in PAID_ADDONS:
            per_1000 += cfg.COST_AZURE_ADDON
        elif f == QUERY_FIELDS:
            per_1000 += cfg.COST_AZURE_QUERY_FIELDS
    return per_1000 / 1000.0


def llm_usd(cfg, input_tokens, output_tokens):
    return (input_tokens * cfg.COST_LLM_INPUT_PER_1M + output_tokens * cfg.COST_LLM_OUTPUT_PER_1M) / 1_000_000


def record(cfg, **event):
    """Append one event to the ledger (thread-safe; a failure never stops the run)."""
    event = {"at": datetime.now().isoformat(timespec="seconds"), **event}
    try:
        path = ledger_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[cost] could not write the ledger: {e}")
    return event


def read_ledger(cfg):
    path = ledger_path(cfg)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                                   # half-written line after a crash
    return out


def summary(cfg, since=None):
    """Totals overall and per document: Azure pages + USD, LLM tokens + USD. since: 'YYYY-MM-DD'."""
    events = [e for e in read_ledger(cfg) if not since or e.get("at", "") >= since]
    total = {"azure_pages": 0, "azure_usd": 0.0, "llm_calls": 0, "llm_input_tokens": 0,
             "llm_output_tokens": 0, "llm_usd": 0.0, "runs": 0}
    docs = {}
    for e in events:
        d = docs.setdefault(e.get("doc") or "?", {"doc": e.get("doc"), "file": e.get("file"), "azure_pages": 0,
                                                  "azure_usd": 0.0, "llm_usd": 0.0, "runs": 0,
                                                  "first": e.get("at"), "last": e.get("at")})
        d["last"] = e.get("at")
        if e.get("kind") == "azure_di":
            for t in (total, d):
                t["azure_pages"] += e.get("pages", 0)
                t["azure_usd"] += e.get("usd", 0.0)
        elif e.get("kind") == "llm":
            total["llm_calls"] += e.get("calls", 0)
            total["llm_input_tokens"] += e.get("input_tokens", 0)
            total["llm_output_tokens"] += e.get("output_tokens", 0)
            for t in (total, d):
                t["llm_usd"] += e.get("usd", 0.0)
                t["runs"] += 1
    for t in [total, *docs.values()]:
        t["azure_usd"] = round(t["azure_usd"], 4)
        t["llm_usd"] = round(t["llm_usd"], 4)
        t["total_usd"] = round(t["azure_usd"] + t["llm_usd"], 4)
    return {"currency": "USD", "since": since, "total": total,
            "documents": sorted(docs.values(), key=lambda d: d["last"] or "", reverse=True),
            "prices": {"azure_read_per_1000": cfg.COST_AZURE_READ,
                       "azure_prebuilt_per_1000": cfg.COST_AZURE_PREBUILT,
                       "azure_addon_per_1000": cfg.COST_AZURE_ADDON,
                       "azure_query_fields_per_1000": cfg.COST_AZURE_QUERY_FIELDS,
                       "llm_input_per_1m": cfg.COST_LLM_INPUT_PER_1M,
                       "llm_output_per_1m": cfg.COST_LLM_OUTPUT_PER_1M}}
