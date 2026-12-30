"""
tools/check_models.py - check the meaning-search and filter models before using them.

Run:  python tools\\check_models.py
Uses config.ini [embeddings] / [reranker] backend and the addresses in .env.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config                                          # noqa: E402
from core.semantic import make_embedder, make_reranker  # noqa: E402

QUERY = "sucrose net weight"
TEXTS = ["Name of Ingredient=Sucrose | Qty Dispensed (Net Wt.)=12.540",
         "Name of Ingredient=Sucrose | Gross Wt.=13.100",
         "Batch No. : ZE40012",
         "Start Time (Hour)=09:27"]

print(f"Embeddings: backend={config.EMBED_BACKEND} model={config.EMBED_MODEL}")
emb = make_embedder(config)
if emb:
    t = time.time()
    v = emb.embed([QUERY] + TEXTS)
    print(f"  OK - vector size {v.shape[1]}, {time.time() - t:.1f}s")
    for text, sim in zip(TEXTS, v[1:] @ v[0]):
        print(f"  similarity {sim:.2f}  {text}")
else:
    print("  off")

print(f"\nReranker: backend={config.RERANK_BACKEND} model={config.RERANK_MODEL}")
rr = make_reranker(config)
if rr:
    t = time.time()
    scores = rr.score(QUERY, TEXTS)
    print(f"  OK - {time.time() - t:.1f}s")
    for text, sc in zip(TEXTS, scores):
        print(f"  score {sc:.3f}  {text}")
else:
    print("  off")
print("\nExpected: the 'Net Wt.' sucrose text on top; batch number and start time low.")
