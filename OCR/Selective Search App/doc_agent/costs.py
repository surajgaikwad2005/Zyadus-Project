"""
costs.py - what Azure Document Intelligence and the LLM have cost so far (cache/costs.jsonl).

Run:
  python costs.py                     everything
  python costs.py --since 2026-12-01  from a date
  python costs.py --cache             PDFs already read by Azure (a re-upload of these is free on Azure)
Prices: config.ini [costs]. Compare with the Azure portal: resource -> Metrics -> "Processed Pages".
"""
import argparse

import config
from core.cost import summary
from core.doc_cache import list_cached

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Cost ledger summary")
    ap.add_argument("--since", help="YYYY-MM-DD")
    ap.add_argument("--cache", action="store_true", help="list cached PDFs")
    args = ap.parse_args()

    if args.cache:
        for d in list_cached(config.CACHE_DIR):
            print(f"{'ready  ' if d['azure_done'] else 'partial'}  {d['size_mb']:>7} MB  {d['folder']:40}  {d['file']}")
        raise SystemExit

    s = summary(config, args.since)
    t = s["total"]
    print(f"Azure DI : {t['azure_pages']:>7} pages   ${t['azure_usd']:.2f}")
    print(f"LLM      : {t['llm_calls']:>7} calls   {t['llm_input_tokens'] + t['llm_output_tokens']:,} tokens   "
          f"${t['llm_usd']:.2f}   ({t['runs']} searches)")
    print(f"Total    : ${t['total_usd']:.2f}" + (f"   since {args.since}" if args.since else ""))
    if s["documents"]:
        print("\nPer document (latest first):")
        for d in s["documents"]:
            print(f"  {d['file'] or d['doc']:55.55}  Azure {d['azure_pages']:>5} p ${d['azure_usd']:>7.2f}"
                  f"   LLM ${d['llm_usd']:>6.2f}   {d['runs']} search(es)   last {d['last']}")
