"""Langfuse tracing (optional): one review = one row in the company Langfuse project.

config.ini [run] langfuse = off | metadata | full
    off             - nothing is sent (default)
    metadata / full - file name, pages, model, time, number of errors and the token total of the review.
                      No page images, no page text, no single Qwen calls.
Keys come from .env (never from the code): LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST.
Tracing never stops a review: any Langfuse error only prints a warning.
"""
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent
_name = "bmr-review"   # trace name of the running review: set on the review span AND on every call under it
_client = None
_mode = "off"
_run = None            # root span of the running review
_ctx = None            # {"trace_id", "parent_span_id"}: every generation (from any thread) goes under the review


def _load_env():
    env = BASE / ".env"
    for line in (env.read_text(encoding="utf-8").splitlines() if env.exists() else []):
        k, sep, v = line.partition("=")
        if sep and k.strip() and not k.strip().startswith("#"):
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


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


def _send_total(tokens):
    """One entry inside the review with the sum of all its AI calls: Langfuse fills its Tokens column from it. No text, no page."""
    gen = _client.start_observation(trace_context=_ctx, name="qwen-total", as_type="generation", model=tokens["model"],
                                    metadata={"calls": tokens["calls"], "note": "sum of all Qwen calls of this review; saved pages are not asked again"},
                                    usage_details={"input": tokens["input"], "output": tokens["output"]})
    _trace_name(gen)
    gen.end()


def end_run(output=None, error=None, tokens=None):
    """At the end of a review (also on an error): close the trace and send everything."""
    global _run, _ctx
    if _run is None:
        return
    if tokens:
        try:
            _send_total(tokens)
        except Exception as e:
            print(f"  ! Langfuse tokens not sent: {e}")
    try:
        _run.update(output=output, level="ERROR" if error else None, status_message=str(error)[:500] if error else None)
        _run.set_trace_io(output=output if output is not None else {"error": str(error)[:500]})
        _run.end()
        _client.flush()
    except Exception as e:
        print(f"  ! Langfuse: {e}")
    _run = _ctx = None
