"""Read ONE page of the BMR.

Part A - Python + Tesseract: printed text -> batch no., "Page X of Y", section title.
Part B - Qwen (vision LLM): handwriting + layout -> the page form in prompts/read_page.txt
         (steps, readings, sign boxes, blanks, corrections, calculations, ...). Qwen only READS.
A + B = the page record. Every record is cached, so a page is read only once.
"""
import base64
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import cv2
import numpy as np
import anthropic
import httpcore
import httpx
import openai
import time

import tracing
import pymupdf
import pytesseract
from anthropic import AnthropicFoundry, BetaRefusalFallbackMiddleware
from openai import OpenAI

BLANK_VERSION = 2          # OCR cache format (was set by blank_cells.py, now removed) - kept so cached pages stay valid

BATCH_RE = re.compile(r"[BbPp]?atch\s*No\.?\s*[:;.+|]?\s*([A-Z]{0,3}\s?\d{5,7})", re.I)   # 'patch No.' = OCR slip


def _page_label(text, last=False):
    """'Page 13 of 16' in an OCR text -> [13, 16] (the last one for footers), or None."""
    found = [(int(a), int(b)) for a, b in PAGE_RE.findall(text or "") if 0 < int(a) <= int(b)]
    return list(found[-1] if last else found[0]) if found else None


def clean_batch(value):
    """Batch number as one comparable code: upper case, no spaces / dots / dashes."""
    return re.sub(r"[\s.\-_/:]", "", str(value or "")).upper()


# ---- P1 helpers: the batch number is found anywhere in the top part, with or without a "Batch No." label
CONFUSE = str.maketrans("OQDILSZBG", "001115286")          # OCR / handwriting look-alikes -> one form
BATCH_SHAPE = re.compile(r"\b([A-Z]{1,3}\s?\d{5,7})\b")
SKIP_LINE = re.compile(r"(?i)previous|prev\.|last\s+batch|balance|b\s*[mp]\s*r\s*no|product\s*code|sap|ref")


def _canon(value):
    return clean_batch(value).translate(CONFUSE)


def _sideways(page):
    """Quick text-direction check (about 2 s): np.rot90 turns that make a sideways page upright, or None when the
    text already runs the normal way. Saves the slow turned-page reading (15-50 s) on upright pages."""
    pix = page.get_pixmap(dpi=150, colorspace=pymupdf.csGRAY)
    try:
        osd = pytesseract.image_to_osd(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width))
    except Exception:
        return None                                   # too little text to tell
    m = re.search(r"Rotate:\s*(\d+)", osd)
    return {90: 3, 270: 1}.get(int(m.group(1))) if m else None


def same_batch(value, ref):
    """Same batch number, allowing OCR look-alikes (0/O, 1/I, 5/S, 2/Z, 8/B). A list of batches written in one field
    ('ZE30005, ZE30006' on a page requisition shared by two batches) matches when one of them is this batch."""
    if not (value and ref):
        return False
    parts = [value] + re.split(r"\s*(?:[,;&+]|\band\b)\s*", str(value), flags=re.I)
    return any(p and _canon(p) == _canon(ref) for p in parts)


def find_batch(text, ref):
    """Is ref written anywhere in the text (lines about previous batches / other numbers are skipped)?"""
    want = _canon(ref)
    return any(want in _canon(line) for line in (text or "").splitlines() if not SKIP_LINE.search(line))


def batch_tokens(text, ref):
    """Other batch-like codes of the same shape as ref (same number of letters and digits), not ref itself."""
    m = re.fullmatch(r"([A-Z]*)(\d+)", clean_batch(ref)) if ref else None
    if not m:
        return []
    shape = re.compile(r"\b([A-Z0-9]{%d}\s?\d{%d})\b" % (len(m.group(1)), len(m.group(2))))
    found = []
    for line in (text or "").upper().splitlines():
        if SKIP_LINE.search(line):
            continue
        for t in shape.findall(line):
            t = clean_batch(t)
            if not same_batch(t, ref) and t not in found and re.match(r"[A-Z0-9]*[A-Z]", t[:len(m.group(1))] or "A"):
                found.append(t)
    return found


def pick_batch_ref(pdf_name, records):
    """The batch number of the whole PDF, decided once: from the file name, else the code read on most pages
    (label-based OCR + the page form's batch_no, one vote per page per code)."""
    m = BATCH_SHAPE.search(Path(pdf_name).stem.upper())
    if m and (not records or any(find_batch((r.get("ocr") or {}).get("text"), m.group(1))
                                 or same_batch((r.get("llm") or {}).get("batch_no"), m.group(1)) for r in records)):
        return clean_batch(m.group(1)), "file name"                  # only if the pages also show it
    votes = {}
    for rec in records:
        seen = set()
        bm = BATCH_RE.search((rec.get("ocr") or {}).get("text") or "")
        for v in (bm.group(1) if bm else "", (rec.get("llm") or {}).get("batch_no")):
            v = clean_batch(v)
            if re.fullmatch(r"[A-Z]{0,3}\d{5,7}", v) and _canon(v) not in seen:
                seen.add(_canon(v))
                votes[v] = votes.get(v, 0) + 1
    if not votes:
        return "", "not found"
    best = max(votes, key=votes.get)
    return best, f"most pages ({votes[best]} of {len(records)})"


BMR_NO_RE = re.compile(r"B[MP]R\s*No\.?\s*[:;.]?\s*([A-Z0-9/\-]{6,})", re.I)
PAGE_RE = re.compile(r"Page\s+(\d{1,3})\s*(?:of|0f)\s*(\d{1,3})", re.I)
# machine-printed equipment report (batch report, alarm report, data table with elapsed time / process status)
# machine-printed reports (no handwriting to copy): equipment printouts, SAP / scanning / dispensing reports
MACHINE_PRINTED = re.compile(r"(?i)batch\s*report|alarm\s*report|audit\s*report|material\s*dispensing\s*report|"
                             r"barcode\s*(tie\s*)?scanning\s*report|elapsed\s*time|process\s*status|print\s*interval")
PRINTOUT_RE = re.compile(r"(?i)batch\s*report|alarm\s*report|elapsed\s*time|process\s*status|print\s*interval")


# ---- safe OCR: big pages scaled down, few Tesseract processes at a time, one retry smaller (no crash)
import threading
_OCR_SLOTS = threading.Semaphore(4)
MAX_OCR_SIDE = 3500                                      # pixels; larger pages make Tesseract run out of memory


def _fit(gray):
    h, w = gray.shape[:2]
    k = MAX_OCR_SIDE / max(h, w)
    return cv2.resize(gray, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA) if k < 1 else gray


def ocr(fn, gray, **kw):
    """pytesseract call (image_to_string / image_to_data) that never crashes the run."""
    img = _fit(gray)
    for attempt in range(2):
        try:
            with _OCR_SLOTS:
                return fn(img, **kw)
        except (pytesseract.TesseractError, RuntimeError, MemoryError) as e:
            if attempt:
                print(f"  ! OCR failed on a page ({str(e)[:60]}) - page read without OCR text")
                return {"text": [], "conf": [], "block_num": [], "par_num": [], "line_num": [], "left": [],
                        "top": [], "width": [], "height": []} if fn is pytesseract.image_to_data else ""
            img = cv2.resize(img, (img.shape[1] // 2, img.shape[0] // 2), interpolation=cv2.INTER_AREA)


def handwriting_rows(rec):
    """P13: (y0, y1) of every handwritten item the page form located (values, dates, results, steps, signed boxes,
    hold times, printouts excluded). None = positions not known -> every strip is checked."""
    f = rec.get("llm") or {}
    boxes = []
    for key in ("readings", "calculations", "steps", "hold_times", "sign_boxes", "materials", "balances", "doc_review"):
        for it in f.get(key) or []:
            if not isinstance(it, dict):
                continue
            if key == "sign_boxes" and not (it.get("signed") or str(it.get("date") or "").strip()):
                continue
            b = it.get("bbox")
            if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[3] > b[1]:
                boxes.append((b[1], b[3]))
    kd = f.get("key_dates") or {}
    for k in ("completion_bbox", "mfg_bbox"):
        b = kd.get(k)
        if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[3] > b[1]:
            boxes.append((b[1], b[3]))
    return boxes or None


def _crosses(area, line):
    """Line segment (0-1000 coords) passes through the area for a real length (not just a corner)."""
    x0, y0, x1, y1 = area
    lx1, ly1, lx2, ly2 = line
    pts = [(lx1 + (lx2 - lx1) * t / 40, ly1 + (ly2 - ly1) * t / 40) for t in range(41)]
    return sum(1 for x, y in pts if x0 <= x <= x1 and y0 <= y <= y1) >= 4


def remove_grid(gray):
    """Blank out table lines so Tesseract can read small printed text inside a grid."""
    inv = cv2.adaptiveThreshold(255 - gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -2)
    h, w = gray.shape
    lines = (cv2.morphologyEx(inv, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (w // 30, 1)))
             | cv2.morphologyEx(inv, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, h // 40))))
    out = gray.copy()
    out[cv2.dilate(lines, np.ones((3, 3), np.uint8)) > 0] = 255
    return out


def parse_json(text):
    """First JSON object in an LLM answer (tolerates ```json fences, trailing commas)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    for candidate in (m.group(), re.sub(r",\s*([}\]])", r"\1", m.group())):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


class PageReader:
    def __init__(self, cfg, base_dir, pdf_path, use_llm=True):
        self.cfg = cfg
        self.pdf_path = str(pdf_path)
        self.ocr_dpi = cfg.getint("ocr", "dpi")
        self.image_dpi = cfg.getint("llm", "image_dpi")
        self.model = cfg.get("llm", "model")
        self.prompt_dir = base_dir / cfg.get("paths", "prompts")
        self.prompt = (self.prompt_dir / "read_page.txt").read_text(encoding="utf-8")
        self.cache_dir = base_dir / cfg.get("paths", "output") / "cache" / Path(pdf_path).stem.replace(" ", "_")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.as_is = (self.prompt_dir / "read_as_is.txt").read_text(encoding="utf-8")
        self.two_step = cfg.getboolean("llm", "read_as_is", fallback=True)
        self.key = hashlib.sha1(f"{cfg.get('run', 'prompt_version')}|{self.model}|{self.prompt}|"
                                f"{self.as_is if self.two_step else ''}".encode()).hexdigest()[:12]
        pytesseract.pytesseract.tesseract_cmd = (cfg.get("ocr", "tesseract_cmd").strip() or shutil.which("tesseract")
                                                 or str(Path.home() / "AppData/Local/Tesseract-OCR/tesseract.exe"))
        self.client, self.llm_error = None, None
        if use_llm:
            self.connect()
        else:
            self.llm_error = "LLM switched off (--no-llm)"

    # ------------------------------------------------------------ LLM connection
    def connect(self):
        """[llm] provider = azure_claude (Claude on Microsoft Foundry) or qwen (OpenAI-compatible vLLM server)."""
        self.provider = self.cfg.get("llm", "provider", fallback="qwen").strip().lower()
        if self.provider == "azure_claude":
            env = Path(__file__).resolve().parent / ".env"          # KEY=VALUE lines, kept out of config.ini
            for line in (env.read_text(encoding="utf-8").splitlines() if env.exists() else []):
                k, sep, v = line.partition("=")
                if sep and k.strip() and not k.strip().startswith("#"):
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            key =self.cfg.get("llm", "foundry_api_key", fallback="").strip() or os.environ.get("ANTHROPIC_FOUNDRY_API_KEY")
            resource = self.cfg.get("llm", "foundry_resource", fallback="").strip() or os.environ.get("ANTHROPIC_FOUNDRY_RESOURCE")
            m = re.search(r"(?:https?://)?([A-Za-z0-9\-]+)\.services\.ai\.azure\.com", resource or "")
            resource = m.group(1) if m else resource      # a full endpoint URL pasted -> just the resource name
            if not key or not resource:
                self.llm_error = "Azure Claude: set foundry_resource and foundry_api_key in config.ini (or env vars)"
                return
            fallback = self.cfg.get("llm", "fallback_model", fallback="").strip()
            middleware = [BetaRefusalFallbackMiddleware([{"model": fallback}])] if fallback else None
            # open_telemetry=False: the SDK's own tracing would send every call as a separate Langfuse trace
            # ('anthropic.messages.create'); tracing.py already records each call under the one review trace
            self.client = AnthropicFoundry(api_key=key, resource=resource, middleware=middleware,
                                           timeout=self.cfg.getfloat("llm", "timeout_seconds"), max_retries=3,
                                           open_telemetry=False)
            return
        # ---- Qwen on vLLM (OpenAI-compatible): first server in base_urls that answers with the model
        urls = [u.strip() for u in self.cfg.get("llm", "base_urls", fallback="").split(",") if u.strip()]
        for url in urls:
            client = OpenAI(base_url=url, api_key=self.cfg.get("llm", "api_key", fallback="EMPTY"),
                            timeout=self.cfg.getfloat("llm", "timeout_seconds"), max_retries=2)
            try:
                ids = [m.id for m in client.with_options(timeout=8, max_retries=0).models.list().data]
            except openai.OpenAIError:
                continue
            if self.model in ids:
                self.client = client
                return
        self.llm_error = f"no LLM server reachable with {self.model} ({', '.join(urls)})"

    def ask(self, image_b64, text, max_tokens, effort=None):
        """One request to the LLM with one image (or a list of images). Returns the answer text or None."""
        if not self.client:
            return None
        images = image_b64 if isinstance(image_b64, list) else [image_b64]
        if self.provider == "azure_claude":
            content = [{"type": "text", "text": img[1]} if isinstance(img, tuple) else
                       {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}}
                       for img in images]
            resp = None
            n_img = sum(1 for img in images if not isinstance(img, tuple))
            with tracing.Call(self.model, text, n_img, max_tokens) as call:   # Langfuse ([run] langfuse), else no-op
                for attempt in range(3):
                    try:
                        # streamed: allows a very high max_tokens (long page copies) without HTTP timeouts; you pay
                        # only for the tokens actually written
                        with self.client.beta.messages.stream(
                                model=self.model,
                                max_tokens=max(max_tokens, self.cfg.getint("llm", "min_output_tokens", fallback=4000)),
                                output_config={"effort": effort or self.cfg.get("llm", "effort", fallback="low")},
                                messages=[{"role": "user", "content": content + [{"type": "text", "text": text}]}]) as stream:
                            resp = stream.get_final_message()
                        break
                    except anthropic.RateLimitError as e:
                        print(f"  ! Claude rate limit: {e.message}")
                        call.done(error=f"rate limit: {e.message}")
                        return None
                    except anthropic.APIStatusError as e:
                        print(f"  ! Claude request failed ({e.status_code}): {e.message}")
                        call.done(error=f"{e.status_code}: {e.message}")
                        return None
                    except (anthropic.APIConnectionError, httpx.TransportError, httpcore.NetworkError,
                            httpcore.TimeoutException, httpcore.RemoteProtocolError, TimeoutError, ConnectionError) as e:
                        # Azure sometimes drops or stalls a long stream mid-answer (ReadError / ReadTimeout): wait, try
                        # again; after 3 tries the page part is skipped (not cached -> read again next run), never a crash
                        print(f"  ! Claude connection dropped (try {attempt + 1}/3): {type(e).__name__}: {e}")
                        call.retry(f"{type(e).__name__} (try {attempt + 1}/3)")
                        time.sleep(5 * (attempt + 1))
                if resp is None:
                    call.done(error="connection dropped 3 times")
                    return None
                answer = "".join(b.text for b in resp.content if b.type == "text") or None
                call.done(answer, resp.usage, resp.stop_reason)
            if resp.stop_reason == "refusal":
                print(f"  ! Claude declined the request ({getattr(resp.stop_details, 'category', None)})")
                return None
            if resp.stop_reason == "max_tokens":
                print("  ! Claude answer cut off (max_tokens) - raise max_tokens / min_output_tokens")
            return answer
        # ---- Qwen (OpenAI-compatible)
        content = [{"type": "text", "text": img[1]} if isinstance(img, tuple) else
                   {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}} for img in images]
        try:
            resp = self.client.chat.completions.create(
                model=self.model, max_tokens=max_tokens, temperature=0,
                messages=[{"role": "user", "content": content + [{"type": "text", "text": text}]}],
                extra_body={"chat_template_kwargs": {"enable_thinking": self.cfg.getboolean("llm", "thinking", fallback=False)}})
        except openai.OpenAIError as e:
            print(f"  ! LLM request failed: {e}")
            return None
        return resp.choices[0].message.content

    def image(self, page_no, dpi, clip=None):
        page = pymupdf.open(self.pdf_path)[page_no - 1]
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        return base64.b64encode(pix.tobytes("jpeg", jpg_quality=85)).decode()

    # ------------------------------------------------------------ Part A: printed text
    def part_a(self, page_no):
        pix = pymupdf.open(self.pdf_path)[page_no - 1].get_pixmap(dpi=self.ocr_dpi)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        data = ocr(pytesseract.image_to_data, gray, config="--psm 6", output_type=pytesseract.Output.DICT)
        lines, words = {}, []
        for i, t in enumerate(data["text"]):
            t = t.strip()
            if not t:
                continue
            lines.setdefault((data["block_num"][i], data["par_num"][i], data["line_num"][i]), []).append(t)
            if float(data["conf"][i]) >= 60:                    # confident printed words (for P8 blank cells)
                words.append({"text": t, "bbox": [data["left"][i], data["top"][i],
                                                  data["left"][i] + data["width"][i], data["top"][i] + data["height"][i]]})
        text = "\n".join(" ".join(v) for v in lines.values())
        header = {"batch_no": None, "bmr_no": None, "page_x": None, "page_y": None}
        for rx, keys in ((BATCH_RE, ["batch_no"]), (BMR_NO_RE, ["bmr_no"]), (PAGE_RE, ["page_x", "page_y"])):
            m = rx.search(text)
            if m:
                for k, v in zip(keys, m.groups()):
                    header[k] = int(v) if k.startswith("page_") else v.strip()
        return {"text": text, "header": header, "blank_cells": [],          # OpenCV blanks removed: P8 uses Claude
               
                "blank_version": BLANK_VERSION}

    def printout_text(self, page_no):
        """Equipment printout page: OCR again at 300 dpi with the table grid removed (P11)."""
        pix = pymupdf.open(self.pdf_path)[page_no - 1].get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
        return ocr(pytesseract.image_to_string, remove_grid(gray), config="--psm 6")

    # ------------------------------------------------------------ Part B: handwriting form
    def part_b(self, page_no, header, printed=False):
        """The page form the rules use (same JSON as always), read in two steps:
        1. COPY the page as it is (top + bottom half at high dpi): every table / row / cell, with marks such as
           [SIGNED: Roh 20/06/24], [EMPTY], [STRUCK: ...], [OVERWRITTEN: ...]  -> form['page_text']
        2. FILL the form from the full page image + the two halves + its own copy (nothing is skipped).
        read_as_is = false in config.ini: one call, form straight from the page image (old way)."""
        hint = ", ".join(f"{k}={v}" for k, v in header.items() if v) or "not readable"
        prompt = self.prompt.replace("{header}", hint)
        full = self.image(page_no, self.image_dpi)
        copy = None
        if self.two_step and self.client and not printed:     # machine-printed page: nothing handwritten to copy
            dpi = self.cfg.getint("llm", "half_dpi", fallback=200)
            halves = [("text", "TOP HALF of the page:"), self.crop(page_no, [0, 0, 1000, 540], pad=0, dpi=dpi),
                      ("text", "BOTTOM HALF of the page:"), self.crop(page_no, [0, 460, 1000, 1000], pad=0, dpi=dpi)]
            copy = self.ask(halves, self.as_is.replace("{header}", hint),
                            self.cfg.getint("llm", "as_is_max_tokens", fallback=12000))
            if not copy:
                return None                                      # not cached: retried next run
            images = [("text", "IMAGE 1 - the FULL page (all bbox values are 0-1000 over THIS image):"), full,
                      ("text", "IMAGE 2 - top half, more detail:"), halves[1],
                      ("text", "IMAGE 3 - bottom half, more detail:"), halves[3]]
            prompt += ("\n\nPAGE COPY - you already copied this page exactly as it is (marks: [SIGNED], [EMPTY], "
                       "[STRUCK], [ONE SIGN FOR ROWS], [OVERWRITTEN], [*]). Fill the form from it so that NOTHING is "
                       "missed: every value, every sign box with its date, every strike-off. A row marked [ONE SIGN FOR "
                       "ROWS ...] is signed (signed = true, that date); a row marked 'covered by strike' or under a "
                       "[STRUCK ...] is struck_off and never a blank; [EMPTY - PAIR FILLED] and [EMPTY - TABLE STRUCK] are "
                       "never blanks - only a plain [EMPTY] in a table with no strike line can be a blank. The copy ends with "
                       "a STRIKE MAP and REAL BLANKS: copy the strike map into tables / page_struck EXACTLY, and take "
                       "blanks ONLY from REAL BLANKS (add their bbox) - never add other blanks; a sign box inside a "
                       "STRUCK table or a STRUCK column is struck_off = true.Use the images for bbox "
                       "positions and if the copy and the image differ.\n-----\n" + copy + "\n-----")
        else:
            images = full
        answer = None
        for _ in range(2):                                       # one retry if the JSON is broken
            answer = self.ask(images, prompt, self.cfg.getint("llm", "max_tokens"))
            form = parse_json(answer)
            if form is not None:
                if copy:
                    form["page_text"] = copy                     # what was read, kept for checking (cache)
                return form
        if self.client:
            (self.cache_dir / f"page_{page_no:04d}_bad_answer.txt").write_text(answer or "", encoding="utf-8")
        return None

    # ------------------------------------------------------------ P1: the PDF's batch number on every page
    def header_batch(self, rec, ref):
        """P1: is the PDF's batch number (ref, stored once for the whole PDF) on this page's top part?
        1) OCR of the top part (any place, label or not; small OCR slips allowed)  2) the batch no. Qwen already
        read in the page form  3) only if both fail: Qwen on the header strip. Also reads the page labels (P15)."""
        page_no = rec["page_no"]
        top = self.cfg.getint("run", "header_height", fallback=450)          # header area = top part of the page (0-1000)
        prompt = (self.prompt_dir / "header_batch.txt").read_text(encoding="utf-8")
        key = hashlib.sha1(f"{self.model}|{prompt}|{top}|{bool(self.client)}|{ref}|v6".encode()).hexdigest()[:12]
        cache = self.cache_dir / f"p1_{page_no:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        page = pymupdf.open(self.pdf_path)[page_no - 1]
        clip = pymupdf.Rect(0, 0, page.rect.width, page.rect.height * top / 1000)
        pix = page.get_pixmap(dpi=300, clip=clip, colorspace=pymupdf.csGRAY)
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
        head_text = ocr(pytesseract.image_to_string, gray, config="--psm 6")
        if ref and not find_batch(head_text, ref):           # table lines hide text: read again without the grid,
            clean = remove_grid(gray)                         # then as sparse text (a number alone, no label)
            head_text += "\n" + ocr(pytesseract.image_to_string, clean, config="--psm 6")
            if not find_batch(head_text, ref):
                head_text += "\n" + ocr(pytesseract.image_to_string, clean, config="--psm 11")
        printout = (rec.get("llm") or {}).get("page_type") == "equipment_printout"
        if printout:                                                         # machine printout: its own batch field
            head_text += "\n" + (rec["ocr"].get("printout_text") or "")
        form_batch = clean_batch((rec.get("llm") or {}).get("batch_no"))
        out = {"ref": ref, "found_by": "", "ocr_other": batch_tokens(head_text, ref), "form": form_batch,
               "qwen": "", "has_header": True, "printout": printout}
        if ref and find_batch(head_text, ref):
            out["found_by"] = "OCR"
        elif ref and same_batch(form_batch, ref):
            out["found_by"] = "page form"
        elif ref and (turn := _sideways(page)):       # sideways page (landscape form scanned upright): the header
            full = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)   # runs along the side - turn it, read it all
            fg = np.frombuffer(full.samples, np.uint8).reshape(full.height, full.width)
            for k in (turn,):                        # (whole page: a cut-off top part made OCR miss the header)
                up = np.ascontiguousarray(np.rot90(fg, k))
                side = ocr(pytesseract.image_to_string, up, config="--psm 6")
                if not find_batch(side, ref):                            # same steps as the upright header above
                    clean = remove_grid(up)
                    side += "\n" + ocr(pytesseract.image_to_string, clean, config="--psm 6")
                    if not find_batch(side, ref):
                        side += "\n" + ocr(pytesseract.image_to_string, clean, config="--psm 11")
                if find_batch(side, ref):
                    out["found_by"] = "OCR (sideways page)"
                    break
        # P15: page label "Page X of Y" - header OCR and footer ("PRINTED BY ... Page X of Y")
        out["label_header_ocr"] = _page_label(head_text)
        foot = pymupdf.Rect(0, page.rect.height * 0.86, page.rect.width, page.rect.height)
        fpix = page.get_pixmap(dpi=300, clip=foot, colorspace=pymupdf.csGRAY)
        fgray = np.frombuffer(fpix.samples, np.uint8).reshape(fpix.height, fpix.width).copy()
        out["label_footer"] = _page_label(ocr(pytesseract.image_to_string, fgray, config="--psm 6"), last=True)
        if not out["found_by"] and self.client:                              # OCR and page form failed: focused look
            v = parse_json(self.ask(self.image(page_no, 250, clip), prompt, 200))
            if v is None:
                return out                                                     # not cached: retried next run
            out["qwen"] = clean_batch(v.get("batch_no"))
            out["has_header"] = bool(v.get("has_header")) or bool(out["qwen"])
            if same_batch(out["qwen"], ref):
                out["found_by"] = "Qwen"
            px, py = v.get("page_x"), v.get("page_y")
            out["label_header_qwen"] = ([int(px), int(py)] if str(px).isdigit() and str(py).isdigit()
                                        and 0 < int(px) <= int(py) else None)
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    # ------------------------------------------------------------ P5: signatures vs signature log
    def crop(self, page_no, bbox, pad=15, dpi=200):
        page = pymupdf.open(self.pdf_path)[page_no - 1]
        W, H = page.rect.width, page.rect.height
        x0, y0, x1, y1 = bbox
        clip = pymupdf.Rect(max(0, (x0 - pad) * W / 1000), max(0, (y0 - pad) * H / 1000),
                            min(W, (x1 + pad) * W / 1000), min(H, (y1 + pad) * H / 1000))
        return self.image(page_no, dpi, clip)

    def row_strip(self, page_no, bbox, pad=30):
        """Full page width around a sign box: the signature is found even if the box position is a bit off."""
        return self.crop(page_no, [0, bbox[1], 1000, bbox[3]], pad=pad, dpi=170)

    def match_candidates(self, rec, boxes, log_page, log, row_numbers):
        """P5: which of the given log rows (only these candidates) signed each box? Handwriting + readable initials.
        boxes = [(index in sign_boxes, box)]; row_numbers = 1-based log rows.
        Returns [{"index", "row" (1-based log row or None), "confidence", "reason"}] or None."""
        if not self.client or not boxes or not row_numbers:
            return None
        prompt = (self.prompt_dir / "match_candidates.txt").read_text(encoding="utf-8")
        rows = [r for r in log.get("rows") or [] if isinstance(r, dict) and (r.get("name") or r.get("emp_id"))]
        key = hashlib.sha1(json.dumps([self.key, prompt, log_page, rec["page_no"], row_numbers,
                                       [b.get("bbox") for _, b in boxes]], default=str).encode()).hexdigest()[:12]
        cache = self.cache_dir / f"p5c_{rec['page_no']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        images, persons = [], []
        for n, rn in enumerate(row_numbers, 1):
            r = rows[rn - 1]
            spec, src = r.get("specimen_bbox"), r.get("_page") or log_page     # row's own log page (all-logs case)
            if isinstance(spec, list) and len(spec) == 4 and all(isinstance(v, (int, float)) for v in spec):
                images.append(self.crop(src, [0, spec[1], 1000, spec[3]], pad=6, dpi=200))
            else:
                images.append(self.crop(src, log.get("table_bbox") or [0, 0, 1000, 1000], pad=6, dpi=150))
            persons.append(f"  P{n} (image {n}): {r.get('name', '')} | {r.get('department', '')} | "
                           f"date {r.get('date', '')} | activity {r.get('activity', '')}")
        images += [self.row_strip(rec["page_no"], b["bbox"]) for _, b in boxes]
        sigs = "\n".join(f"  S{n} (image {len(row_numbers) + n}): box '{b.get('label')}' in '{b.get('section')}', "
                         f"date {b.get('date')}" for n, (_, b) in enumerate(boxes, 1))
        text = prompt.replace("{persons}", "\n".join(persons)).replace("{boxes}", sigs)
        answer = re.search(r"\[.*\]", self.ask(images, text, 1500) or "", re.S)
        try:
            raw = json.loads(answer.group()) if answer else None
        except json.JSONDecodeError:
            raw = None
        if not isinstance(raw, list):
            return None                                             # not cached: retried next run
        out = []
        for a in raw:
            s = re.fullmatch(r"S?(\d+)", str(a.get("signature", "")).strip(), re.I) if isinstance(a, dict) else None
            if not (s and 1 <= int(s.group(1)) <= len(boxes)):
                continue
            p = re.fullmatch(r"P?(\d+)", str(a.get("person", "")).strip(), re.I)
            row = row_numbers[int(p.group(1)) - 1] if p and 1 <= int(p.group(1)) <= len(row_numbers) else None
            out.append({"index": boxes[int(s.group(1)) - 1][0], "row": row,
                        "confidence": float(a.get("confidence") or 0), "reason": a.get("reason", "")})
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    # ------------------------------------------------------------ P13: corrections / overwriting
    def find_corrections(self, rec):
        """Focused look for changed handwritten values (overwritten, struck, scribbled). Cached per page.
        The page is cut into 4 overlapping strips (more detail than one full-page image). p13_mode = one_call: all
        4 strips in ONE request (each labelled); strips: one request per strip (old way)."""
        if not self.client:
            return None
        prompt = (self.prompt_dir / "corrections.txt").read_text(encoding="utf-8")
        # hints from the page copy (step 1 of the page read): values it saw as overwritten / corrected
        copy = str((rec.get("llm") or {}).get("page_text") or "")
        hints = re.findall(r"\[(?:OVERWRITTEN|CORRECTED)[^\]]*\]", copy)
        if hints:
            prompt += ("\n\nHINT - when the whole page was copied, these possible changes were noted (check each one "
                       "closely in the strip where it is; report it ONLY if you can really see the old value; a hint "
                       "is not proof):\n" + "\n".join(f"- {h}" for h in hints[:15]))
        bands = [(0, 300), (250, 550), (500, 800), (750, 1000)]    # overlapping strips: more detail than a full page
        mode = self.cfg.get("run", "p13_mode", fallback="one_call").strip()
        key = hashlib.sha1(f"{self.model}|{prompt}|{bands}|{mode}".encode()).hexdigest()[:12]
        cache = self.cache_dir / f"p13_{rec['page_no']:04d}_{key}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        found = []                                                  # (band index, correction)
        if mode == "one_call":
            parts = []
            for n, (y0, y1) in enumerate(bands, 1):
                parts += [("text", f"STRIP {n} of {len(bands)} (page height {y0 / 10:.0f}-{y1 / 10:.0f}%):"),
                          self.crop(rec["page_no"], [0, y0, 1000, y1], pad=0, dpi=220)]
            text = (prompt + f"\n\nYou get {len(bands)} images: STRIP 1 to STRIP {len(bands)} of the SAME page, top to "
                    "bottom, with a small overlap. Check EVERY strip one by one, every value in it.\n"
                    "For each correction add \"strip\": the strip number it is in (1-4); its bbox is normalised "
                    "0-1000 over THAT strip. A correction seen in two strips (overlap): report it once.")
            answer = parse_json(self.ask(parts, text, 3000))
            if answer is None or not isinstance(answer.get("corrections"), list):
                return None                                         # not cached: retried next run
            for c in answer["corrections"]:
                if isinstance(c, dict):
                    n = c.get("strip")
                    n = int(n) if str(n).strip().isdigit() and 1 <= int(n) <= len(bands) else None
                    found.append((n, c))
        else:
            ink = handwriting_rows(rec)                     # y ranges of handwritten items (page form)
            for n, (y0, y1) in enumerate(bands, 1):
                if ink is not None and not any(a < y1 + 40 and b > y0 - 40 for a, b in ink):
                    continue                                # no handwriting in this strip: nothing can be overwritten
                answer = parse_json(self.ask(self.crop(rec["page_no"], [0, y0, 1000, y1], pad=0, dpi=220), prompt, 2000))
                if answer is None or not isinstance(answer.get("corrections"), list):
                    return None                                     # not cached: retried next run
                found += [(n, c) for c in answer["corrections"] if isinstance(c, dict)]
        out = []
        for n, c in found:
            b = c.get("bbox")
            if n and isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
                y0, y1 = bands[n - 1]
                c["bbox"] = [b[0], y0 + b[1] * (y1 - y0) / 1000, b[2], y0 + b[3] * (y1 - y0) / 1000]   # strip -> page
                if any(o.get("bbox") and abs(o["bbox"][1] - c["bbox"][1]) < 15 and abs(o["bbox"][0] - b[0]) < 30
                       for o in out):
                    continue                                        # same correction seen in the strip overlap
            elif n is None:
                c["bbox"] = None                                    # strip unknown: position not trusted
            out.append(c)
        cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    def strike_lines(self, page_no):
        """Long hand-drawn PEN (blue) lines on the page, normalised 0-1000: [(x1, y1, x2, y2)].
        Printed lines are black and handwriting strokes are short, so only strike-off lines are left."""
        page = pymupdf.open(self.pdf_path)[page_no - 1]
        pix = page.get_pixmap(dpi=100)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
        r, g, b = (rgb[..., i].astype(np.int16) for i in range(3))
        blue = ((b - r > 30) & (b - g > 5) & (r < 190)).astype(np.uint8) * 255
        blue = cv2.dilate(blue, np.ones((3, 3), np.uint8))
        h, w = blue.shape
        found = cv2.HoughLinesP(blue, 1, np.pi / 180, threshold=60, minLineLength=int(min(h, w) * 0.18), maxLineGap=25)
        if found is None:
            return []
        return [(x1 * 1000 / w, y1 * 1000 / h, x2 * 1000 / w, y2 * 1000 / h)
                for x1, y1, x2, y2 in np.asarray(found).reshape(-1, 4)]

    def mark_struck_blanks(self, rec):
        """P8: a blank whose area or section is crossed by a long pen line is struck off (set 'struck_line')."""
        blanks = [b for b in ((rec.get("llm") or {}).get("blanks") or []) if isinstance(b, dict)]
        if not blanks:
            return
        lines = self.strike_lines(rec["page_no"])
        for b in blanks:
            for key, pad in (("bbox", 40), ("section_bbox", 0)):
                box = b.get(key)
                if isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    area = [box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad]
                    if any(_crosses(area, ln) for ln in lines):
                        b["struck_line"] = True
                        break

    # ------------------------------------------------------------ the page record
    def read(self, page_no):
        cache = self.cache_dir / f"page_{page_no:04d}.json"
        rec = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        if "ocr" not in rec or rec["ocr"].get("blank_version") != BLANK_VERSION:   # P8 logic changed: recompute
            keep = (rec.get("ocr") or {}).get("printout_text", "missing")
            rec["ocr"] = self.part_a(page_no)
            if keep != "missing":
                rec["ocr"]["printout_text"] = keep
        if "printout_text" not in rec["ocr"]:
            rec["ocr"]["printout_text"] = (self.printout_text(page_no)
                                           if PRINTOUT_RE.search(rec["ocr"]["text"]) else None)
        if rec.get("llm_key") != self.key and self.client:
            printed = bool(rec["ocr"].get("printout_text")) or bool(MACHINE_PRINTED.search(rec["ocr"].get("text") or ""))
            rec["llm"] = self.part_b(page_no, rec["ocr"]["header"], printed)
            rec["llm_key"] = self.key if rec["llm"] is not None else None
        rec["page_no"] = page_no
        cache.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        return rec
