"""
core/doc_cache.py - one cache folder per PDF CONTENT, whatever the file is called.

    cache/<pdf name>/source.json   {"sha256", "file", "size", "first_seen"}  - who this folder belongs to

The first run of a new PDF creates the folder and writes source.json BEFORE Azure starts, so a
run that stops half-way (500-page scan, network error) is resumed by the next run - finished
chunks are never sent (or paid) twice. Every later run - same file, renamed copy, re-upload -
finds the folder by the SHA-256 of the bytes and skips Azure Document Intelligence entirely.

Older caches (fingerprint.txt = size + first/last MB) are still recognised and upgraded.
"""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


def safe_name(text):
    """'bmr_Fosfomycin ... _ZE40012' -> folder-safe name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "document"


def sha256_of(pdf, block=1 << 22):
    """Full content hash (a 250 MB scan takes about a second)."""
    h = hashlib.sha256()
    with open(pdf, "rb") as f:
        for chunk in iter(lambda: f.read(block), b""):
            h.update(chunk)
    return h.hexdigest()


def _legacy_fingerprint(pdf):
    """The older web_api fingerprint: size + first and last MB (sha1)."""
    size = Path(pdf).stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(pdf, "rb") as f:
        h.update(f.read(1 << 20))
        f.seek(max(0, size - (1 << 20)))
        h.update(f.read())
    return h.hexdigest()


def _read(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def find_or_create(pdf, cache_root):
    """
    (cache folder, sha256, is_new) for this PDF. The folder exists and is labelled on return.
    is_new = no earlier run has seen this content (Azure DI will be needed).
    """
    pdf, root = Path(pdf), Path(cache_root)
    root.mkdir(parents=True, exist_ok=True)
    digest = sha256_of(pdf)
    folders = [d for d in root.iterdir() if d.is_dir()]

    for d in folders:                                  # 1) known content
        try:
            if json.loads(_read(d / "source.json") or "{}").get("sha256") == digest:
                return d, digest, False
        except ValueError:
            continue

    legacy = None                                      # 2) cache made before source.json existed
    for d in folders:
        if (d / "fingerprint.txt").exists() and not (d / "source.json").exists():
            legacy = legacy or _legacy_fingerprint(pdf)
            if _read(d / "fingerprint.txt") == legacy:
                _label(d, pdf, digest)
                return d, digest, False

    d = root / safe_name(pdf.stem)                     # 3) new content: new folder
    if d.exists() and ((d / "source.json").exists() or (d / "fingerprint.txt").exists()):
        d = root / f"{safe_name(pdf.stem)}_{digest[:8]}"    # another PDF with the same name
    d.mkdir(parents=True, exist_ok=True)
    _label(d, pdf, digest)
    return d, digest, True


def _label(folder, pdf, digest):
    (Path(folder) / "source.json").write_text(json.dumps({
        "sha256": digest, "file": Path(pdf).name, "size": Path(pdf).stat().st_size,
        "first_seen": datetime.now().isoformat(timespec="seconds")}, indent=1), encoding="utf-8")


def list_cached(cache_root):
    """Every cached document: folder, file, sha256, whether Azure's result is complete."""
    out = []
    for d in sorted(Path(cache_root).glob("*/source.json")):
        try:
            src = json.loads(d.read_text(encoding="utf-8"))
        except ValueError:
            continue
        out.append({"folder": d.parent.name, "file": src.get("file"), "sha256": src.get("sha256"),
                    "size_mb": round((src.get("size") or 0) / 1_048_576, 1),
                    "first_seen": src.get("first_seen"),
                    "azure_done": (d.parent / "di_result.json").exists()})
    return out
