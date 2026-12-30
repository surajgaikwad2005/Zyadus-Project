"""
config.py - loads config.ini (settings) and .env (secret keys).

You edit config.ini; this file only reads it and exposes the values as
simple Python names (config.CACHE_DIR, config.ANSWER_TOP_K, ...).
"""
import configparser
import os
from pathlib import Path

from dotenv import load_dotenv          # pip install python-dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")          # secret keys

# inline_comment_prefixes: "value  ; note" or "value  # note" -> the note is ignored
_ini = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";", "#"))
if not _ini.read(BASE_DIR / "config.ini", encoding="utf-8"):
    raise FileNotFoundError(f"config.ini not found in {BASE_DIR}")


def _list(section, key):
    """'a, b, c' -> ['a', 'b', 'c'] (empty items dropped)."""
    return [x.strip() for x in _ini.get(section, key, fallback="").split(",") if x.strip()]


def _text_or_none(section, key):
    value = _ini.get(section, key, fallback="").strip()
    return value or None


# ---- folders -----------------------------------------------------
DATA_DIR = BASE_DIR / _ini.get("paths", "data_dir", fallback="data")
CACHE_DIR = BASE_DIR / _ini.get("paths", "cache_dir", fallback="cache")
OUTPUT_DIR = BASE_DIR / _ini.get("paths", "output_dir", fallback="output")

# ---- parameter Excel layout -------------------------------------
EXCEL_SHEET = _text_or_none("excel", "sheet")
CALCULATED_MARKERS = [m.lower() for m in _list("excel", "calculated_markers")]
EXCEL_COLUMNS = {key: [w.lower() for w in _list("excel.columns", key)]
                 for key in _ini["excel.columns"]}

# ---- Azure Document Intelligence ---------------------------------
AZURE_DI_ENDPOINT = os.getenv("AZURE_DI_ENDPOINT", "")
AZURE_DI_KEY = os.getenv("AZURE_DI_KEY", "")
AZURE_DI_MODEL = _ini.get("azure_di", "model", fallback="prebuilt-layout")
AZURE_DI_PAGES = _text_or_none("azure_di", "pages")
AZURE_DI_FEATURES = _list("azure_di", "features")
AZURE_DI_CHUNK_PAGES = _ini.getint("azure_di", "chunk_pages", fallback=5)
AZURE_DI_LOCALE = (_text_or_none("azure_di", "locale") or "").strip()
AZURE_DI_PARALLEL = max(1, _ini.getint("azure_di", "parallel", fallback=4))

# ---- cost tracking (core/cost.py) - prices in USD ------------------
COST_AZURE_READ = _ini.getfloat("costs", "azure_read_per_1000_pages", fallback=1.5)
COST_AZURE_PREBUILT = _ini.getfloat("costs", "azure_prebuilt_per_1000_pages", fallback=10.0)
COST_AZURE_ADDON = _ini.getfloat("costs", "azure_addon_per_1000_pages", fallback=6.0)
COST_AZURE_QUERY_FIELDS = _ini.getfloat("costs", "azure_query_fields_per_1000_pages", fallback=10.0)
COST_LLM_INPUT_PER_1M = _ini.getfloat("costs", "llm_input_per_1m_tokens", fallback=0.0)
COST_LLM_OUTPUT_PER_1M = _ini.getfloat("costs", "llm_output_per_1m_tokens", fallback=0.0)

# ---- document map --------------------------------------------------
MAP_STRIP_BAND = _ini.getfloat("doc_map", "strip_band", fallback=0.12)
MAP_MIN_VOTE_SHARE = _ini.getfloat("doc_map", "min_vote_share", fallback=0.10)
MAP_HEADER_SIMILARITY = _ini.getfloat("doc_map", "header_similarity", fallback=0.4)

# ---- search ----------------------------------------------------------
SEARCH_ABBREVIATIONS = dict(pair.split(":", 1) for pair in _list("search", "abbreviations") if ":" in pair)
SEARCH_BOILERPLATE_SHARE = _ini.getfloat("search", "boilerplate_share", fallback=0.2)

# ---- reference search (search.py) -----------------------------------
REF_MIN_SCORE = _ini.getfloat("refsearch", "min_score", fallback=0.25)
REF_STRONG_SCORE = _ini.getfloat("refsearch", "strong_score", fallback=0.6)
REF_MAX_VALUES = _ini.getint("refsearch", "max_values", fallback=3)
SEARCH_SYNONYMS = ({k: [x.strip() for x in v.split(",") if x.strip()] for k, v in _ini["synonyms"].items()}
                   if _ini.has_section("synonyms") else {})

# ---- extract all values (extract.py) --------------------------------
EXTRACT_EXPAND = _ini.getboolean("extract", "expand", fallback=True)
EXTRACT_MIN_SCORE = _ini.getfloat("extract", "min_score", fallback=0.25)
EXTRACT_KEY_SHARE = _ini.getfloat("extract", "key_share", fallback=0.03)
EXTRACT_SEM_MIN = _ini.getfloat("extract", "sem_min", fallback=0.45)
EXTRACT_SEM_TOP = _ini.getint("extract", "sem_top", fallback=50)
EXTRACT_NEIGHBOR_ROWS = _ini.getint("extract", "neighbor_rows", fallback=2)
EXTRACT_RERANK_MIN = _ini.getfloat("extract", "rerank_min", fallback=0.05)
EXTRACT_KEEP_KEYWORD = _ini.getfloat("extract", "keep_keyword", fallback=0.6)
EXTRACT_MIN_KEEP = _ini.getint("extract", "min_keep", fallback=5)
EXTRACT_SOURCES_PER_CALL = _ini.getint("extract", "sources_per_call", fallback=15)

# ---- meaning search + filter models (addresses in .env) ----------------
EMBED_BACKEND = _ini.get("embeddings", "backend", fallback="none").strip().lower()
EMBED_BASE_URL = os.getenv("EMBED_BASE_URL", "")
EMBED_API_KEY = os.getenv("EMBED_API_KEY", "")
EMBED_MODEL = (os.getenv("EMBED_MODEL", "") if EMBED_BACKEND == "api"
               else _ini.get("embeddings", "local_model", fallback="BAAI/bge-m3"))
RERANK_BACKEND = _ini.get("reranker", "backend", fallback="none").strip().lower()
RERANK_BASE_URL = os.getenv("RERANK_BASE_URL", "")
RERANK_API_KEY = os.getenv("RERANK_API_KEY", "")
RERANK_MODEL = (os.getenv("RERANK_MODEL", "") if RERANK_BACKEND == "api"
                else _ini.get("reranker", "local_model", fallback="BAAI/bge-reranker-v2-m3"))

# ---- answer engine -----------------------------------------------------
ANSWER_TOP_K = _ini.getint("answer", "top_k", fallback=10)
ANSWER_NEIGHBOR_ROWS = _ini.getint("answer", "neighbor_rows", fallback=1)
ANSWER_BATCH_SIZE = _ini.getint("answer", "batch_size", fallback=4)
ANSWER_MIN_CONFIDENCE = _ini.getfloat("answer", "min_confidence", fallback=0.80)
ANSWER_MIN_CONFIDENCE_PRINTED = _ini.getfloat("answer", "min_confidence_printed", fallback=0.0)
# (handwritten, printed): a value read with less OCR confidence than this goes to review
ANSWER_REVIEW_BELOW = (ANSWER_MIN_CONFIDENCE, ANSWER_MIN_CONFIDENCE_PRINTED)

# ---- overwrite / strike-through check of handwritten values (OC-05) ----
INTEGRITY_CHECK = _ini.getboolean("integrity", "check", fallback=True)
INTEGRITY_BATCH = _ini.getint("integrity", "batch", fallback=6)
_ic = _ini.get("integrity", "min_confidence", fallback="medium").strip().lower()
INTEGRITY_MIN_CONFIDENCE = _ic if _ic in ("high", "medium", "low") else "medium"

# ---- local LLM via vLLM - connection values from .env -----------------
VLLM_BASE_URL = os.getenv("VLLM_BASE_URL", "")
VLLM_API_KEY = os.getenv("VLLM_API_KEY", "")          # empty is fine if your vLLM has no key
VLLM_MODEL = os.getenv("VLLM_MODEL", "")
LLM_TEMPERATURE = _ini.getfloat("llm", "temperature", fallback=0)
LLM_MAX_TOKENS = _ini.getint("llm", "max_tokens", fallback=4000)
LLM_TIMEOUT = _ini.getint("llm", "timeout", fallback=180)
LLM_JSON_MODE = _ini.getboolean("llm", "json_mode", fallback=True)
LLM_DISABLE_THINKING = _ini.getboolean("llm", "disable_thinking", fallback=True)

# ---- tracing (Langfuse keys come from .env) ------------------------
TRACING_ENABLED = _ini.getboolean("tracing", "enabled", fallback=True)
TRACE_CAPTURE_CONTENT = _ini.getboolean("tracing", "capture_content", fallback=False)
TRACE_SESSION = _ini.get("tracing", "session_name", fallback="doc_agent")


if __name__ == "__main__":
    # python config.py  -> prints what was loaded, handy for checking (secrets hidden)
    for name, value in sorted(globals().items()):
        if name.isupper():
            if name in ("AZURE_DI_KEY", "VLLM_API_KEY", "EMBED_API_KEY", "RERANK_API_KEY"):
                value = "***set***" if value else "(missing)"
            print(f"{name:24} = {value}")
    for env in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
        print(f"{env:24} = {'***set***' if os.getenv(env) else '(missing)'}")
