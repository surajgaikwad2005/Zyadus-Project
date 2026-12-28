"""Which cells are shaded grey, so nobody fills them in (OpenCV, no LLM).

Every value is compared with the white paper of the same page, measured outside the tables at the same height (a scan can be darker at
one end). Shading is either fine dots all over the cell (dots vanish when the picture is blurred a little, letters do not) or smooth
(darker than the paper). Smooth shading ends sharply at a cell border; a haze around the logo or a shadow of the scanner does not.
The logo behind the table has a strong colour, shading has almost none: a cell is judged by its part beside the logo, and a cell that
lies wholly on the logo gets a wider "not sure"."""
import cv2
import numpy as np

TILE = 14                                                   # points at 300 dpi
LOGO = 12                                                   # more colour than the paper: logo, not shading
HAZE = 15.0                                                # beside the logo the paper itself can be darker by nearly this much
GREY, WHITE = 4.5, 3.0                                      # darker than the paper by this much (0-255): perhaps shaded / not
STEP, FLAT = 3.0, 1.5                                       # behind the border it gets lighter by this much: shading / none
DOTS = 6.0                                                  # more uneven than the paper by this much: dots or letters
SPECK, SPECKS = 9, 0.02                                     # a dot is no longer than this (points); part of a tile covered by dots
BLUR = 0.35                                                 # of dots, no more than this part of the unevenness is left after blurring


def _specks(top, soft):
    """(dots, letters and lines) as pictures of 0/1: everything darker than right around it, by the size of the separate pieces."""
    dark = (top < soft - 6).astype(np.uint8)
    n, names, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=4)
    small = np.maximum(stats[:, 2], stats[:, 3]) <= SPECK
    small[0] = False
    dots = small[names]
    return dots.astype(np.uint8), (dark.astype(bool) & ~dots).astype(np.uint8)


class _Page:
    """The page in tiles, as difference to its own white paper: darker, more (colour), uneven, dotted."""

    def __init__(self, rgb, cells):
        h, w = self.h, self.w = rgb.shape[:2]
        th, tw = h // TILE, w // TILE
        cut = np.s_[:th * TILE, :tw * TILE]
        mean = lambda a: cv2.resize(a[cut].astype(np.float32), (tw, th), interpolation=cv2.INTER_AREA)       # one number for each tile, little memory
        spread = lambda a: np.sqrt(np.maximum(mean(cv2.multiply(a, a, dtype=cv2.CV_32F)) - mean(a) ** 2, 0))
        top, low = rgb.max(axis=2), rgb.min(axis=2)
        light, uneven = (mean(top) + mean(low)) / 2, spread(top)
        colour = np.median((top - low)[cut].reshape(th, TILE, tw, TILE).swapaxes(1, 2).reshape(th, tw, -1), axis=2)
        del low
        soft = cv2.GaussianBlur(top.astype(np.float32), (0, 0), 4)
        blurred = spread(soft)
        specks, letters = _specks(top, soft)
        del soft
        few, ink = mean(specks), mean(letters)
        del specks, letters
        free = np.ones(light.shape, bool)
        for c in cells:
            free[max(0, int(c[1] * h / 1000 / TILE) - 1):int(c[3] * h / 1000 / TILE) + 2, max(0, int(c[0] * w / 1000 / TILE) - 1):int(c[2] * w / 1000 / TILE) + 2] = False
        free[:4], free[-4:], free[:, :4], free[:, -4:] = False, False, False, False
        if free.sum() < 200:
            free[:] = True
        calm = free & (uneven <= np.percentile(uneven[free], 60))
        base, flat = float(np.percentile(colour[calm], 30)), float(np.median(uneven[calm]))
        paper = calm & (np.abs(colour - base) <= LOGO / 2) & (light >= np.median(light[calm]) - 25)
        if paper.sum() < 50:
            paper = calm
        level = np.full(th, float(np.median(light[paper])))
        for y in range(th):                                 # paper at this height
            near = np.s_[max(0, y - 6):y + 7]
            if paper[near].sum() >= 25:
                level[y] = np.median(light[near][paper[near]])
        self.darker, self.more, self.uneven = level[:, None] - light, colour - base, uneven - flat
        self.dotted = (self.uneven >= DOTS) & (blurred <= BLUR * uneven) & (few > ink) & (few >= SPECKS)
        self.letters = (self.uneven >= DOTS) & ~self.dotted
        logo = free & (self.more > 2 * LOGO) & (self.uneven <= 5)
        slope = float(np.clip(np.median(self.darker[logo] / self.more[logo]), 0.3, 1.0)) if logo.sum() >= 40 else 0.65
        on = cv2.morphologyEx((self.more >= LOGO).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))      # ink of a pen is thin
        self.near_logo = cv2.dilate(on, np.ones((9, 9), np.uint8)) > 0
        self.beside_logo = (self.more < LOGO) & (cv2.dilate(on, np.ones((3, 3), np.uint8)) == 0)
        self.level_out = self.darker - np.where(self.beside_logo, 0, slope * self.more)       # the logo's own darkness taken off

    def inside(self, c):
        """The tiles wholly inside a cell, away from its borders: (first row, end, first column, end)."""
        a, b = int(np.ceil((c[0] * self.w / 1000 + 7) / TILE)), int((c[2] * self.w / 1000 - 7) // TILE)
        u, v = int(np.ceil((c[1] * self.h / 1000 + 6) / TILE)), int((c[3] * self.h / 1000 - 6) // TILE)
        return max(0, u), min(self.darker.shape[0], v), max(0, a), min(self.darker.shape[1], b)


def _measure(page, c):
    """(darker, share of dotted tiles, on the logo) of a cell, None = too small or full of ink."""
    u, v, a, b = page.inside(c)
    at = np.s_[u:v, a:b]
    if v - u < 1 or b - a < 1:
        return None
    dots, calm, beside = page.dotted[at].ravel(), page.uneven[at].ravel() < DOTS, page.beside_logo[at].ravel()
    known = dots.sum() + calm.sum()
    if known < 3:
        return None
    on = (calm & beside).sum() < max(2, 0.05 * known)
    use = calm if on else calm & beside
    dark = float(np.median(page.level_out[at].ravel()[use])) if use.any() else 0.0
    return round(dark, 1), round(float(dots.sum() / known), 2), bool(on), bool(page.near_logo[at].any())


def _steps(page, c, others):
    """How much lighter it gets right behind each border of a cell; borders to the cells of its own block are left out."""
    u, v, a, b = page.inside(c)
    good = (page.uneven < DOTS) & page.beside_logo
    out = []
    for inner, outer in ((np.s_[u:u + 2, a:b], np.s_[max(0, u - 4):max(0, u - 1), a:b]), (np.s_[max(u, v - 2):v, a:b], np.s_[v + 1:v + 4, a:b]),
                         (np.s_[u:v, a:a + 2], np.s_[u:v, max(0, a - 4):max(0, a - 1)]), (np.s_[u:v, max(a, b - 2):b], np.s_[u:v, b + 1:b + 4])):
        inside, beyond = good[inner], good[outer] & ~others[outer]
        if inside.sum() >= 2 and beyond.sum() >= 2:
            out.append(float(np.median(page.darker[inner][inside]) - np.median(page.darker[outer][beyond])))
    return out


def _touch(a, b, gap=8):
    return a[0] <= b[2] + gap and b[0] <= a[2] + gap and a[1] <= b[3] + gap and b[1] <= a[3] + gap


def _sharp(page, cells, dark):
    """dark = {number of a cell that may be smoothly shaded: how dark} -> {number: how much lighter it gets behind the borders of the
    cell, or of the block of equally dark cells it belongs to; None = cannot be seen}."""
    block, out = {i: i for i in dark}, {}

    def root(i):
        while block[i] != i:
            i = block[i]
        return i
    numbers = list(dark)
    for k, i in enumerate(numbers):
        for j in numbers[:k]:
            if abs(dark[i] - dark[j]) <= STEP and _touch(cells[i], cells[j]):
                block[root(i)] = root(j)
    for g in {root(i) for i in numbers}:
        mine = [i for i in numbers if root(i) == g]
        others = np.zeros(page.darker.shape, bool)
        for i in mine:
            c = cells[i]
            others[int(c[1] * page.h / 1000 / TILE):int(c[3] * page.h / 1000 / TILE) + 1, int(c[0] * page.w / 1000 / TILE):int(c[2] * page.w / 1000 / TILE) + 1] = True
        own = {i: _steps(page, cells[i], others) for i in mine}
        every = [s for v in own.values() for s in v]
        for i in mine:
            steps = own[i] if len(own[i]) >= 2 else every
            out[i] = float(np.median(steps)) if steps else None
            if own[i] and min(own[i]) <= -FLAT and out[i] is not None:             # darker behind one border: a slope (haze), not a shaded cell
                out[i] = min(out[i], STEP - 0.1)
    return out


def shaded(rgb, cells, why=None):
    """-> ["grey" | "white" | "?"] of every cell. rgb = the upright page at 300 dpi. why: a list that gets the measured values."""
    page = _Page(rgb, cells)
    seen = [_measure(page, c) for c in cells]
    if why is not None:
        why += seen
    sharp = _sharp(page, cells, {i: m[0] for i, m in enumerate(seen) if m and m[1] < 0.3 and m[0] > WHITE})
    out = []
    for i, m in enumerate(seen):
        if m is None:
            out.append("?")
        elif m[1] >= 0.3:
            part = m[3] and any(q is not None and 0.05 <= q[1] < 0.6 and _touch(cells[i], cells[j]) for j, q in enumerate(seen) if j != i)
            out.append("grey" if m[1] >= 0.6 and not part else "?")                # a logo printed as dots covers its neighbours only in part
        elif m[0] <= WHITE:
            out.append("white")
        else:
            step = sharp[i]
            grey, white = step is not None and step >= STEP and m[0] >= GREY, step is not None and step <= FLAT
            out.append("grey" if grey and not m[2] and (not m[3] or m[0] >= HAZE) else "white" if white else "?")       # the logo has a haze around it
    known = list(out)
    for i, c in enumerate(cells):                           # not sure: a column is shaded as a whole; the cells just above and below decide
        if known[i] == "?" and seen[i] is not None:
            beside = {known[j] for j, q in enumerate(cells) if j != i and known[j] != "?" and abs(q[0] - c[0]) <= 6 and abs(q[2] - c[2]) <= 6 and _touch(q, c)}
            slope = min(_steps(page, c, np.zeros(page.darker.shape, bool)), default=0) <= -FLAT
            if beside == {"grey"} and not slope or beside == {"white"} and seen[i][0] < GREY and seen[i][1] < 0.3:
                out[i] = beside.pop()
    return out
