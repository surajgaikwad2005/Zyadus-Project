"""Step 2, part 3: the pictures for Qwen - the whole page, then zooms of it, every handwritten cell with its red number."""
import base64

import cv2
import numpy as np

from step1_page.render import page_image
from step2_read import plan

VERSION = "2"                                                # change it when the pictures change: saved answers are then redone
ZOOM_DPI, PAGE_WIDTH = 220, 1000
BAND = 0.36                                                  # height of one zoom, part of the page (upright page)


def _numbers(im, cells):
    """Red number at the top left of each cell: inside, or a little higher on the cell's upper line when a digit is written there."""
    h, w = im.shape[:2]
    dark = im.min(axis=2) < 150
    for n, c in enumerate(cells, 1):
        x0, y0 = c[0] * w / 1000, c[1] * h / 1000
        (tw, th), _ = cv2.getTextSize(str(n), cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        spots = [(x0 + 3, y0 + 3), (x0 + 3, y0 - 1), (x0 + 3, y0 - th / 2), (x0 - tw / 2, y0 + 3), (x0 - tw / 2, y0 - th / 2)]
        pen = [dark[max(0, int(y)):int(y) + th + 2, max(0, int(x)):int(x) + tw + 2].mean() for x, y in spots]
        clean = [i for i, v in enumerate(pen) if v < 0.05]
        x, y = (int(v) for v in spots[clean[0] if clean else int(np.argmin(pen))])
        cv2.rectangle(im, (x - 1, y - 1), (x + tw + 1, y + th + 1), (255, 255, 255), -1)
        cv2.putText(im, str(n), (x, y + th), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (230, 0, 0), 1, cv2.LINE_AA)


def _labels(im, cells):
    """The same numbers as white digits on a red label LEFT of each cell, outside it: they cannot be taken for handwriting in the cell."""
    h, w = im.shape[:2]
    for n, c in enumerate(cells, 1):
        x0, y0 = int(c[0] * w / 1000), int(c[1] * h / 1000)
        (tw, th), _ = cv2.getTextSize(str(n), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        x, y = max(0, x0 - tw - 9), min(h - th - 7, y0 + 3)
        cv2.rectangle(im, (x, y), (x + tw + 6, y + th + 6), (230, 0, 0), -1)
        cv2.putText(im, str(n), (x + 3, y + th + 2), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)


def _bands(cells, step):
    """Page height cut into zooms of about `step` (0-1000); a cut never goes through a cell with a number."""
    cuts, y = [0], 0
    while 1000 - y > step * 1.25:
        want = y + step
        free = [v for v in range(int(want - step * 0.35), int(want + step * 0.2)) if not any(c[1] - 2 < v < c[3] + 2 for c in cells)]
        y = min(free, key=lambda v: abs(v - want)) if free else want
        cuts.append(int(y))
    return list(zip(cuts, cuts[1:] + [1000]))


def _jpg(im):
    return base64.b64encode(cv2.imencode(".jpg", im[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 90])[1]).decode()


def pictures(pdf, r, mode, outside=False):
    """r = step 1 result of the page, mode = "small" | "full" -> [jpg as base64]: the page, then its zooms from top to bottom.
    outside = the numbers stand on a red label beside the cells (second question of a page, see run.repeated)."""
    im = np.ascontiguousarray(np.rot90(page_image(pdf, r["page"], ZOOM_DPI if mode == "full" else 130), r["turn"]))
    if mode == "small":
        return [_jpg(im)]
    cells = plan.written_cells(r)
    (_labels if outside else _numbers)(im, cells)
    h, w = im.shape[:2]
    f = PAGE_WIDTH / min(h, w)
    out = [_jpg(cv2.resize(im, None, fx=f, fy=f, interpolation=cv2.INTER_AREA))]
    for a, b in _bands(cells, 1000 * BAND * (1.4 if w > h else 1)):
        out.append(_jpg(im[max(0, a - 12) * h // 1000:min(1000, b + 12) * h // 1000]))
    return out
