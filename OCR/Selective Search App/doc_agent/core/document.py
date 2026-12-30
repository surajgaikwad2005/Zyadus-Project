"""
core/document.py - one PDF and everything the agent knows about it.

Each PDF gets its OWN cache folder:  cache/<pdf name>/   (found by content, core/doc_cache.py)
    source.json      SHA-256 of the PDF this folder belongs to
    chunks/          small PDFs sent to Azure
    di_chunks/       Azure's answer per chunk (never paid for twice)
    di_result.json   Azure's merged answer for the whole PDF
    doc_map.json     document map (segments, sections)
    index.json       search index (table rows + lines + key-value pairs)
    vectors_*.npy    meaning (embedding) vectors of the index texts

ingest() builds what is missing; later commands only load the cache.
"""
import json
import re
from pathlib import Path

from core import cost
from core.doc_cache import find_or_create, safe_name   # noqa: F401  (safe_name re-exported)
from core.doc_map import build_map
from core.index import Searcher, build_index, load_index, save_index
from core.reader_azure import analyze_document, load_result, save_result


class Document:
    def __init__(self, pdf_path, cfg, cache_dir=None, sha256=None):
        self.pdf = Path(pdf_path).resolve()
        self.cfg = cfg
        # the cache folder is found by the PDF's CONTENT (SHA-256): a renamed copy or a re-upload of
        # the same scan reuses Azure's answer (core/doc_cache.py)
        if cache_dir:
            self.dir, self.sha256 = Path(cache_dir), sha256
        else:
            if not self.pdf.exists():
                raise FileNotFoundError(f"PDF not found: {self.pdf}")
            self.dir, self.sha256, _ = find_or_create(self.pdf, cfg.CACHE_DIR)
        self.azure_pages_sent = 0              # pages Azure analysed (and billed) in THIS process
        self.azure_usd = 0.0
        self.di_path = self.dir / "di_result.json"
        self.map_path = self.dir / "doc_map.json"
        self.index_path = self.dir / "index.json"
        self.sizes_path = self.dir / "page_sizes.json"
        self._doc_map = None
        self._records = None
        self._searcher = None
        self._vectors = False                  # False = not loaded yet, None = embeddings off

    INDEX_VERSION = 4         # bump when the index format changes -> rebuilt automatically

    @property
    def ingested(self):
        return (self.di_path.exists() and self.map_path.exists() and self.index_path.exists()
                and self._index_is_current())

    def _index_is_current(self):
        try:
            with open(self.index_path, encoding="utf-8") as f:
                head = f.read(4000)
            return f'"index_version": {self.INDEX_VERSION}' in head
        except OSError:
            return False

    # ---------------------------------------------------------- build
    def ingest(self, force=False, log=print):
        """Azure DI (once) -> document map -> search index. Returns self."""
        cfg = self.cfg
        if not self.pdf.exists():
            raise FileNotFoundError(f"PDF not found: {self.pdf}")
        self.dir.mkdir(parents=True, exist_ok=True)

        # 1) Azure Document Intelligence - the only paid step, cached per chunk
        rebuilt = False
        if self.di_path.exists() and not force and self._features_changed():
            log(f"Azure settings changed (features {cfg.AZURE_DI_FEATURES or 'none'}, locale {cfg.AZURE_DI_LOCALE or 'auto'}) - reading the PDF again")
            force_azure = True
        else:
            force_azure = force
        if force_azure or not self.di_path.exists():
            per_page = cost.azure_usd_per_page(cfg, cfg.AZURE_DI_MODEL, cfg.AZURE_DI_FEATURES)

            def on_sent(chunk, pages):                 # one ledger line per chunk Azure really read
                ev = cost.record(cfg, kind="azure_di", doc=(self.sha256 or "")[:16], file=self.pdf.name,
                                 chunk=chunk, pages=pages, model=cfg.AZURE_DI_MODEL,
                                 features=sorted(cfg.AZURE_DI_FEATURES), usd=round(pages * per_page, 5))
                self.azure_pages_sent += pages
                self.azure_usd += ev["usd"]

            result = analyze_document(
                self.pdf, endpoint=cfg.AZURE_DI_ENDPOINT, key=cfg.AZURE_DI_KEY,
                model=cfg.AZURE_DI_MODEL, pages=cfg.AZURE_DI_PAGES,
                features=cfg.AZURE_DI_FEATURES, chunk_pages=cfg.AZURE_DI_CHUNK_PAGES,
                work_dir=self.dir, locale=getattr(cfg, "AZURE_DI_LOCALE", ""),
                parallel=cfg.AZURE_DI_PARALLEL, on_sent=on_sent, log=log)
            save_result(result, self.di_path)
            log(f"Azure: {self.azure_pages_sent} page(s) billed this run, about ${self.azure_usd:.2f}")
            rebuilt = True
            log(f"Azure result saved -> {self.di_path}")
        else:
            log(f"Azure result: using saved {self.di_path.name} (read earlier - no Azure cost)")
        result = None

        # 2) document map (no LLM)
        if force or rebuilt or not self.map_path.exists():
            result = load_result(self.di_path)
            doc_map = build_map(result, band=cfg.MAP_STRIP_BAND, min_share=cfg.MAP_MIN_VOTE_SHARE,
                                similarity=cfg.MAP_HEADER_SIMILARITY)
            doc_map["source"] = self.pdf.name
            self.map_path.write_text(json.dumps(doc_map, indent=2, ensure_ascii=False), encoding="utf-8")
            self._doc_map = doc_map
            rebuilt = True
            log(f"Document map: {len(doc_map['segments'])} top-level segments -> {self.map_path.name}")

        # 3) search index (no LLM)
        if force or rebuilt or not self.index_path.exists() or not self._index_is_current():
            result = result or load_result(self.di_path)
            records = build_index(result, self.doc_map, boilerplate_share=cfg.SEARCH_BOILERPLATE_SHARE)
            if records:
                records[0] = {"index_version": self.INDEX_VERSION, **records[0]}
            save_index(records, self.index_path)
            rows = sum(r["kind"] == "row" for r in records)
            log(f"Search index: {len(records)} records ({rows} table rows) -> {self.index_path.name}")
            self._records, self._searcher, self._vectors = None, None, False

        # 4) meaning (embedding) vectors - only if [embeddings] backend is set
        if self.vectors is not None:
            log(f"Meaning vectors: {len(self.vectors.ids)} texts")
        return self

    def _features_changed(self):
        """True if config.ini [azure_di] features differ from those of the saved Azure result."""
        try:
            with open(self.di_path, encoding="utf-8") as f:
                f.seek(max(0, self.di_path.stat().st_size - 2000))
                tail = f.read()
        except OSError:
            return False
        m = re.search(r'"features":\s*\[([^\]]*)\]', tail)
        saved = sorted(x.strip(' "') for x in m.group(1).split(",") if x.strip()) if m else []
        loc = re.search(r'"locale":\s*"([^"]*)"', tail)            # absent in older results = no hint
        return (saved != sorted(self.cfg.AZURE_DI_FEATURES)
                or (loc.group(1) if loc else "") != getattr(self.cfg, "AZURE_DI_LOCALE", ""))

    # ---------------------------------------------------------- use
    @property
    def doc_map(self):
        if self._doc_map is None:
            self._doc_map = json.loads(self.map_path.read_text(encoding="utf-8"))
        return self._doc_map

    @property
    def records(self):
        if self._records is None:
            self._records = load_index(self.index_path)
        return self._records

    @property
    def page_sizes(self):
        """{page: (width, height)} in Azure's units - needed to draw boxes on the PDF."""
        if not self.sizes_path.exists():
            result = load_result(self.di_path)
            sizes = {p["pageNumber"]: [p.get("width"), p.get("height")] for p in result.get("pages") or []}
            self.sizes_path.write_text(json.dumps(sizes), encoding="utf-8")
        return {int(k): tuple(v) for k, v in json.loads(self.sizes_path.read_text(encoding="utf-8")).items()}

    @property
    def vectors(self):
        """Embedding vectors of the document (built once, cached), or None if switched off."""
        if self._vectors is False:
            from core.semantic import VectorIndex, make_embedder
            emb = make_embedder(self.cfg)
            self._vectors = VectorIndex(self.records, emb, self.dir) if emb else None
        return self._vectors

    @property
    def searcher(self):
        if self._searcher is None:
            self._searcher = Searcher(self.records, self.cfg.SEARCH_ABBREVIATIONS)
        return self._searcher
