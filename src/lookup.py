"""Ranked search over the notes: rare words count more than common ones (BM25).

notes.search() scores 100 points per matching query word, whatever the word is, as a plain
substring. So a file holding five ordinary words beats the file holding the one rare word that
matters, and it always returns something, even when the KB has nothing.

Here a word counts by how few files hold it, title and description hits count more than
body text, and every result says why it matched. search() also reports the query words no
file holds, and whether the best hit is good enough to be called a match at all.

Plain Python on a few hundred files: the index is rebuilt after each refresh in well under
a second. No model, no network, nothing to keep in step with the notes.
"""

import math
import re
from collections import Counter
from pathlib import Path

import notes

# A hit in these fields counts as this many hits in the body.
WEIGHTS = {"name": 6, "description": 4, "headings": 2, "body": 1}
K1, B = 1.2, 0.5
# Share of the query's weight (rare words weigh more) the best file must cover.
STRONG, WEAK = 0.60, 0.35
SNIPPETS, SNIPPET_CHARS = 3, 220

WORD = re.compile(r"[a-z0-9]+(?:[-_.:&/][a-z0-9]+)*")
STOP = set("""a about after all an and any are as at be been before but by can cannot could did do does for
from get gets had has have how i if in into is it its just last me my no not of off on or our out should
so some than that the their them then there these they this to up us was we were what when where which
while who why will with would you your did didn't don't doing whole""".split())


def _stem(w: str) -> str:
    """Drop a plural s: baffles and baffle are one word. Ids with digits stay as they are."""
    return w[:-1] if len(w) > 3 and w.isalpha() and w[-1] == "s" and w[-2] not in "su" else w


def words(text: str) -> list[str]:
    """The words of a text. A compound also gives its parts: abc-mk-ioc -> abc, mk, ioc;
    M2BAFFLE -> baffle; so either spelling finds the other."""
    out = []
    for w in WORD.findall(text.lower()):
        if w in STOP:
            continue
        parts = re.split(r"[-_.:&/]", w)
        out.append(_stem(w))
        if len(parts) > 1:
            out += [_stem(p) for p in parts if len(p) > 1 and p not in STOP]
        for p in parts:
            if not p.isalpha():
                out += [_stem(r) for r in re.findall(r"[a-z]{4,}", p)]
    return out


class Index:
    """All notes, counted once. Build a new one after each refresh."""

    def __init__(self, root: Path | None = None):
        root = root or notes.REPO
        self.docs: list[dict] = []
        for p in sorted(root.glob("**/*.md")):
            rel = p.relative_to(root)
            if rel.parts[0] not in ("core", "briefings", "notes", "TEAM.md"):
                continue
            meta, body = notes._header(p.read_text(errors="replace"))
            title, desc = notes._describe(meta, body)
            heads = "\n".join(ln for ln in body.splitlines() if ln.startswith("#"))
            fields = {"name": f"{str(rel)[:-3]} {title}", "description": desc,
                      "headings": heads, "body": body}
            tf: Counter = Counter()
            for f, text in fields.items():
                for w, n in Counter(words(text)).items():
                    tf[w] += WEIGHTS[f] * n
            self.docs.append({
                "path": str(rel), "title": title, "description": desc, "body": body, "meta": meta,
                "system": rel.stem if rel.parts[0] == "briefings" else rel.parts[1] if len(rel.parts) > 2 else "",
                "tf": tf, "len": sum(tf.values()), "chars": len(body)})
        self.avg = sum(d["len"] for d in self.docs) / max(len(self.docs), 1)
        self.df = Counter(w for d in self.docs for w in d["tf"])

    def idf(self, w: str) -> float:
        n = self.df.get(w, 0)
        return math.log(1 + (len(self.docs) - n + 0.5) / (n + 0.5))

    def search(self, query: str, limit: int = 10, where=None) -> dict:
        """{"match": strong|weak|none, "unknown_words": [...], "hits": [...]}, best first."""
        # Weight by whole word as typed: a compound's parts share its weight, so
        # abc-dc2 does not count three times.
        typed = [w for w in dict.fromkeys(WORD.findall(query.lower())) if w not in STOP]
        groups = [(w, list(dict.fromkeys(words(w)))) for w in typed]
        groups = [(w, g) for w, g in groups if g]
        if not groups:
            return {"match": "none", "unknown_words": [], "hits": []}
        unknown = [w for w, g in groups if not any(t in self.df for t in g)]
        weight = {w: max(self.idf(t) for t in g if t in self.df or w in unknown) for w, g in groups}
        total = sum(weight.values())
        hits = []
        for d in self.docs:
            if where and not where(d):
                continue
            score, cover, why = 0.0, 0.0, []
            for w, g in groups:
                best = 0.0
                for t in g:
                    n = d["tf"].get(t, 0)
                    if n:
                        s = self.idf(t) * n * (K1 + 1) / (n + K1 * (1 - B + B * d["len"] / self.avg))
                        if s > best:
                            best, idf = s, self.idf(t)
                if best:
                    score += best
                    cover += min(idf, weight[w])
                    why.append((idf, w))
            if score:
                cover /= total
                hits.append({"path": d["path"], "title": d["title"], "description": d["description"],
                             "score": round(score * (0.5 + cover), 1), "coverage": round(cover, 2),
                             "matched": [w for _, w in sorted(why, key=lambda x: -x[0])], "doc": d})
        hits.sort(key=lambda h: -h["score"])
        hits = hits[:limit]
        top = hits[0]["coverage"] if hits else 0
        for h in hits:
            h["lines"] = self._lines(h.pop("doc"), [t for _, g in groups for t in g])
        return {"match": "strong" if top >= STRONG else "weak" if top >= WEAK else "none",
                "unknown_words": unknown, "hits": hits}

    def _lines(self, d: dict, terms: list[str]) -> list[str]:
        """The lines that hold the rarest query words, in file order."""
        want = {t: self.idf(t) for t in terms if t in d["tf"]}
        scored = []
        for i, ln in enumerate(d["body"].splitlines()):
            s = sum(want[t] for t in set(words(ln)) if t in want)
            if s:
                scored.append((-s, i, ln.strip()))
        best = sorted(sorted(scored)[:SNIPPETS], key=lambda x: x[1])
        return [ln if len(ln) <= SNIPPET_CHARS else ln[:SNIPPET_CHARS] + " [...]" for _, _, ln in best]
