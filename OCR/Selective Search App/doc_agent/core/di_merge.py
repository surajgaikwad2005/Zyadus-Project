"""
core/di_merge.py - stitch the Azure answers of several chunks into ONE answer
that looks as if the whole document had been analysed at once.

Three things must be corrected for every chunk:
  1. pageNumber : chunk page 1,2,3 -> original page 107,108,109
  2. offsets    : each chunk's "content" text starts at 0; after joining all
                  texts, chunk 2's offsets must move by the length of chunk 1
  3. references : sections/figures point to "/paragraphs/12", "/tables/3";
                  these indexes must move by the number of items before them
"""
import copy
import re

_REF = re.compile(r"^/(paragraphs|tables|figures|sections|keyValuePairs)/(\d+)$")
_LIST_KEYS = ("paragraphs", "tables", "figures", "sections", "keyValuePairs")


def _remap(obj, shift, page_map, counts):
    """Return a corrected deep copy of one chunk's (sub)object."""
    if isinstance(obj, list):
        return [_remap(x, shift, page_map, counts) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    is_span = "offset" in obj and "length" in obj
    for key, val in obj.items():
        if key == "pageNumber" and isinstance(val, int):
            out[key] = page_map[val - 1]                      # 1. page numbers
        elif key == "offset" and is_span:
            out[key] = val + shift                            # 2. text offsets
        elif key == "elements" and isinstance(val, list):     # 3. references
            fixed = []
            for ref in val:
                m = _REF.match(ref) if isinstance(ref, str) else None
                fixed.append(f"/{m.group(1)}/{int(m.group(2)) + counts[m.group(1)]}" if m else ref)
            out[key] = fixed
        else:
            out[key] = _remap(val, shift, page_map, counts)
    return out


def merge_results(parts):
    """
    parts = [(azure_result_dict, [original page numbers of that chunk]), ...]
    returns one merged result dict.
    """
    merged = {"content": ""}
    for result, page_map in parts:
        if merged["content"]:
            merged["content"] += "\n"                         # separator between chunks
        shift = len(merged["content"])
        counts = {k: len(merged.get(k, [])) for k in _LIST_KEYS}
        fixed = _remap(copy.deepcopy(result), shift, page_map, counts)
        merged["content"] += result.get("content", "")
        for key, val in fixed.items():
            if key == "content":
                continue
            if isinstance(val, list):
                merged.setdefault(key, []).extend(val)       # pages, tables, styles, ...
            elif key not in merged:
                merged[key] = val                             # modelId, apiVersion, ...
    merged.setdefault("pages", []).sort(key=lambda p: p["pageNumber"])
    return merged
