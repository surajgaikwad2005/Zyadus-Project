"""Step 2: ONE Qwen call per page. Qwen only reads, nothing is calculated or judged here.

python -m step2_read.run "file.pdf" --pages 1-10        reads the pages and prints Qwen's answers
                                    --quiet             only the table
                                    --again             asks again although the answer is saved
Saved in output/cache/<pdf>/step2.json. The current app does not use this yet."""
import argparse
import configparser
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from step2_read import clean, images, plan as planner
from step2_read.build_prompt import CODES, prompt

ROOT = Path(__file__).resolve().parent.parent
FIELDS = {                                                   # code letter -> names of its fields (prompts/read/*.txt)
    "N": "cell value", "V": "label value", "S": "label signed date", "T": "title activity_column",
    "L": "employee_no name department date activity",
    "C": "cell label formula inputs result limit source remark",
    "K": "cell label old new method initials reason date asterisk proof", "B": "batch_no",
    "H": "row previous_completed next_started hold_time standard", "D": "which date", "P": "step lot date start end mixing",
    "R": "stage production production_date qa qa_date released released_date released_to review_sheet number",
    "Y": "stage requested issued used left_over destroyed remark remark_signed", "E": "text number",
    "W": "cell parameter value limit", "M": "equipment batch_no product start end set_minutes set_rpm", "A": "time text state",
    "F": "whole_page na signed date", "U": "kind title batch_no signed"}
FIELDS = {k: v.split() for k, v in FIELDS.items()}


def parse(answer, cells, asked=()):
    """Answer lines -> {"N": [{"cell": 4, "value": "104.278", "box": [...]}], ..., "problems": [...]}
    asked = code letters that must be answered, with "none" when nothing is there."""
    out, problems, seen, answered = {}, [], set(), set()
    for line in answer.splitlines():
        line = line.strip().strip("`")
        if not line:
            continue
        code, *values = [v.strip() for v in line.split("|")]
        names = FIELDS.get(code)
        if not names:
            problems.append(f"not a known line: {line[:80]}")
            continue
        answered.add(code)
        if values and values[0].lower() == "none" and code != "N":
            continue
        if len(values) > len(names):                         # a | too much belongs to the last field
            values = values[:len(names) - 1] + [" ".join(values[len(names) - 1:]).strip()]
        row = dict(zip(names, values + [""] * (len(names) - len(values))))
        if "cell" in row:
            row["cell"] = int(row["cell"]) if row["cell"].isdigit() else 0
            if 1 <= row["cell"] <= len(cells):
                row["box"] = cells[row["cell"] - 1]
            elif code == "N":
                problems.append(f"no such cell: {line[:80]}")
                continue
        if code == "N":
            if row["cell"] in seen:
                problems.append(f"cell {row['cell']} twice")
                continue
            seen.add(row["cell"])
        out.setdefault(code, []).append(row)
    missing = [n for n in range(1, len(cells) + 1) if n not in seen]
    if missing:
        problems.append(f"cells not answered: {missing}")
    if set(asked) - answered:
        problems.append(f"no line for: {sorted(set(asked) - answered)}")
    out["problems"] = problems
    return out


def asked(page_plan):
    return [CODES[p] for p in page_plan["parts"] if p in CODES]


OUTSIDE = """
IMPORTANT for this page: the number of a cell is NOT inside the cell. It stands in white on a small red label just LEFT of the cell.
This label is never the value. Write for every number only what is written by hand in the cell to the right of its label; nothing written: N|14|-
Answer ONLY the N lines."""


def repeated(read):
    """Qwen gave the red numbers of the cells back as their values (1 = 1, 2 = 2 ...): these values are not to be trusted."""
    rows = read.get("N", [])
    same = sum(n["value"].strip() == str(n["cell"]) for n in rows)
    return same >= 3 and same >= 0.6 * len(rows)


def with_numbers(answer, second):
    """The first answer with the N lines of the second one."""
    n_line = lambda line: line.strip().strip("`").split("|")[0].strip() == "N"
    return "\n".join([x for x in second.splitlines() if n_line(x)] + [x for x in answer.splitlines() if x.strip() and not n_line(x)])


MODEL = ["Qwen"]                                             # name of the model in use, set when the server is found


class Used:
    """Tokens of all Qwen calls since the last reset, as the Qwen server reports them (every step asks through Qwen.ask)."""
    lock, calls, tokens_in, tokens_out = threading.Lock(), 0, 0, 0

    @classmethod
    def reset(cls):
        with cls.lock:
            cls.calls = cls.tokens_in = cls.tokens_out = 0

    @classmethod
    def add(cls, usage):
        with cls.lock:
            cls.calls += 1
            cls.tokens_in += getattr(usage, "prompt_tokens", 0) or 0
            cls.tokens_out += getattr(usage, "completion_tokens", 0) or 0


TRIES = 4                                                    # rounds over all servers before a review stops


class Qwen:
    def __init__(self):
        from openai import OpenAI, OpenAIError
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(ROOT / "config.ini", encoding="utf-8")
        c = cfg["llm"]
        self.model = c["model"] if "qwen" in c["model"].lower() else "Qwen/Qwen3.6-35B-A3B-FP8"
        MODEL[0] = self.model
        urls = [u.strip() for u in c["base_urls"].split(",") if u.strip()]
        for turn, url in enumerate(urls * TRIES):
            if turn and turn % len(urls) == 0:               # a busy server can miss one check: wait, then ask all again
                time.sleep(6)
            self.client = OpenAI(base_url=url, api_key=c.get("api_key") or "EMPTY", timeout=c.getfloat("timeout_seconds"), max_retries=1)
            try:
                self.client.with_options(timeout=8, max_retries=0).models.list()
                return
            except OpenAIError:
                continue
        raise RuntimeError("The Qwen server does not answer (base_urls in config.ini)")

    def ask(self, pictures, text, max_tokens):
        content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + p}} for p in pictures]
        r = self.client.chat.completions.create(
            model=self.model, temperature=0, max_tokens=max_tokens, messages=[{"role": "user", "content": content + [{"type": "text", "text": text}]}],
            extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        Used.add(r.usage)
        return r.choices[0].message.content or "", r.choices[0].finish_reason, r.usage


class Pages:
    """Asks Qwen about single pages and saves every answer in step2.json."""

    def __init__(self, pdf, step1, cache_dir, again=False):
        self.pdf, self.step1, self.again, self.file = pdf, step1, again, Path(cache_dir) / "step2.json"
        self.saved = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self.qwen, self.lock, self.drawing = None, threading.Lock(), threading.Lock()

    def job(self, p, pl):
        """-> (answer that is already there or None, what is to be asked or None)."""
        r = self.step1[p]
        text = prompt(r, pl)
        cells = planner.written_cells(r) if pl["mode"] == "full" else []
        key = hashlib.sha1(f"{images.VERSION}|{text}|{cells}".encode()).hexdigest()[:12]
        if pl["mode"] == "skip":
            return {"page": p, "mode": "skip", "why": pl["why"], "seconds": 0, "answer": ""}, None
        old = self.saved.get(str(p), {}) if not self.again and self.saved.get(str(p), {}).get("key") == key else None
        read = parse(old["answer"], cells, asked(pl)) if old else {}
        if old and (old.get("asked_again") or not repeated(read)):
            return {**old, "read": read}, None
        return None, (p, pl, text, cells, key, old)          # an old answer that only repeats the numbers: just the second question is asked

    def one(self, job):
        p, pl, text, cells, key, old = job
        if old:
            return self.keep(p, self.second(p, pl, text, cells, {**old, "read": parse(old["answer"], cells, asked(pl))}))
        t = time.time()
        with self.drawing:                                   # PyMuPDF: one page at a time
            pics = images.pictures(str(self.pdf), self.step1[p], pl["mode"])
        t_draw = time.time() - t
        t = time.time()
        try:
            answer, end, usage = self.qwen.ask(pics, text, 6000 if pl["mode"] == "full" else 200)
        except Exception as e:                               # one failed page does not stop the others; it is not saved
            return {"page": p, "mode": pl["mode"], "why": pl["why"], "seconds": round(time.time() - t, 1), "answer": "", "error": f"{type(e).__name__}: {e}"[:200]}
        r = {"page": p, "key": key, "mode": pl["mode"], "why": pl["why"], "draw_seconds": round(t_draw, 1), "seconds": round(time.time() - t, 1),
             "pictures": len(pics), "tokens_in": usage.prompt_tokens, "tokens_out": usage.completion_tokens, "cut_off": end == "length", "asked": asked(pl), "answer": answer}
        r["read"] = parse(answer, cells, asked(pl))
        return self.keep(p, self.second(p, pl, text, cells, r) if repeated(r["read"]) else r)

    def second(self, p, pl, text, cells, r):
        """The page once more, with the numbers outside the cells. Numbers really written by hand (1, 2, 3 ...) come back the same and stay."""
        t = time.time()
        try:
            with self.drawing:
                pics = images.pictures(str(self.pdf), self.step1[p], pl["mode"], outside=True)
            answer = with_numbers(r["answer"], self.qwen.ask(pics, text + OUTSIDE, 2000)[0])
        except Exception:                                    # no answer: the first one stays, the next review asks again
            return r
        read = parse(answer, cells, asked(pl))
        if len(read.get("N", [])) < 0.8 * len(cells):
            return {**r, "asked_again": True}
        return {**r, "first_answer": r["answer"], "answer": answer, "read": read, "asked_again": True, "seconds": round(r["seconds"] + time.time() - t, 1)}

    def keep(self, p, r):
        with self.lock:
            self.saved[str(p)] = r
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps({k: {n: x for n, x in v.items() if n != "read"} for k, v in self.saved.items()}, ensure_ascii=False), encoding="utf-8")
        return r


def run(pdf, step1, cache_dir, pages=None, again=False, at_once=8, progress=print, tick=None):
    """step1 = {page: step 1 result} of the WHOLE pdf -> {page: result} of the asked pages. Saved after every page.
    tick(pages read, pages to read) is called after every page (text on the web page)."""
    plans, reader = planner.plan(step1), Pages(pdf, step1, cache_dir, again)
    todo, out = [], {}
    for p in pages or step1:
        got, job = reader.job(p, plans[p])
        if job:
            todo.append(job)
        else:
            out[p] = got
    read = lambda: sum(r["mode"] != "skip" for r in out.values())
    if tick and not pages:
        tick(read(), read() + len(todo))
    if todo:
        reader.qwen, t = Qwen(), time.time()
        progress(f"Step 2: {len(todo)} Qwen call(s), up to {at_once} at a time ...")
        with ThreadPoolExecutor(at_once) as pool:
            of = read() + len(todo)
            for r in pool.map(reader.one, todo):
                out[r["page"]] = r
                if tick and not pages:
                    tick(read(), of)
        progress(f"Step 2: done in {time.time() - t:.0f}s")
    for p, r in out.items():
        if r.get("read"):
            clean.clean(r["read"], step1[p])
    return {p: out[p] for p in sorted(out)}


class Early:
    """Step 2 starts while step 1 still works: Qwen reads the pages that are ready (config.ini, [run] overlap).

    The prompt of a page depends on the batch number of the PDF, so the first pages wait until 10 BMR pages are there and at least 3 of them
    show the same number. A page with another number waits for the end. The answers only go to step2.json: run() decides afterwards with all
    pages, takes the saved answers and asks again where the prompt came out different. A failure here is no error, run() does the page then."""
    BMR_PAGES, AGREE = 10, 3

    def __init__(self, pdf, cache_dir, at_once=8):
        self.reader, self.batch, self.jobs, self.off = Pages(pdf, {}, cache_dir), "", [], ""
        self.pool = ThreadPoolExecutor(at_once)

    def add(self, r):
        """r = step 1 result of a page that is ready."""
        if self.off:
            return
        try:
            pages = self.reader.step1
            pages[r["page"]] = r
            if self.batch:
                return self._send(r)
            bmr = [q for q in pages.values() if q["type"] in ("bmr", "bpr")]
            number = planner.main_batch({q["page"]: q for q in bmr})
            if len(bmr) >= self.BMR_PAGES and sum(q["batch_no"] == number for q in bmr) >= self.AGREE and number:
                self.reader.qwen, self.batch = Qwen(), number
                for q in list(pages.values()):
                    self._send(q)
        except Exception as e:
            self.off = f"{type(e).__name__}: {e}"[:200]

    def _send(self, r):
        if r["batch_no"] and r["batch_no"] != self.batch:
            return
        job = self.reader.job(r["page"], planner.page_plan(r, self.batch))[1]
        if job:
            self.jobs.append(self.pool.submit(self.reader.one, job))

    def count(self):
        """Pages Qwen has answered so far."""
        return sum(j.done() for j in self.jobs)

    def finish(self):
        """Waits for the pages already sent -> number of pages Qwen has read."""
        self.pool.shutdown(wait=True)
        return sum(not j.cancelled() and not j.exception() and not j.result().get("error") for j in self.jobs)

    def stop(self):
        """The review was broken off: nothing more is asked."""
        self.pool.shutdown(wait=True, cancel_futures=True)


def main():
    from step1_page import run as step1_run
    ap = argparse.ArgumentParser(description="Step 2: one Qwen call per page")
    ap.add_argument("pdf")
    ap.add_argument("--pages", help="e.g. 1-10 or 5,9,20-25")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--again", action="store_true")
    ap.add_argument("--no-second-look", action="store_true")
    a = ap.parse_args()
    cache = ROOT / "output" / "cache" / Path(a.pdf).stem.replace(" ", "_")
    step1 = step1_run.run(a.pdf, None, cache)
    pages = [n for part in (a.pages or "").split(",") if part for n in range(int(part.split("-")[0]), int(part.split("-")[-1]) + 1)]
    res = run(a.pdf, step1, cache, [p for p in pages if p in step1] or None, a.again)
    looked = {}
    if not a.no_second_look:
        from step4_confirm import second_look
        looked = second_look.run(a.pdf, step1, res, cache, a.again)
    if not a.quiet:
        for p, r in res.items():
            print(f"\n===== page {p} =====\n{r['answer'].strip() or 'no Qwen call: ' + r['why']}")
    print(f"\n{'page':>4}  {'call':<6}{'seconds':>8}{'written':>9}  problems")
    for p, r in res.items():
        bad = [r["error"]] if r.get("error") else (["answer cut off"] if r.get("cut_off") else []) + r.get("read", {}).get("problems", [])
        print(f"{p:>4}  {r['mode']:<6}{r['seconds']:>8}{r.get('tokens_out', 0):>9}  {'; '.join(bad) or r['why'] or 'none'}")
    for p, s in looked.items():
        s_cells = {int(k): v for k, v in s["cells"].items()}
        for n, c in s_cells.items():
            if len({second_look.same(v) for v in c["readings"]}) > 1 and any(ch.isdigit() for v in c["readings"] for ch in v):
                print(f"page {p}, cell {n}: read as {' / '.join(c['readings'])}  ->  {c['value'] if c['sure'] else 'CHECK BY HAND'}")
        for c in s["changes"]:
            print(f"page {p}, cell {c['cell']}: {'CORRECTION' if c['sure'] else 'maybe a correction, CHECK BY HAND:'} {c['old']} -> {c['new']}{'' if c['new_sure'] else ' (new value: check by hand)'}, "
                  + (f"note: {c['reason']}, signed, {c['date']}{' (check by hand)' if c['note_by_hand'] else ''}" if c["signed"] == "y" else "NO SIGNED NOTE FOUND"))
        if s.get("error"):
            print(f"page {p}: second look failed: {s['error']}")


if __name__ == "__main__":
    main()
