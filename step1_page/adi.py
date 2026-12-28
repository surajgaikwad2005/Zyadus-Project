"""Azure Document Intelligence (ADI, model prebuilt-layout) as the reader of the page: printed words and the turn of the page.

ADI gets no instruction: only the page picture is sent, the answer is always words, positions and tables. What a page is (type, title,
batch number ...) is decided by our own rules. Every answer is kept in output/adi/<pdf>/, so a page is sent and paid only once.
Used when config.ini says [step1] reader = adi; a page ADI could not read goes to Tesseract."""
import configparser
import json
import math
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "output" / "adi"
API = "/documentintelligence/documentModels/prebuilt-layout:analyze?api-version=2024-11-30"
AZURE = (".cognitiveservices.azure.com", ".api.cognitive.microsoft.com")    # the key goes to these addresses only
SEND_DPI, AT_ONCE, WAIT = 200, 8, 180                                       # WAIT = seconds for one page
CODE = re.compile(r"[A-Z]{1,3}\d{4,8}")                                     # a batch number
RECORD = re.compile(r"\bB[MP]R/[A-Z0-9/\-]{4,}[A-Z0-9]")
PAGE = re.compile(r"(?i)\W*(\d{1,3})\s*(?:of|0f)\s*(\d{1,3})(?!\d)")
CLOCK = re.compile(r"\W*\d{0,2}\s*:\s*\d\d\W*")                               # 13:24, also ":24" when the hours were lost


class Refused(RuntimeError):
    """Wrong key, address or no access: no other page will work either."""


def reader():
    """'adi' or 'tesseract' (config.ini, [step1] reader)."""
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "config.ini", encoding="utf-8")
    return "adi" if cfg.get("step1", "reader", fallback="tesseract").split(";")[0].strip().lower() == "adi" else "tesseract"


def settings():
    """(endpoint, key) from .env or the environment. The key is never printed."""
    env, file = {}, ROOT / ".env"
    for line in file.read_text(encoding="utf-8").splitlines() if file.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    endpoint, key = (os.environ.get(k) or env.get(k) or "" for k in ("ADI_ENDPOINT", "ADI_KEY"))
    if not endpoint or not key:
        raise Refused("ADI_ENDPOINT / ADI_KEY are empty in .env")
    url = urlparse(endpoint)
    if url.scheme != "https" or not (url.hostname or "").endswith(AZURE):
        raise Refused("ADI_ENDPOINT is not an Azure address (https://<name>.cognitiveservices.azure.com/)")
    return f"https://{url.hostname}", key


def answer_file(pdf, page_no):
    return OUT / Path(pdf).stem.replace(" ", "_") / f"page_{page_no:04d}.json"


def saved(pdf, page_no):
    """The kept answer of this page of this PDF, None = not sent yet (or it belongs to another PDF with the same name)."""
    file = answer_file(pdf, page_no)
    if not file.exists():
        return None
    try:
        kept = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:                                                      # half written
        return None
    return kept if kept.get("pdf_size") == os.path.getsize(pdf) else None


def send(client, endpoint, key, picture):
    """One page picture (JPEG bytes) -> (analyzeResult, seconds)."""
    head, start = {"Ocp-Apim-Subscription-Key": key}, time.time()

    def call(method, url, **more):
        while True:
            r = client.request(method, url, headers={**head, **({"Content-Type": "image/jpeg"} if more else {})}, **more)
            if r.status_code not in (429, 500, 503) or time.time() - start > WAIT:     # busy: wait and ask again
                break
            try:
                pause = float(r.headers.get("Retry-After") or 2)
            except ValueError:
                pause = 2.0
            time.sleep(min(30.0, pause))
        if r.status_code in (401, 403, 404):
            raise Refused(f"ADI answered {r.status_code} (key, address or access)")
        if r.status_code >= 400:
            raise RuntimeError(f"ADI answered {r.status_code}: {r.text[:300]}")
        return r
    place = call("POST", endpoint + API, content=picture).headers["Operation-Location"]
    if urlparse(place).scheme != "https" or not (urlparse(place).hostname or "").endswith(AZURE):
        raise RuntimeError("ADI gave an address outside Azure for the answer")
    while time.time() - start < WAIT:
        time.sleep(1)
        got = call("GET", place).json()
        if got["status"] == "succeeded":
            return got["analyzeResult"], round(time.time() - start, 1)
        if got["status"] == "failed":
            raise RuntimeError(f"ADI could not read the page: {json.dumps(got.get('error'))[:300]}")
    raise RuntimeError(f"no answer in {WAIT} seconds")


def fetch(client, endpoint, key, pdf, page_no):
    """Sends one page and keeps the answer."""
    import cv2
    from step1_page import render
    im = render.page_image(str(pdf), page_no, SEND_DPI)
    result, seconds = send(client, endpoint, key, cv2.imencode(".jpg", im[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes())
    file = answer_file(pdf, page_no)
    file.parent.mkdir(parents=True, exist_ok=True)
    half = file.with_suffix(".tmp")
    half.write_text(json.dumps({"pdf_size": os.path.getsize(pdf), "seconds": seconds, "result": result}, ensure_ascii=False), encoding="utf-8")
    half.replace(file)


# ---------- the answer in the format of step 1 ----------

def box(polygon, w, h, turn):
    """8 numbers (4 corners in pixels of the picture as sent) -> [x0, y0, x1, y1] in 0-1000 of the upright page."""
    x, y = [v / w for v in polygon[0::2]], [v / h for v in polygon[1::2]]
    for _ in range(turn):                                                   # same direction as np.rot90
        x, y = y, [1 - v for v in x]
    return [round(1000 * v, 1) for v in (min(x), min(y), max(x), max(y))]


def _in_lines(words):
    """Words line by line from top to bottom, as Tesseract gives them (ADI goes cell by cell)."""
    lines = []
    for w in sorted(words, key=lambda q: q[1][1] + q[1][3]):
        mid, high = (w[1][1] + w[1][3]) / 2, w[1][3] - w[1][1]
        line = next((l for l in reversed(lines[-4:]) if abs(l[0] - mid) <= max(3, 0.4 * min(high, l[1]))), None)
        if line is None:
            lines.append(line := [mid, high, []])
        line[2].append(w)
    return [w for l in lines for w in sorted(l[2], key=lambda q: q[1][0])]


def to_step1(result):
    """analyzeResult of one page -> {"words": printed words, "hand": handwritten words, "turn", "cells"}; a word = (text, box, 0-100)."""
    page = result["pages"][0]
    w, h, turn = page["width"], page["height"], round((page.get("angle") or 0) / 90) % 4
    pen = [(s["offset"], s["offset"] + s["length"]) for st in result.get("styles") or [] if st.get("isHandwritten") for s in st["spans"]]
    words, hand = [], []
    for v in page.get("words") or []:
        b = [round(n) for n in box(v["polygon"], w, h, turn)]
        to = hand if any(a <= v["span"]["offset"] < e for a, e in pen) else words
        if to and not re.search(r"\w", v["content"]) and 0 <= b[0] - to[-1][1][2] <= 6 and abs(b[1] - to[-1][1][1]) <= 12:     # 'No' + '.:'
            t, q, c = to[-1]
            to[-1] = (t + v["content"], [q[0], min(q[1], b[1]), b[2], max(q[3], b[3])], c)
        else:
            to.append((v["content"], b, round(100 * v["confidence"])))
    cells = [{"box": box(c["boundingRegions"][0]["polygon"], w, h, turn), "table": t, "row": c["rowIndex"], "col": c["columnIndex"],
              "rows": c.get("rowSpan", 1), "cols": c.get("columnSpan", 1), "kind": c.get("kind", "content"), "text": c.get("content", "")}
             for t, table in enumerate(result.get("tables") or []) for c in table["cells"] if c.get("boundingRegions")]
    if turn % 2:
        w, h = h, w
    tilt = math.tan(math.radians(((page.get("angle") or 0) + 45) % 90 - 45)) * w / h       # how much a line sinks from left to right (0-1000 over 0-1000)
    return {"words": _in_lines(words), "hand": _in_lines(hand), "turn": turn, "tilt": tilt, "cells": cells}


def handwritten(azure, cells):
    """On a form a clock time in a table cell is never printed, also when ADI took it for print -> (printed words, handwritten words)."""
    inside = lambda b: any(q[0] <= (b[0] + b[2]) / 2 <= q[2] and q[1] <= (b[1] + b[3]) / 2 <= q[3] for q in cells)
    clock = [w for w in azure["words"] if CLOCK.fullmatch(w[0]) and inside(w[1])]
    return [w for w in azure["words"] if w not in clock], azure["hand"] + clock


# ---------- the title block, from ADI's printed words ----------

def batch_no(words):
    """The printed batch number: beside, below or above 'Batch No.'; else the number printed alone at the top of the page. "" = none."""
    from step1_page import batch_no as near
    codes = [(m.group(), b) for t, b, c in words if (m := CODE.fullmatch(t.strip(".,:;|()")))]
    best = []
    for x0, y0, x1, y1 in near.labels(words):
        for t, b in codes:
            mid = (b[1] + b[3]) / 2
            if x0 - 5 <= b[0] <= x1 + near.RIGHT and y0 - near.ABOVE <= mid <= y1 + near.BELOW:
                best.append((abs(mid - (y0 + y1) / 2) * 3 + max(0, b[0] - x1), t))
    if best:
        return min(best)[1]
    top = {t for t, b in codes if b[3] < 175}
    return top.pop() if len(top) == 1 else ""


def record_no(words):
    m = RECORD.search(" ".join(t for t, b, c in words if b[1] < 230))
    return m.group() if m else ""


def page_of(words):
    """[page, pages] of the form itself: title block first. The line 'PRINTED BY ... Page 29 of 220' counts the print, not the form: never
    used. [] = not readable."""
    mid = lambda b: (b[1] + b[3]) / 2
    for t, b, c in sorted((w for w in words if re.match(r"(?i)\W*page\b", w[0])), key=lambda w: w[1][1] >= 230):
        line = sorted((w for w in words if abs(mid(w[1]) - mid(b)) <= 6), key=lambda w: w[1][0])
        if any(re.match(r"(?i)printed\b", w[0]) and w[1][0] < b[0] for w in line):
            continue
        m = PAGE.match(re.sub(r"(?i)^\W*page", "", t) + " " + " ".join(w[0] for w in line if w[1][0] > b[0] and w[1][0] - b[2] <= 130))
        if m and 0 < int(m[1]) <= int(m[2]):
            return [int(m[1]), int(m[2])]
    return []
