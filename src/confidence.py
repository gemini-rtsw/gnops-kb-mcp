"""How much a passage has proved itself: a small push up or down in the ranking, learned from use. Off unless KB_CONFIDENCE=on.

One line per report in KB_DATA/confidence.jsonl:
    {"when": "2026-12-26", "path": "notes/ted/feed.md", "quote": "the words that were used", "said": "worked", "by": "3f2a..."}
said is "worked" (a session acted on it and it did what it says) or "wrong" (a person said so). Opening or being shown counts for
nothing: what is ranked high is opened more, and would climb for that alone.

A report belongs to the words, not to the passage: cutting the documents again moves it to whichever passages hold those words now.
Words that are gone (the note was corrected) take their reports with them. No report means no change, and what reports can do is
capped: one session counts once, three that agree are as good as thirty, and the most helpful passage passes only near neighbours.
"""

import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ON = os.environ.get("KB_CONFIDENCE", "off").strip().lower() == "on"
FILE = Path(os.environ.get("KB_CONFIDENCE_FILE", Path(os.environ.get("KB_DATA", "/data")) / "confidence.jsonl"))
UP, DOWN, ENOUGH = 0.03, 0.15, 3      # per session that agrees, up to ENOUGH of them: at most +9 % and -45 %
SAME = 0.6                            # share of the words' runs of four that two texts have in common to be the same text
WORD = re.compile(r"\w+")


def _runs(text: str) -> set:
    w = WORD.findall(text.lower())
    return {tuple(w[i:i + 4]) for i in range(max(1, len(w) - 3))} if w else set()


def load(file: Path | None = None) -> list[dict]:
    out = []
    try:
        lines = (file or FILE).read_text().splitlines()
    except OSError:
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
            if r["said"] in ("worked", "wrong") and r["path"] and r["quote"]:
                out.append(r)
        except (ValueError, KeyError, TypeError):
            continue
    return out


def holding(quote: str, texts: list, runs: dict | None = None) -> list[int]:
    """Which of these texts hold the words: most of the quote, or a text that is mostly made of it. A short quote has to be in it whole."""
    flat, q = " ".join(WORD.findall(quote.lower())), _runs(quote)
    runs, out = {} if runs is None else runs, []
    for i, t in enumerate(texts):
        if i not in runs:
            runs[i] = (" ".join(WORD.findall(t.lower())), _runs(t))
        have, r = runs[i]
        both = len(q & r)
        if f" {flat} " in f" {have} " or len(q) > 4 and both and (both >= SAME * len(q) or both >= SAME * len(r)):
            out.append(i)
    return out


def place(reports: list[dict], items: list[dict]) -> list[list[int]]:
    """For each report the pieces that hold its words now; none if the words are gone."""
    want, at, runs = {r["path"] for r in reports}, defaultdict(list), defaultdict(dict)
    for i, p in enumerate(items):
        if p["path"] in want:
            at[p["path"]].append(i)
    return [[at[r["path"]][n] for n in holding(r["quote"], [items[i]["text"] for i in at[r["path"]]], runs[r["path"]])] for r in reports]


def add(path: str, quote: str, said: str, by: str) -> None:
    """Write one report down. The caller has the person's yes."""
    with open(FILE, "a") as f:
        f.write(json.dumps({"when": time.strftime("%Y-%m-%d"), "path": path, "quote": quote, "said": said, "by": by}) + "\n")


def factors(reports: list[dict], items: list[dict]):
    """One number per piece to multiply its rank by."""
    said: dict[int, dict[str, str]] = defaultdict(dict)
    for r, where in sorted(zip(reports, place(reports, items)), key=lambda x: x[0].get("when", "")):
        for i in where:
            said[i][r.get("by", "")] = r["said"]        # a session's last word counts
    out = np.ones(len(items), "float32")
    for i, by in said.items():
        n = list(by.values())
        out[i] = 1 + UP * min(ENOUGH, n.count("worked")) - DOWN * min(ENOUGH, n.count("wrong"))
    return out
