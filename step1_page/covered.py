"""Which cells a pen line (NA line) covers (geometry only, no LLM).

A line covers the cells it passes through and the empty cells of the same rows of the same table. A cell with an entry of its own is
never covered, and never a cell of another table. NA, signature and date written at the line belong to the line. The empty row directly
above the start and just below the end of the line, and anything unclear, is "?": Qwen looks at it in the same call that reads the page."""
import re

import cv2
import numpy as np

INK = 40                                                    # darker than the paper around it: ink
NOTE = re.compile(r"(?i)^\W*n\W?[ao1]\W*$|\d{1,2}\s*[/.\-|]\s*\d{1,2}\s*[/.\-|]\s*\d{2,4}|^\W*not\s+applicable\W*$")


def _groups(lines, w, h):
    """Pieces of one NA line with the NA between them -> lists of numbers."""
    P = [np.array(q["points"]) * [w / 1000, h / 1000] for q in lines]
    P = [p if tuple(p[0][::-1]) <= tuple(p[-1][::-1]) else p[::-1] for p in P]
    group = list(range(len(P)))
    for i, a in enumerate(P):
        for j, b in enumerate(P):
            if i == j or group[i] == group[j]:
                continue
            gap, d1, d2 = b[0] - a[-1], a[-1] - a[0], b[-1] - b[0]
            n, n1, n2 = np.hypot(*gap), np.hypot(*d1), np.hypot(*d2)
            angle = lambda u, v: np.degrees(np.arccos(np.clip(u @ v / max(1e-6, np.hypot(*u) * np.hypot(*v)), -1, 1)))
            if n <= (0.25 if angle(d1, d2) <= 15 and angle(d1, gap) <= 15 else 0.16) * w and n <= 1.5 * max(n1, n2) and angle(d1, d2) <= 25 and (n < 0.02 * w or angle(d1, gap) <= 40) and max(n1, n2) >= 0.08 * w:
                old, new = group[j], group[i]
                group = [new if g == old else g for g in group]
    return P, [[i for i, g in enumerate(group) if g == k] for k in sorted(set(group))]


def _tables(cells):
    """Number of the table of every cell when nobody else knows it: cells that touch each other."""
    out = list(range(len(cells)))

    def root(i):
        while out[i] != i:
            i = out[i]
        return i
    for i, a in enumerate(cells):
        for j, b in enumerate(cells[:i]):
            if a[0] <= b[2] + 7 and b[0] <= a[2] + 7 and a[1] <= b[3] + 7 and b[1] <= a[3] + 7:
                out[root(i)] = root(j)
    return [root(i) for i in range(len(cells))]


def covered(rgb, bg, words, cells, lines, tables=None, hand=None):
    """-> (["" | "covered" | "?"] of every cell, [{"lines": numbers, "cells": numbers, "note": numbers of the cells with NA / sign / date}]).
    rgb = the upright page at 150 dpi, words = printed words, lines = pen_lines(...), tables = number of the table of every cell,
    hand = handwriting read by ADI [(text, box, conf)] or None."""
    h, w = rgb.shape[:2]
    out, found = [""] * len(cells), []
    if not lines or not cells:
        return out, found
    dark = (np.clip((bg.astype(np.int16) - rgb).max(axis=2), 0, 255) > INK).astype(np.uint8)
    P, groups = _groups(lines, w, h)
    mask = np.zeros((h, w), np.uint8)
    for p in P:
        cv2.polylines(mask, [np.rint(p).astype(np.int32)], False, 1, 11)
    n, names, st, _ = cv2.connectedComponentsWithStats(dark & (1 - mask), connectivity=8)
    big = (st[:, 4] >= 8) & (np.maximum(st[:, 2], st[:, 3]) >= 5)
    big[0] = False
    ink = big[names]
    tables = tables if tables is not None else _tables(cells)
    box = [(int(c[0] * w / 1000), int(c[1] * h / 1000), int(c[2] * w / 1000), int(c[3] * h / 1000)) for c in cells]
    mid = lambda b: ((b[0] + b[2]) / 2 * w / 1000, (b[1] + b[3]) / 2 * h / 1000)
    inside = lambda q, m: q[0] <= m[0] <= q[2] and q[1] <= m[1] <= q[3]
    print_at = [mid(b) for t, b, c in words if c >= 60 and len(re.sub(r"[\W_]", "", t)) >= 2]
    printed = [any(inside(q, m) for m in print_at) for q in box]
    filled = [int(ink[q[1] + 5:q[3] - 4, q[0] + 5:q[2] - 4].sum()) >= 25 for q in box]
    empty = [not a and not b for a, b in zip(printed, filled)]
    row_high = float(np.median([q[3] - q[1] for q in box]))
    for g in groups:
        pts = np.concatenate([np.concatenate([a + np.linspace(0, 1, max(2, int(np.hypot(*(b - a)))))[:, None] * (b - a) for a, b in zip(P[i], P[i][1:])]) for i in g])
        sure = all(lines[i]["sure"] for i in g)
        at = {i: pts[(pts[:, 0] > q[0] + 2) & (pts[:, 0] < q[2] - 2) & (pts[:, 1] > q[1] + 1) & (pts[:, 1] < q[3] - 1)] for i, q in enumerate(box)}
        through = [i for i, p in at.items() if len(p) and (np.ptp(p[:, 0]) >= 0.3 * (box[i][2] - box[i][0]) or np.ptp(p[:, 1]) >= 0.4 * (box[i][3] - box[i][1]))]
        length = np.hypot(*np.ptp(pts, axis=0))
        if len(through) >= 3 and sum(filled[i] and not printed[i] for i in through) >= 0.6 * len(through):
            continue                                        # writing in nearly every cell: signatures below each other, no line
        blank = [i for i in through if not printed[i]]
        if not blank:
            touched = [i for i, p in at.items() if len(p)]
            if length < 0.15 * w or not touched:
                continue
            through = through or touched
        only = len(through) == 1
        if only and length < max(0.5 * (box[through[0]][2] - box[through[0]][0]), 0.08 * w) and np.ptp(pts[:, 1]) < 0.6 * (box[through[0]][3] - box[through[0]][1]):
            continue                                        # a short line through one word: a correction or part of a signature
        if length < 0.12 * w and any(filled[i] for i in through):
            continue
        note, mine, doubt = [], set(), set()
        for i in through:
            if filled[i] and not printed[i]:                # NA, signature, date - or an entry of its own
                said = " ".join(t for t, b, c in hand or [] if inside(box[i], mid(b)))
                (note if hand is None or not said or NOTE.search(said) or not re.search(r"\d", said) else doubt.add(i) or []).append(i)
            if not printed[i]:
                mine.add(i)
        if len(note) > 4:                                   # so much writing on one line: these are entries
            doubt |= set(note)
        for k in {tables[i] for i in through}:
            on = [i for i in through if tables[i] == k]
            p = np.concatenate([at[i] for i in on])
            slanted = np.ptp(pts[:, 0]) >= 0.25 * w                              # drawn across: its rows are struck off from side to side
            top, bottom, left, right = p[:, 1].min(), p[:, 1].max(), p[:, 0].min(), p[:, 0].max()
            same = [i for i in range(len(cells)) if tables[i] == k and empty[i] and i not in mine]
            for i in same:
                q, m = box[i], (box[i][1] + box[i][3]) / 2
                if top - 2 <= m <= bottom + 2 or any(abs(m - (box[j][1] + box[j][3]) / 2) < 0.35 * min(q[3] - q[1], box[j][3] - box[j][1]) for j in on):
                    beside = max(left - q[2], q[0] - right, 0)
                    wide = right - left
                    (mine if slanted or beside <= max(0.5 * wide, 5) else doubt).add(i)
                elif 0 <= top - q[3] <= 0.6 * row_high and q[0] < right and q[2] > left:
                    doubt.add(i)                            # the empty row directly above the start
                elif 0 <= q[1] - bottom <= 1.6 * row_high and (slanted or q[0] < right + 0.5 * (right - left) and q[2] > left - 0.5 * (right - left)):
                    doubt.add(i)                            # just below the end: the pen often stops a little early
            for i in range(len(cells)):                     # NA, signature and date beside the line
                if tables[i] == k and filled[i] and not printed[i] and i not in mine and top - 2 <= (box[i][1] + box[i][3]) / 2 <= bottom + 2:
                    q = box[i]
                    d = np.hypot(np.maximum(np.maximum(q[0] - pts[:, 0], pts[:, 0] - q[2]), 0), np.maximum(np.maximum(q[1] - pts[:, 1], pts[:, 1] - q[3]), 0)).min()
                    if d <= max(row_high, 0.04 * w):
                        said = " ".join(t for t, b, c in hand or [] if inside(q, mid(b)))
                        note.append(i)
                        (mine if NOTE.search(said) else doubt).add(i)
        for i in mine | doubt:
            if out[i] != "covered":
                out[i] = "covered" if sure and i in mine and i not in doubt else "?"
        found.append({"lines": g, "cells": sorted(mine - doubt), "note": sorted(note)})
    return out, found
