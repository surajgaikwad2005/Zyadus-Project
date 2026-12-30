"""
core/tracing.py - optional Langfuse tracing for every step.

What we trace: step names, timings, counts, Azure pages used, (later) LLM
tokens and cost. What we DON'T send by default: document content (BMR text,
values) - only metadata we choose. Set capture_content = true in config.ini
only if your Langfuse is approved for GxP data.

If Langfuse keys are missing or tracing is disabled, every function here does
nothing, so the agent runs exactly the same without Langfuse.
"""
import functools
import os
from contextlib import contextmanager

_client = None            # the Langfuse client, or None when tracing is off


def init_tracing(enabled=True):
    """Call once at the start of a script (after config.py loaded .env)."""
    global _client
    if not enabled:
        print("[tracing] disabled in config.ini")
        return False
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        print("[tracing] Langfuse keys not found in .env - running without tracing")
        return False
    try:
        from langfuse import get_client          # pip install langfuse
        client = get_client()                    # reads LANGFUSE_* from the environment
        if not client.auth_check():
            print("[tracing] Langfuse keys rejected - running without tracing")
            return False
    except Exception as e:                       # never let tracing break the agent
        print(f"[tracing] Langfuse not reachable ({e.__class__.__name__}) - running without tracing")
        return False
    _client = client
    print(f"[tracing] Langfuse ON -> {os.getenv('LANGFUSE_BASE_URL') or os.getenv('LANGFUSE_HOST') or 'cloud.langfuse.com'}")
    return True


@contextmanager
def trace_run(name, session_id=None, tags=None, metadata=None):
    """One trace per script run. session_id groups all steps of one document."""
    if _client is None:
        yield
        return
    from langfuse import propagate_attributes
    meta = {k: str(v) for k, v in (metadata or {}).items()}
    try:
        with _client.start_as_current_observation(name=name, as_type="chain"):
            with propagate_attributes(trace_name=name, session_id=session_id,
                                      tags=tags, metadata=meta):
                yield
    finally:
        _client.flush()                          # short scripts must flush before exit


def traced(name, as_type="span"):
    """Decorator: record a function call as a span (inputs/outputs NOT captured)."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if _client is None:
                return fn(*args, **kwargs)
            with _client.start_as_current_observation(name=name, as_type=as_type):
                return fn(*args, **kwargs)
        return wrapper
    return decorator


def note(metadata=None, output=None, level=None, status_message=None):
    """Add metadata/output to the CURRENT span (no-op when tracing is off)."""
    if _client is None:
        return
    _client.update_current_span(metadata=metadata, output=output,
                                level=level, status_message=status_message)


@contextmanager
def generation(name, model, input=None, model_parameters=None):
    """
    Record one LLM call as a Langfuse 'generation' (shows tokens per call).
    Yields an object with .update(...) - or None when tracing is off.
    """
    if _client is None:
        yield None
        return
    with _client.start_as_current_observation(
            name=name, as_type="generation", model=model, input=input,
            model_parameters=model_parameters) as gen:
        yield gen
