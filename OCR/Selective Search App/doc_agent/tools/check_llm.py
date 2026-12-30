"""
tools/check_llm.py - test the connection to your local LLM (vLLM).

Run:  python tools\\check_llm.py
It checks, one by one:
  1. the server answers and lists its models  (VLLM_BASE_URL, VLLM_API_KEY)
  2. VLLM_MODEL is one of those models
  3. the model returns valid JSON (JSON mode, thinking switch)
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # project folder

from openai import OpenAI      # noqa: E402

import config                  # noqa: E402
from core.llm import LLM       # noqa: E402

print(f"Server : {config.VLLM_BASE_URL or '(missing)'}")
print(f"Model  : {config.VLLM_MODEL or '(missing)'}")
print(f"API key: {'set' if config.VLLM_API_KEY else 'not set (ok if your server has none)'}\n")
if not config.VLLM_BASE_URL or not config.VLLM_MODEL:
    sys.exit("Set VLLM_BASE_URL and VLLM_MODEL in .env (use '=' not ':')")

# 1 + 2: list models
try:
    client = OpenAI(base_url=config.VLLM_BASE_URL, api_key=config.VLLM_API_KEY or "EMPTY", timeout=30)
    served = [m.id for m in client.models.list().data]
except Exception as e:
    sys.exit(f"[1] FAILED - cannot reach the server: {e.__class__.__name__}: {e}\n"
             f"    Check VLLM_BASE_URL (usually ends with /v1), network/VPN, and the API key.")
print(f"[1] OK  server answered. Models served: {served}")
if config.VLLM_MODEL not in served:
    sys.exit(f"[2] FAILED - VLLM_MODEL '{config.VLLM_MODEL}' is not in that list. "
             f"Copy one of the names above into .env exactly.")
print(f"[2] OK  model '{config.VLLM_MODEL}' is served")

# 3: JSON answer
llm = LLM(config.VLLM_BASE_URL, config.VLLM_API_KEY, config.VLLM_MODEL,
          temperature=0, max_tokens=200, timeout=config.LLM_TIMEOUT,
          json_mode=config.LLM_JSON_MODE, disable_thinking=config.LLM_DISABLE_THINKING)
t0 = time.time()
try:
    data, usage = llm.chat_json(
        "You answer with JSON only.",
        'Return exactly this JSON with the sum filled in: {"ok": true, "sum": <12+30>}',
        name="check_llm")
except Exception as e:
    sys.exit(f"[3] FAILED - model did not return usable JSON: {e.__class__.__name__}: {e}")
print(f"[3] OK  JSON answer in {time.time() - t0:.1f}s: {data}  (tokens in/out {usage['input']}/{usage['output']})")
print(f"    JSON mode used: {llm.json_mode}   thinking switched off: {llm.extra_body is not None}")
print("\nAll good - you can use ask.py and run_excel.py")
