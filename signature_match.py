"""P5 (optional): is the signature in a sign box really one of the registered people of that department?

config.ini [run] signature_match = false | true      (false = P5 exactly as before, this file is not even loaded)
            signature_model = models/signet.pth       (SigNet weights, sigver project - download once, see below)
final_rules.json P5 params: sign_match_min = 0.75    (similarity below this for EVERY candidate -> check by hand)

How: the specimen signature of every person in the signature log (specimen_bbox, already read by the page form)
and the signature in the sign box are cut from the PDF, cleaned (box lines removed, ink centred), and turned into a
'fingerprint' (2048 numbers) by SigNet. Cosine similarity 0-1 compares them. No Claude call, no tokens.
The best score among the people of the box's department is stored in rec['p5_sign']; rules_check P5 turns a low
score into a 'Check by hand' item only (never an error, never removes a finding).

Never stops a review: no torch / no model file / any failure -> one warning, P5 as before.

SigNet weights: https://github.com/luizgh/sigver  (README -> 'Pre-trained models' -> signet.pth) into models/.
Check the model licence before company use.
"""
import hashlib
import json
import re
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
import pymupdf

INPUT = (150, 220)            # SigNet input (rows, cols)
RESIZE = (170, 242)           # resized before the centre crop, as in sigver
CANVAS = (952, 1360)          # sigver canvas for 600 dpi signatures


def _model_class():
    import torch.nn as nn

    def conv(cin, cout, k, stride=1, pad=0):
        return nn.Sequential(OrderedDict([("conv", nn.Conv2d(cin, cout, k, stride, pad, bias=False)),
                                          ("bn", nn.BatchNorm2d(cout)), ("relu", nn.ReLU())]))

    def fc(fin, fout):
        return nn.Sequential(OrderedDict([("fc", nn.Linear(fin, fout, bias=False)),
                                          ("bn", nn.BatchNorm1d(fout)), ("relu", nn.ReLU())]))

    class SigNet(nn.Module):                          # same layers / names as sigver, so its weights load
        def __init__(self):
            super().__init__()
            self.conv_layers = nn.Sequential(OrderedDict([
                ("conv1", conv(1, 96, 11, stride=4)), ("maxpool1", nn.MaxPool2d(3, 2)),
                ("conv2", conv(96, 256, 5, pad=2)), ("maxpool2", nn.MaxPool2d(3, 2)),
                ("conv3", conv(256, 384, 3, pad=1)), ("conv4", conv(384, 384, 3, pad=1)),
                ("conv5", conv(384, 256, 3, pad=1)), ("maxpool3", nn.MaxPool2d(3, 2))]))
            self.fc_layers = nn.Sequential(OrderedDict([("fc1", fc(256 * 3 * 5, 2048)), ("fc2", fc(2048, 2048))]))

        def forward(self, x):
            return self.fc_layers(self.conv_layers(x).view(x.shape[0], 256 * 3 * 5))

    return SigNet


def remove_lines(gray):
    """White out table / box lines (long straight strokes) so only the handwriting is left."""
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h, w = gray.shape
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, w // 3), 1)))
    lines |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, h // 2))))
    out = gray.copy()
    out[cv2.dilate(lines, np.ones((3, 3), np.uint8)) > 0] = 255
    return out


GRID_DPI = 200                # page render used to find table lines / cells (positions only)


def _line_pos(mask, axis, min_frac):
    """Centres of the table lines in a line mask: rows (axis=1) or columns (axis=0) whose line pixels cover at
    least min_frac of the region."""
    s = (mask > 0).sum(axis=axis)
    hit = np.where(s >= min_frac * mask.shape[axis])[0]
    out, start = [], None
    for i, v in enumerate(hit):
        if start is None:
            start = v
        if i == len(hit) - 1 or hit[i + 1] != v + 1:
            out.append((start + v) // 2)
            start = None
    return out


def _line_masks(gray, h_len, v_len):
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1)))
    v = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len)))
    return h, v


def specimen_cells(page_gray, log):
    """{row number (1-based, order of log rows): [x0, y0, x1, y1] 0-1000} - the real 'Specimen Signature' cells,
    found from the printed table: Tesseract finds the column header, OpenCV the table lines; the n-th data row is
    the n-th log row. Claude's specimen_bbox is only approximate (often the next column / one row off).
    {} when the table cannot be found (nothing is matched then)."""
    import pytesseract
    H, W = page_gray.shape
    tb = log.get("table_bbox") if isinstance(log.get("table_bbox"), list) and len(log["table_bbox"]) == 4 else [0, 0, 1000, 1000]
    x0, y0 = int(max(0, tb[0] - 30) * W / 1000), int(max(0, tb[1] - 80) * H / 1000)
    x1, y1 = int(min(1000, tb[2] + 30) * W / 1000), int(min(1000, tb[3] + 60) * H / 1000)
    reg = page_gray[y0:y1, x0:x1]
    if reg.size == 0:
        return {}
    hm, vm = _line_masks(reg, max(40, reg.shape[1] // 8), max(30, reg.shape[0] // 12))
    ys, xs = _line_pos(hm, 1, 0.4), _line_pos(vm, 0, 0.25)
    data = pytesseract.image_to_data(reg, output_type=pytesseract.Output.DICT, config="--psm 11")
    word = next(((data["left"][i] + data["width"][i] // 2, data["top"][i] + data["height"][i])
                 for i, t in enumerate(data["text"]) if re.search(r"(?i)specim", str(t))), None)
    if not word or len(xs) < 2 or len(ys) < 3:
        return {}
    col = next(((a, b) for a, b in zip(xs, xs[1:]) if a <= word[0] <= b), None)
    below = [y for y in ys if y > word[1]]
    if not col or len(below) < 2:
        return {}
    n = len([r for r in log.get("rows") or [] if isinstance(r, dict)])
    rows = list(zip(below, below[1:]))[:n]
    hts = [b - a for a, b in rows]
    if len(rows) < n or max(hts) > 1.8 * min(hts):
        return {}                                                       # row lines missed: rows unknown -> no match
    m = 4                                                              # stay inside the cell borders
    return {n: [(x0 + col[0] + m) * 1000 / W, (y0 + a + m) * 1000 / H, (x0 + col[1] - m) * 1000 / W,
                (y0 + b - m) * 1000 / H] for n, (a, b) in enumerate(rows, 1)}


def sign_cell(page_gray, bbox):
    """The table cell around the centre of Claude's sign box (its box is approximate) -> [x0, y0, x1, y1] 0-1000.
    A side with no table line nearby keeps Claude's edge."""
    H, W = page_gray.shape
    pad = 40
    rx0, ry0 = int(max(0, bbox[0] - pad) * W / 1000), int(max(0, bbox[1] - pad) * H / 1000)
    rx1, ry1 = int(min(1000, bbox[2] + pad) * W / 1000), int(min(1000, bbox[3] + pad) * H / 1000)
    reg = page_gray[ry0:ry1, rx0:rx1]
    if reg.size == 0:
        return bbox
    hm, vm = _line_masks(reg, 60, 40)
    cx, cy = int((bbox[0] + bbox[2]) / 2 * W / 1000) - rx0, int((bbox[1] + bbox[3]) / 2 * H / 1000) - ry0
    band = 25
    hs = _line_pos(hm[:, max(0, cx - band):cx + band], 1, 0.6)
    vs = _line_pos(vm[max(0, cy - band // 2):cy + band // 2, :], 0, 0.6)
    top = max([y for y in hs if y < cy - 5], default=None)
    bot = min([y for y in hs if y > cy + 5], default=None)
    left = max([x for x in vs if x < cx - 5], default=None)
    right = min([x for x in vs if x > cx + 5], default=None)
    m = 4
    return [((rx0 + left + m) * 1000 / W) if left is not None else bbox[0],
            ((ry0 + top + m) * 1000 / H) if top is not None else bbox[1],
            ((rx0 + right - m) * 1000 / W) if right is not None else bbox[2],
            ((ry0 + bot - m) * 1000 / H) if bot is not None else bbox[3]]


def ink_groups(gray):
    """Handwriting in a cell split into groups ('words'): strokes close side by side are one group, a line below /
    above is another. -> [(x, y, w, h, number of separate strokes, median stroke height)]"""
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, 8)
    comps = [st[i] for i in range(1, n) if st[i][4] >= 12 and st[i][3] >= 6]       # drop dust
    if not comps:
        return [], ink
    mh = int(np.median([c[3] for c in comps]))
    joined = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(mh * 0.9)), max(1, mh // 6))))
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats(joined, 8)
    out = []
    for g in range(1, n2):
        x, y, w, h, _ = st2[g]
        inside = [c for c in comps if x <= c[0] + c[2] / 2 <= x + w and y <= c[1] + c[3] / 2 <= y + h]
        if inside:
            out.append((x, y, w, h, len(inside), int(np.median([c[3] for c in inside]))))
    return out, ink


def is_date_group(g, written_date=""):
    """A handwritten date: a long row of many small strokes of about the same height ('20/06/24' = 6-8 strokes),
    much wider than tall. A signature is a few big joined strokes."""
    x, y, w, h, count, mh = g
    digits = len(re.sub(r"\D", "", str(written_date or ""))) or 6
    return count >= max(4, digits // 2) and w >= 2.5 * h and mh <= 0.8 * h + 2


def remove_date(gray, written_date=""):
    """White out the date group(s) so only the signature is left. Nothing removed when that would leave no ink
    (then the whole cell is used)."""
    groups, _ = ink_groups(gray)
    dates = [g for g in groups if is_date_group(g, written_date)]
    if not dates or len(dates) == len(groups):
        return gray
    out = gray.copy()
    for x, y, w, h, *_ in dates:
        out[max(0, y - 3):y + h + 3, max(0, x - 3):x + w + 3] = 255
    return out


def preprocess(gray):
    """sigver preprocessing: ink cropped, centred on a white canvas, inverted (ink white), resized, centre crop.
    None when there is no ink."""
    blurred = cv2.GaussianBlur(gray, (0, 0), 2)
    thr, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    r, c = np.where(blurred <= thr)
    if len(r) < 30:
        return None
    crop = gray[r.min():r.max() + 1, c.min():c.max() + 1]
    k = min(1.0, (CANVAS[0] - 2) / crop.shape[0], (CANVAS[1] - 2) / crop.shape[1])   # bigger than canvas: shrink
    if k < 1:
        crop = cv2.resize(crop, (max(1, int(crop.shape[1] * k)), max(1, int(crop.shape[0] * k))),
                          interpolation=cv2.INTER_AREA)
    canvas = np.full(CANVAS, 255, np.uint8)
    y0, x0 = (CANVAS[0] - crop.shape[0]) // 2, (CANVAS[1] - crop.shape[1]) // 2
    canvas[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]] = crop
    canvas[canvas > thr] = 255
    inv = 255 - canvas
    hr, wr = inv.shape[0] / RESIZE[0], inv.shape[1] / RESIZE[1]
    size = (int(round(inv.shape[1] / hr)), RESIZE[0]) if wr > hr else (RESIZE[1], int(round(inv.shape[0] / wr)))
    img = cv2.resize(inv, size, interpolation=cv2.INTER_AREA)
    y, x = (img.shape[0] - INPUT[0]) // 2, (img.shape[1] - INPUT[1]) // 2
    return img[y:y + INPUT[0], x:x + INPUT[1]]


class SignatureMatcher:
    def __init__(self, cfg, base_dir, pdf_path):
        self.pdf_path = pdf_path
        self.dpi = cfg.getint("run", "signature_dpi", fallback=600)
        path = Path(cfg.get("run", "signature_model", fallback="models/signet.pth"))
        path = path if path.is_absolute() else Path(base_dir) / path
        import torch
        self.torch = torch
        state = torch.load(path, map_location="cpu", weights_only=True)    # weights only: no code in the file runs
        state = state[0] if isinstance(state, (tuple, list)) else state      # sigver saves (model, clf, forg)
        self.model = _model_class()()
        self.model.load_state_dict(state)
        self.model.eval()
        self._cache, self._pages, self._spec = {}, {}, {}

    def page_gray(self, page_no):
        """Whole page at GRID_DPI (upright), for finding table cells."""
        if page_no not in self._pages:
            pix = pymupdf.open(self.pdf_path)[page_no - 1].get_pixmap(dpi=GRID_DPI, colorspace=pymupdf.csGRAY)
            self._pages[page_no] = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
        return self._pages[page_no]

    def specimen_box(self, log_page, log, n):
        """Specimen cell of the n-th row of the log on log_page (0-1000), or None."""
        if log_page not in self._spec:
            self._spec[log_page] = specimen_cells(self.page_gray(log_page), log)
        return self._spec[log_page].get(n)

    def _gray(self, page_no, bbox, pad=0):
        page = pymupdf.open(self.pdf_path)[page_no - 1]
        W, H = page.rect.width, page.rect.height
        x0, y0, x1, y1 = bbox
        clip = pymupdf.Rect(max(0, (x0 - pad) * W / 1000), max(0, (y0 - pad) * H / 1000),
                            min(W, (x1 + pad) * W / 1000), min(H, (y1 + pad) * H / 1000))
        pix = page.get_pixmap(dpi=self.dpi, clip=clip, colorspace=pymupdf.csGRAY)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)

    def signature_image(self, page_no, bbox, strip_date=False):
        """Cleaned signature crop (gray, before SigNet preprocessing)."""
        g = remove_lines(self._gray(page_no, bbox))
        return remove_date(g, strip_date if isinstance(strip_date, str) else "") if strip_date else g

    def fingerprint(self, page_no, bbox, strip_date=False):
        """2048 numbers for the signature in this box (unit length), or None (no ink / bad box)."""
        if not (isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(v, (int, float)) for v in bbox)):
            return None
        key = hashlib.sha1(repr((page_no, bbox, self.dpi, strip_date)).encode()).hexdigest()
        if key not in self._cache:
            img = preprocess(self.signature_image(page_no, bbox, strip_date))
            if img is None:
                self._cache[key] = None
            else:
                with self.torch.no_grad():
                    x = self.torch.from_numpy(img).float().div(255).view(1, 1, *INPUT)
                    v = self.model(x)[0].numpy()
                n = np.linalg.norm(v)
                self._cache[key] = v / n if n else None
        return self._cache[key]

    def box_cell(self, page_no, box):
        b = box.get("bbox")
        if not (isinstance(b, list) and len(b) == 4):
            return None
        return sign_cell(self.page_gray(page_no), b)

    def person_cell(self, r, logs):
        """Specimen cell of one log person: row order within its own log page."""
        lp = r.get("_page")
        log = logs.get(lp) if lp else None
        if not log:
            return None
        same = [x for x in log.get("rows") or [] if isinstance(x, dict)]
        n = next((i for i, x in enumerate(same, 1) if x.get("name") == r.get("name") and x.get("emp_id") == r.get("emp_id")), None)
        return self.specimen_box(lp, log, n) if n else None

    def match(self, page_no, box, people, logs):
        """Best match of the box signature among the given log rows -> {score, name, scores} or None.
        logs = {log page: log} (rows with '_page')."""
        mine = self.fingerprint(page_no, self.box_cell(page_no, box),
                                strip_date=str(box.get("date") or "") or True)
        if mine is None:
            return None
        scores = []
        for r in people:
            cell = self.person_cell(r, logs)
            spec = self.fingerprint(r["_page"], cell) if cell else None
            if spec is not None:
                scores.append((float(mine @ spec), str(r.get("name") or r.get("emp_id") or "?")))
        if not scores:
            return None
        best = max(scores)
        return {"score": round(best[0], 3), "name": best[1],
                "scores": [{"name": n, "score": round(s, 3)} for s, n in sorted(scores, reverse=True)]}


def run(cfg, base_dir, pdf_path, records, people_of, logs):
    """Fills rec['p5_sign'] = {box index: match} for every P5 box. people_of(box, rows) -> candidate rows;
    logs = {log page: log} from rules_check.p5_assignments. Any failure: a warning, nothing filled (P5 as before)."""
    # results are saved per page (like the page readings): a re-run of the same PDF loads them instead of running
    # SigNet again on every box (minutes on a big BMR). The key holds everything the result depends on.
    cache_dir = Path(base_dir) / cfg.get("paths", "output", fallback="output") / "cache" / Path(pdf_path).stem.replace(" ", "_")
    model = Path(cfg.get("run", "signature_model", fallback="models/signet.pth"))
    model = model if model.is_absolute() else Path(base_dir) / model
    # no file size in the key: a PC without the model file (pulled from git) still uses the saved results
    stamp = f"{model.name}|{cfg.getint('run', 'signature_dpi', fallback=600)}|v2"
    sm = None
    for rec in records:
        if not rec.get("p5_boxes"):
            continue
        boxes = (rec.get("llm") or {}).get("sign_boxes") or []
        todo = []
        for m in rec["p5_boxes"]:
            try:
                box = boxes[m["index"]]
                rows = [r for r in (m.get("all") or m["log"]).get("rows") or [] if isinstance(r, dict)]
                todo.append((m["index"], box, people_of(box, rows)))
            except Exception:
                continue
        what = [[i, {k: box.get(k) for k in ("label", "row", "name", "date", "bbox")},
                 [[r.get("name"), r.get("emp_id"), r.get("_page"), r.get("specimen_bbox")] for r in ppl]]
                for i, box, ppl in todo]
        key = hashlib.sha1(json.dumps([stamp, what], default=str, sort_keys=True).encode()).hexdigest()[:12]
        cache = cache_dir / f"p5s_{rec['page_no']:04d}_{key}.json"
        if cache.exists():
            out = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
        else:
            if sm is None:                                  # model loaded only when something is not saved yet
                try:
                    sm = SignatureMatcher(cfg, base_dir, pdf_path)
                except Exception as e:                      # no model / torch on this PC: saved pages still used
                    print(f"  ! Signature match off for pages not saved yet: {type(e).__name__}: {e}")
                    sm = False
            if sm is False:
                continue
            out, failed = {}, False
            for i, box, ppl in todo:
                try:
                    res = sm.match(rec["page_no"], box, ppl, logs)
                    if res:
                        out[i] = res
                except Exception as e:
                    failed = True
                    print(f"  ! Signature match skipped on page {rec['page_no']}: {type(e).__name__}: {e}")
            if not failed:                                  # a failed box is tried again next run
                cache_dir.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(out), encoding="utf-8")
        if out:
            rec["p5_sign"] = out
