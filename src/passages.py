"""Passages: the notes cut into self-contained pieces, each with an id, tags and a vector.

The notes stay plain markdown, reviewed as today. After a refresh every file is cut at its headings,
long sections at paragraphs, bullets or table rows. Each piece keeps its file title and headings, so it
says which system and job it belongs to even when read alone.

Tags. system: the folder, plus every system the piece names. job: reboot, restart, install ... guessed
from the words. A person overrides the guess in the text, for a file or for one section:
    tags: job=reboot; system=ted,ag            (in the file header)
    <!-- tags: job=reboot; system=ted,ag -->   (under a heading)

find() keeps the three kinds of match apart:
  exact    a ticket, IP, PV or file:line in the question is looked up, never compared by likeness
  tags     system filters; other systems' pieces come back in a separate list, named as such
  meaning  rare words (BM25) and vectors (embed.py), merged by rank; the job tag moves a piece up;
           then a small model reads the best NEAR + FAR pieces again and puts them in order (rerank.py)
"""

import hashlib
import math
import re
from collections import Counter

import embed
import lookup
import notes
import rerank

TARGET, MAX = 700, 1500      # characters: join pieces up to TARGET, cut above MAX
NEAR, FAR = 30, 10           # pieces the re-ranker reads: of the systems asked for, and of others
JOBS = {
    "reboot": r"\breboot|\breset\b|ctrl-?x|sysreset|power.?cycl|boot bar|relay",
    "restart": r"\brestart|systemctl|\binit\b",
    "install": r"\binstall|dnf |rpm -|deploy|\bnvr\b",
    "rollback": r"roll ?back|downgrade|oldpackage",
    "tr": r"\bTRs?\b|test plan|change request",
    "migrate": r"migrat|gitlab|\bsvn\b",
    "fault": r"\bfault|GNFR|error|hang|hung|crash|stuck|timeout",
    "alarm": r"\balarm|alert",
    "build": r"\bbuild|\bspec\b|\bCI\b|compile|makefile|container",
    "config": r"config|\.dat\b|\.def\b|lookup table",
    "data": r"\bfits\b|data label|quicklook",
}
JOB_RX = {j: re.compile(rx, re.I) for j, rx in JOBS.items()}
TAGLINE = re.compile(r"<!--\s*tags:\s*(.*?)\s*-->")
EXACT = re.compile(r"\b[A-Z][A-Z0-9]+-\d{2,6}\b|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[A-Za-z][\w]*(?::[\w.]+)+|\b[\w-]+\.(?:c|st|py|dat|def|db|cmd):\d+\b|\b[0-9a-f]{7,10}\b(?=\W|$)")


def _tags(text: str) -> dict:
    out = {}
    for part in text.split(";"):
        k, _, v = part.partition("=")
        if v.strip():
            out[k.strip().lower()] = {x.strip().lower() for x in v.split(",") if x.strip()}
    return out


def _cut(text: str) -> list[str]:
    """A section's text in pieces of TARGET to MAX characters; a table keeps its header row in each."""
    blocks, head = [], ""
    for para in re.split(r"\n\s*\n", text):
        lines = para.splitlines()
        if len(lines) > 2 and lines[0].startswith("|") and re.match(r"\|[\s:|-]+\|?$", lines[1]):
            head = "\n".join(lines[:2])
            blocks += [(head, ln) for ln in lines[2:]]
        elif len(para) > TARGET:
            blocks += [("", b) for b in re.split(r"\n(?=[-*] |\d+\. )", para)]
        else:
            blocks.append(("", para))
    out, cur, cur_head = [], "", ""
    for h, b in blocks:
        if cur and (len(cur) + len(b) > TARGET or h != cur_head):
            out.append(cur)
            cur = ""
        cur = (cur + "\n" + b) if cur else (h + "\n" + b if h else b)
        cur_head = h
    out += [cur] if cur.strip() else []
    return [p[i:i + MAX] for p in out for i in range(0, len(p), MAX)]


class Passages:
    def __init__(self, docs: list[dict]):
        names = {b["system"] for b in notes.briefings()}
        self.names = names
        name_rx = {s: re.compile(rf"(?<![\w-]){re.escape(s)}(?![\w-])", re.I) for s in names}
        self.items: list[dict] = []
        for d in docs:
            if d["path"].startswith("TEAM") or d["system"] == "" and not d["path"].startswith("core/"):
                continue
            filetags = _tags(str(d["meta"].get("tags", "")))
            trail: list[str] = []
            for sec in re.split(r"(?m)^(?=#{1,4} )", d["body"]):
                if not sec.strip():
                    continue
                first, _, rest = sec.partition("\n")
                if first.startswith("#"):
                    level = len(first) - len(first.lstrip("#"))
                    trail = trail[:max(level - 2, 0)] + ([first.lstrip("# ").strip()] if level > 1 else [])
                else:
                    rest = sec
                if re.match(r"(notes )?index\b|sources\b|related notes", trail[-1] if trail else "", re.I):
                    continue                  # a list of files is not knowledge
                own = TAGLINE.search(rest)
                human = {**filetags, **(_tags(own[1]) if own else {})}
                where = " > ".join([d["title"], *trail])
                for text in _cut(TAGLINE.sub("", rest).strip()):
                    full = f"{where}\n{text}"
                    also = {s for s, rx in name_rx.items() if rx.search(full)}
                    jobs = {j for j, rx in JOB_RX.items() if rx.search(full)}
                    self.items.append({
                        "id": hashlib.sha256(f"{d['path']}\0{full}".encode()).hexdigest()[:6],
                        "path": d["path"], "where": where, "text": text, "home": d["system"],
                        "systems": human.get("system") or ({d["system"]} | also) - {""},
                        "jobs": human.get("job") or jobs, "human": bool(human),
                        "exact": {x.lower() for x in EXACT.findall(full)}})
        toks = [lookup.words(f"{p['home']} {p['path'][:-3]} {p['where']} {p['text']}") for p in self.items]
        self.tf = [Counter(t) for t in toks]
        self.len = [len(t) for t in toks]
        self.avg = sum(self.len) / max(len(toks), 1)
        self.df = Counter(w for t in self.tf for w in t)
        self.vec = embed.build(toks)
        self.reranker = rerank.load()

    def _bm25(self, tokens: list[str]) -> list[float]:
        n, out = len(self.items), [0.0] * len(self.items)
        for w in set(tokens):
            df = self.df.get(w, 0)
            if not df:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for i, tf in enumerate(self.tf):
                f = tf.get(w, 0)
                if f:
                    out[i] += idf * f * 2.2 / (f + 1.2 * (0.5 + 0.5 * self.len[i] / self.avg))
        return out

    def _rerank(self, situation: str, want: set, have: set, rank: Counter) -> None:
        """Move the best pieces to the front, in the re-ranker's order."""
        best = [i for i, _ in rank.most_common() if self.items[i]["id"] not in have]
        near = [i for i in best if not want or want & self.items[i]["systems"]][:NEAR]
        far = [i for i in best if not want & self.items[i]["systems"]][:FAR] if want else []
        read = near + far
        try:
            score = self.reranker.scores(situation, [f"{self.items[i]['where']}\n{self.items[i]['text']}" for i in read])
        except Exception as e:      # noqa: BLE001  the search must answer whatever happens here
            print(f"re-ranker failed, first order kept: {type(e).__name__}: {e}", flush=True)
            return
        for r, (_, i) in enumerate(sorted(zip(score, read), key=lambda x: -x[0])):
            rank[i] = 1 + len(read) - r      # above every first score, which stays below 1

    def find(self, situation: str, systems: list[str] = (), job: str = "", have: set = frozenset(),
             budget: int = 9000, per_file: int = 4) -> dict:
        """{"exact": [...], "inside": [...], "outside": [...]}: whole passages, best first."""
        toks = lookup.words(situation)
        rank = Counter()
        for scores in [self._bm25(toks)] + ([self.vec.query(toks)] if self.vec else []):
            order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])[:200]
            for r, i in enumerate(order):
                rank[i] += 1 / (30 + r)
        for i in rank:
            if job and job in self.items[i]["jobs"]:
                rank[i] *= 1.25
        asked = {x.lower() for x in EXACT.findall(situation)}
        want = {s.lower() for s in systems if s}
        if self.reranker:
            self._rerank(situation, want, have, rank)
        out = {"exact": [], "inside": [], "outside": []}
        left = {"exact": budget // 4, "inside": budget // 2, "outside": budget // 4}
        files, texts = Counter(), set()
        hits = [i for i, p in enumerate(self.items) if asked & p["exact"]]
        for kind, order in (("exact", sorted(hits, key=lambda i: -rank[i])), ("", [i for i, _ in rank.most_common()])):
            for i in order:
                p = self.items[i]
                k = kind or ("inside" if not want or want & p["systems"] else "outside")
                if p["id"] in have or p["id"] in texts or files[p["path"]] >= per_file or len(p["text"]) > left[k]:
                    continue
                left[k] -= len(p["text"]) + len(p["where"])
                files[p["path"]] += 1
                texts.add(p["id"])
                out[k].append(p)
        return out


def show(found: dict, systems: list[str]) -> str:
    """The passages as text, each with its id, file and tags."""
    who = " or ".join(systems) or "any system"
    heads = {"exact": "Exact matches (ticket, address, PV or code line you named)",
             "inside": f"Closest in meaning, tagged {who}",
             "outside": f"Closest in meaning, NOT tagged {who}: another system; check that it applies"}
    out = []
    for k, title in heads.items():
        if found[k]:
            out.append(f"## {title}")
            for p in found[k]:
                tags = ",".join(sorted(p["systems"])) + " | " + ",".join(sorted(p["jobs"])) + (" (set by a person)" if p["human"] else "")
                out.append(f"### [{p['id']}] {p['where']}\n({p['path']}; {tags})\n{p['text']}")
    return "\n\n".join(out) or "Nothing found."
