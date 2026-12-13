"""Langfuse tracing (optional) - every Claude call of a review is recorded in the company Langfuse project.

config.ini [run] langfuse = off | metadata | full
    off      - nothing is sent (default)
    metadata - prompt name, page, model, tokens, time, retries, errors - NO page images and NO page text
    full     - also the prompt text and Claude's answer (page images are never sent)
Keys come from .env (never from the code): LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST.

One review = one trace ('bmr-review'); each Claude call = one generation under it. Tracing never stops a review:
any Langfuse error only prints a warning.
"""
import os
import sys
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent
# the anthropic SDK traces its own calls to the global OpenTelemetry provider (the Langfuse one): each call would
# become a loose 'anthropic.messages.create' trace. Every client made after this import has that switched off.
os.environ.setdefault("ANTHROPIC_OPEN_TELEMETRY", "false")
_lock = threading.Lock()
_name = "bmr-review"   # trace name of the running review: set on the review span AND on every call under it
_client = None
_mode = "off"
_run = None            # root span of the running review
_ctx = None            # {"trace_id", "parent_span_id"}: every generation (from any thread) goes under the review
_prompts = None        # [(start of prompt text, prompt file name)]


def _load_env():
    env = BASE / ".env"
    for line in (env.read_text(encoding="utf-8").splitlines() if env.exists() else []):
        k, sep, v = line.partition("=")
        if sep and k.strip() and not k.strip().startswith("#"):
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _prompt_name(text):
    """Which prompts/*.txt this request uses (matched on the start of the text) -> 'blank_check' etc."""
    global _prompts
    if _prompts is None:
        _prompts = []
        for f in (BASE / "prompts").glob("*.txt"):
            if "_old" in f.stem or "_before" in f.stem:
                continue
            head = " ".join(f.read_text(encoding="utf-8", errors="ignore").split())[:80]
            if head:
                _prompts.append((head, f.stem))
    t = " ".join(str(text or "").split())
    return next((name for head, name in _prompts if head and head in t[:4000]), "claude-call")


def _page():
    """Page number of the call, taken from the caller (page_no / page / rec / finding) - pages run in parallel
    threads, so it cannot be passed through one global."""
    try:
        f = sys._getframe(2)
        for _ in range(8):
            if f is None:
                break
            v = f.f_locals
            for key in ("page_no", "page"):
                if isinstance(v.get(key), int):
                    return v[key]
            for key in ("rec", "f"):
                d = v.get(key)
                if isinstance(d, dict):
                    p = d.get("page_no", d.get("page"))
                    if isinstance(p, int) or (isinstance(p, str) and p.isdigit()):
                        return int(p)
            f = f.f_back
    except Exception:
        pass
    return None


def start_run(cfg, file_name, pages, total):
    """At the start of a review: connect (once) and open the review's trace."""
    global _client, _mode, _run, _ctx
    _mode = cfg.get("run", "langfuse", fallback="off").strip().lower()
    _run = _ctx = None
    if _mode not in ("metadata", "full"):
        _mode = "off"
        return
    try:
        if _client is None:
            _load_env()
            if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
                print("  ! Langfuse: LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY missing in .env - tracing off")
                _mode = "off"
                return
            from langfuse import Langfuse
            _client = Langfuse(public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
                               secret_key=os.environ["LANGFUSE_SECRET_KEY"],
                               host=os.environ.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_BASE_URL"))
        global _name
        _name = f"bmr-review - {Path(file_name).stem}"
        _run = _client.start_observation(name="bmr-review", as_type="span",
                                         input={"file": file_name, "pages": pages, "total_pages": total},
                                         metadata={"model": cfg.get("llm", "model", fallback=""), "mode": _mode})
        _trace_name(_run)
        _run.set_trace_io(input={"file": file_name, "pages": pages, "total_pages": total})
        _ctx = {"trace_id": _run.trace_id, "parent_span_id": _run.id}
    except Exception as e:
        print(f"  ! Langfuse not used: {e}")
        _mode, _run, _ctx = "off", None, None


def _trace_name(obs):
    """One name for the whole review trace. The review span reaches Langfuse only when it ends, so the calls (sent
    as they finish) must carry the trace name too - else the trace is named after its first call ('claude-call')."""
    try:
        from langfuse import LangfuseOtelSpanAttributes as A
        obs._otel_span.set_attribute(A.TRACE_NAME, _name)
    except Exception:
        pass


def end_run(output=None, error=None):
    """At the end of a review (also on an error): close the trace and send everything."""
    global _run, _ctx
    if _run is None:
        return
    try:
        _run.update(output=output, level="ERROR" if error else None, status_message=str(error)[:500] if error else None)
        _run.set_trace_io(output=output if output is not None else {"error": str(error)[:500]})
        _run.end()
        _client.flush()
    except Exception as e:
        print(f"  ! Langfuse: {e}")
    _run = _ctx = None


class Call:
    """One Claude request: `with tracing.Call(model, text, n_images, max_tokens) as call: ... call.done(resp)`."""

    def __init__(self, model, text, n_images, max_tokens):
        self.gen = None
        if _ctx is None:
            return
        try:
            meta = {"page": _page(), "images": n_images, "max_tokens": max_tokens}
            self.gen = _client.start_observation(
                trace_context=_ctx, name=_prompt_name(text), as_type="generation", model=model, metadata=meta,
                input=str(text) if _mode == "full" else None)
            _trace_name(self.gen)
        except Exception:
            self.gen = None

    def __enter__(self):
        return self

    def retry(self, reason):
        if self.gen:
            try:
                self.gen.update(level="WARNING", status_message=f"retry: {reason}"[:500])
            except Exception:
                pass

    def done(self, answer=None, usage=None, stop=None, error=None):
        if not self.gen:
            return
        try:
            details = {}
            if usage is not None:
                details = {"input": getattr(usage, "input_tokens", 0) or 0,
                           "output": getattr(usage, "output_tokens", 0) or 0}
            self.gen.update(output=(answer if _mode == "full" else None), usage_details=details or None,
                            metadata={"stop_reason": stop},
                            level="ERROR" if error else ("WARNING" if stop in ("max_tokens", "refusal") else None),
                            status_message=str(error)[:500] if error else None)
            self.gen.end()
        except Exception:
            pass
        self.gen = None

    def __exit__(self, exc_type, exc, tb):
        if exc is not None:
            self.done(error=exc)
        elif self.gen:
            self.done()
        return False
