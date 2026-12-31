"""Records: material from other sources, searched beside the notes. Fault reports, tickets, documents.

Every source has the same shape, so a new one is a new file and no code. <name>.jsonl or .jsonl.gz, one
record per line, from the notes repo's release (release.py) or put by hand in KB_SOURCES ($KB_DATA/sources).
The file's name is the source's name:
  {"key": "ABC-123", "title": "...", "text": "...", "systems": ["ted"], "created": "2026-01-31"}
key, title and text are needed. "cut": true says the record is one piece, already cut (by a model, say), and
is taken as it is; the pieces of a document share its key.
A file put by hand takes the place of the release's file of that name. Called <name>.local.jsonl it is added to it instead:
for documents that must not leave this machine, beside those that everybody gets. Records are not reviewed notes: find() lists them
apart, with source and date.
Clean out secrets and personal details before a file goes in: every session can read what is here.
"""

import gzip
import json
import os
from pathlib import Path

DIR = os.environ.get("KB_SOURCES") or os.path.join(os.environ.get("KB_DATA", "/data"), "sources")


def files() -> list[Path]:
    """One file per source name; one put here by hand goes before the release's, a .local one beside it."""
    by_name = {}
    for d in (Path(os.environ.get("KB_DATA", "/data")) / "release", Path(DIR)):
        for p in sorted([*d.glob("*.jsonl.gz"), *d.glob("*.jsonl")]):
            by_name[p.name.removesuffix(".gz").removesuffix(".jsonl")] = p
    return [by_name[k] for k in sorted(by_name)]


def names() -> list[str]:
    return sorted({p.name.split(".")[0] for p in files()})


def about() -> str:
    """What each source holds, a line per source, for the tools' descriptions: {"<name>": "<text>"} in about.json
    beside the files, in the release or put by hand (which goes first). Without it the names alone."""
    text = {}
    for d in (Path(os.environ.get("KB_DATA", "/data")) / "release", Path(DIR)):
        try:
            text.update(json.loads((d / "about.json").read_text()))
        except (OSError, ValueError):
            pass
    return "\n".join(f"      {n}: {text.get(n, '')}".rstrip(": ") for n in names())


def types() -> dict:
    """What kind of text each source or document is, from types.json, which lies where about.json does:
    {"<source>": "<type>", "<source>/<key>": "<type>"}. A document's own type goes before its source's. What is not
    named has its source's name as type."""
    out = {}
    for d in (Path(os.environ.get("KB_DATA", "/data")) / "release", Path(DIR)):
        try:
            out.update({str(k): str(v).strip().lower() for k, v in json.loads((d / "types.json").read_text()).items()})
        except (OSError, ValueError, AttributeError):
            pass
    return out


def stamp() -> str:
    """Changes when a source file, the list of types or that of the categories does."""
    also = [p for d in (Path(os.environ.get("KB_DATA", "/data")) / "release", Path(DIR))
            for p in (d / "types.json", *sorted(d.glob("categories-*.toml")), *sorted(d.glob("tags-*.tsv*"))) if p.exists()]
    return "|".join(f"{p.name}:{p.stat().st_mtime_ns}:{p.stat().st_size}" for p in [*files(), *also])


def load(paths: list[Path] | None = None):
    for p in files() if paths is None else paths:
        with (gzip.open if p.suffix == ".gz" else open)(p, "rt", encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                try:
                    r = json.loads(line)
                    yield {"source": p.name.split(".")[0], "key": str(r["key"]), "title": str(r["title"]), "text": str(r["text"]),
                           "systems": {s.lower() for s in r.get("systems") or []}, "date": str(r.get("created") or "")[:10],
                           "cut": bool(r.get("cut"))}
                except (ValueError, KeyError, TypeError) as e:
                    print(f"{p.name}:{n} skipped: {type(e).__name__}: {e}", flush=True)
