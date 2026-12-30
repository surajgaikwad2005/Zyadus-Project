"""
core/semantic.py - search by MEANING, with small local models (no per-call cost).

  EMBEDDINGS  turn every text of the document into a vector once (saved in the cache);
              a question is turned into a vector too, and texts whose vector points the
              same way are "about the same thing" - even with different words:
              "net weight" ~ "Qty dispensed (Net)",  "start date" ~ "commencement on".
              Model e.g. BAAI/bge-m3 (multilingual, ~2 GB).
  RERANKER    reads (question, text) pairs and scores how well the text answers the
              question (0..1). Much sharper than embeddings, used to FILTER the candidate
              places so only the relevant ones go to the LLM.
              Model e.g. BAAI/bge-reranker-v2-m3 (~2 GB).

Each can run in one of two ways (config.ini [embeddings] / [reranker] backend):
  api    an OpenAI-compatible server, e.g. vLLM on your GPU server:
            vllm serve BAAI/bge-m3 --port 8001                 (embeddings)
            vllm serve BAAI/bge-reranker-v2-m3 --port 8002     (reranker)
         addresses in .env: EMBED_BASE_URL / EMBED_MODEL, RERANK_BASE_URL / RERANK_MODEL
  local  on this computer with sentence-transformers (pip install sentence-transformers)
  none   switched off (embeddings: keyword search only; reranker: no filtering)
"""
import json
import re
from pathlib import Path

import httpx
import numpy as np

from core.index import hit_line
from core.tracing import note, traced


def record_text(rec, width=400):
    """The text of a record as the models see it: section + 'header=value' cells."""
    return re.sub(r"^p\.\d+\s*[\w.]*\s*", "", hit_line(rec, width)).lstrip(": ")


# ------------------------------------------------------------------ embeddings
class Embedder:
    def __init__(self, backend, model, base_url=None, api_key=None, batch=64, timeout=120):
        self.backend, self.model, self.batch = backend, model, batch
        if backend == "api":
            if not base_url or not model:
                raise ValueError("EMBED_BASE_URL / EMBED_MODEL missing in .env")
            from openai import OpenAI
            self.client = OpenAI(base_url=base_url, api_key=api_key or "EMPTY", timeout=timeout)
        elif backend == "local":
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as e:
                raise ImportError("pip install sentence-transformers  (or use backend = api)") from e
            self.st = SentenceTransformer(model)
        else:
            raise ValueError(f"unknown embeddings backend: {backend}")

    def embed(self, texts):
        """list of texts -> float32 array (n, dim), each row length 1 (cosine = dot product)."""
        out = []
        for i in range(0, len(texts), self.batch):
            part = [t[:2000] or " " for t in texts[i:i + self.batch]]
            if self.backend == "api":
                resp = self.client.embeddings.create(model=self.model, input=part)
                out += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
            else:
                out += self.st.encode(part, normalize_embeddings=True).tolist()
        v = np.asarray(out, dtype=np.float32)
        n = np.linalg.norm(v, axis=1, keepdims=True)
        return v / np.maximum(n, 1e-9)


class VectorIndex:
    """Vectors of all searchable records of one document, saved in its cache folder."""

    def __init__(self, records, embedder, cache_dir, log=print):
        self.embedder = embedder
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", embedder.model)
        vec_path = Path(cache_dir) / f"vectors_{safe}.npy"
        ids_path = Path(cache_dir) / f"vectors_{safe}.json"
        wanted = [r["id"] for r in records
                  if not r.get("in_table") and not r.get("mark") and r["text"].strip()]
        if vec_path.exists() and ids_path.exists() and json.loads(ids_path.read_text()) == wanted:
            self.vectors = np.load(vec_path)
        else:
            log(f"Embedding {len(wanted)} texts of the document with {embedder.model} (once) ...")
            self.vectors = embedder.embed([record_text(records[i]) for i in wanted])
            np.save(vec_path, self.vectors)
            ids_path.write_text(json.dumps(wanted))
        self.ids = wanted

    @traced("semantic_search", as_type="retriever")
    def search(self, queries, min_sim=0.45, top=50):
        """{record id: best similarity} for records similar to ANY of the queries."""
        q = self.embedder.embed(queries)
        sims = q @ self.vectors.T                          # (n_queries, n_records)
        found = {}
        for row in sims:
            order = np.argsort(-row)[:top]
            for j in order:
                if row[j] < min_sim:
                    break
                rid = self.ids[j]
                found[rid] = max(found.get(rid, 0.0), float(row[j]))
        note(metadata={"queries": len(queries), "found": len(found)})
        return found


# ------------------------------------------------------------------ reranker
class Reranker:
    def __init__(self, backend, model, base_url=None, api_key=None, batch=64, timeout=120):
        self.backend, self.model, self.batch = backend, model, batch
        if backend == "api":
            if not base_url or not model:
                raise ValueError("RERANK_BASE_URL / RERANK_MODEL missing in .env")
            self.url = base_url.rstrip("/") + "/rerank"
            self.http = httpx.Client(timeout=timeout,
                                     headers={"Authorization": f"Bearer {api_key or 'EMPTY'}"})
        elif backend == "local":
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as e:
                raise ImportError("pip install sentence-transformers  (or use backend = api)") from e
            self.ce = CrossEncoder(model)
        else:
            raise ValueError(f"unknown reranker backend: {backend}")

    @traced("rerank", as_type="tool")
    def score(self, query, texts):
        """Relevance 0..1 of each text for the query (same order as texts)."""
        scores = []
        for i in range(0, len(texts), self.batch):
            part = [t[:2000] or " " for t in texts[i:i + self.batch]]
            if self.backend == "api":
                r = self.http.post(self.url, json={"model": self.model, "query": query,
                                                   "documents": part, "top_n": len(part)})
                r.raise_for_status()
                got = {x["index"]: x["relevance_score"] for x in r.json()["results"]}
                scores += [float(got.get(k, 0.0)) for k in range(len(part))]
            else:
                raw = self.ce.predict([(query, t) for t in part])
                scores += [float(1 / (1 + np.exp(-x))) if (x < 0 or x > 1) else float(x) for x in raw]
        note(metadata={"texts": len(texts)})
        return scores


def make_embedder(cfg):
    if cfg.EMBED_BACKEND in ("", "none"):
        return None
    return Embedder(cfg.EMBED_BACKEND, cfg.EMBED_MODEL, cfg.EMBED_BASE_URL, cfg.EMBED_API_KEY)


def make_reranker(cfg):
    if cfg.RERANK_BACKEND in ("", "none"):
        return None
    return Reranker(cfg.RERANK_BACKEND, cfg.RERANK_MODEL, cfg.RERANK_BASE_URL, cfg.RERANK_API_KEY)
