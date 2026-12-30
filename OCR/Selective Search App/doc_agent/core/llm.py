"""
core/llm.py - talk to your local LLM (vLLM, OpenAI-compatible API).

The agent only ever asks the LLM for JSON. This client:
  * asks the server for JSON output (falls back if the server can't),
  * strips <think>...</think> blocks some reasoning models add,
  * retries once if the answer isn't valid JSON,
  * records every call (tokens, time) in Langfuse - text only if
    capture_content = true in config.ini.
"""
import json
import re
import time

from openai import BadRequestError, OpenAI      # pip install openai

from core.tracing import generation


class LLMError(RuntimeError):
    pass


def parse_json(text):
    """Get the JSON object out of a model answer (tolerates extra text around it)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


class LLM:
    def __init__(self, base_url, api_key, model, temperature=0.0, max_tokens=4000,
                 timeout=180, json_mode=True, capture_content=False, disable_thinking=True):
        if not base_url or not model:
            raise LLMError("VLLM_BASE_URL / VLLM_MODEL missing - check your .env file")
        self.client = OpenAI(base_url=base_url, api_key=api_key or "EMPTY", timeout=timeout)
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.json_mode = json_mode
        self.capture = capture_content
        # vLLM passes chat_template_kwargs to the model's chat template;
        # Qwen3 understands enable_thinking=False, other models ignore it.
        self.extra_body = ({"chat_template_kwargs": {"enable_thinking": False}}
                           if disable_thinking else None)
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}

    def _call(self, messages):
        kwargs = dict(model=self.model, messages=messages,
                      temperature=self.temperature, max_tokens=self.max_tokens)
        if self.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.extra_body:
            kwargs["extra_body"] = self.extra_body
        try:
            return self.client.chat.completions.create(**kwargs)
        except BadRequestError:
            # Server refused an option: drop the optional extras one by one and retry.
            if self.extra_body:
                self.extra_body = None
                kwargs.pop("extra_body", None)
            elif self.json_mode:
                self.json_mode = False
                kwargs.pop("response_format", None)
            else:
                raise
            return self._call(messages)

    def chat_json(self, system, user, name="llm.call"):
        """Send one request, return (parsed JSON, usage dict)."""
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]
        trace_input = messages if self.capture else {"prompt_chars": len(system) + len(user)}
        with generation(name, self.model, input=trace_input,
                        model_parameters={"temperature": self.temperature,
                                          "max_tokens": self.max_tokens}) as gen:
            t0 = time.time()
            resp = self._call(messages)
            text = resp.choices[0].message.content or ""
            try:
                data = parse_json(text)
            except (json.JSONDecodeError, ValueError):
                # one retry, telling the model exactly what went wrong
                messages += [{"role": "assistant", "content": text[:2000]},
                             {"role": "user", "content": "That was not valid JSON. "
                              "Reply again with ONLY the JSON object, nothing else."}]
                resp2 = self._call(messages)
                text = resp2.choices[0].message.content or ""
                data = parse_json(text)                       # raises if still bad
                resp.usage.prompt_tokens += resp2.usage.prompt_tokens
                resp.usage.completion_tokens += resp2.usage.completion_tokens

            usage = {"input": resp.usage.prompt_tokens, "output": resp.usage.completion_tokens}
            self.usage["calls"] += 1
            self.usage["input_tokens"] += usage["input"]
            self.usage["output_tokens"] += usage["output"]
            if gen is not None:
                gen.update(output=text if self.capture else {"answer_chars": len(text)},
                           usage_details=usage,
                           metadata={"seconds": round(time.time() - t0, 1)})
        return data, usage


def make_llm(cfg):
    """LLM from config, or None if VLLM_BASE_URL / VLLM_MODEL are not set."""
    if not (cfg.VLLM_BASE_URL and cfg.VLLM_MODEL):
        return None
    return LLM(cfg.VLLM_BASE_URL, cfg.VLLM_API_KEY, cfg.VLLM_MODEL,
               temperature=cfg.LLM_TEMPERATURE, max_tokens=cfg.LLM_MAX_TOKENS,
               timeout=cfg.LLM_TIMEOUT, json_mode=cfg.LLM_JSON_MODE,
               capture_content=cfg.TRACE_CAPTURE_CONTENT,
               disable_thinking=cfg.LLM_DISABLE_THINKING)
