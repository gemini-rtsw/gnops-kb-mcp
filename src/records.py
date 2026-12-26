"""Records: material from other sources, searched beside the notes. Fault reports, tickets, documents.

Every source has the same shape, so a new one is a new file and no code. <name>.jsonl in KB_SOURCES
($KB_DATA/sources), one record per line; the file's name is the source's name:
  {"key": "ABC-123", "title": "...", "text": "...", "systems": ["ted"], "created": "2026-01-31"}
key, title and text are needed. Records are not reviewed notes: find() lists them apart, with source and date.
Clean out secrets and personal details before a file goes in: every session can read what is here.
"""

import json
import os
from pathlib import Path

DIR = os.environ.get("KB_SOURCES") or os.path.join(os.environ.get("KB_DATA", "/data"), "sources")


def files() -> list[Path]:
    return sorted(Path(DIR).glob("*.jsonl"))


def stamp() -> str:
    """Changes when a source file does."""
    return "|".join(f"{p.name}:{p.stat().st_mtime_ns}:{p.stat().st_size}" for p in files())


def load():
    for p in files():
        with open(p, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                try:
                    r = json.loads(line)
                    yield {"source": p.stem, "key": str(r["key"]), "title": str(r["title"]), "text": str(r["text"]),
                           "systems": {s.lower() for s in r.get("systems") or []}, "date": str(r.get("created") or "")[:10]}
                except (ValueError, KeyError, TypeError) as e:
                    print(f"{p.name}:{n} skipped: {type(e).__name__}: {e}", flush=True)
