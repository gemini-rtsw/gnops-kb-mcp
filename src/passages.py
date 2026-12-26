"""Passages: the notes cut into self-contained pieces, each with an id, tags and a vector.

The notes stay plain markdown, reviewed as today. After a refresh every file is cut at its headings,
long sections at paragraphs, bullets or table rows. Each piece keeps its file title and headings, so it
says which system and job it belongs to even when read alone.

Tags. system: the folder, plus every system the piece names. job: reboot, restart, install ... guessed
from the words. A person overrides the guess in the text, for a file or for one section:
    tags: job=reboot; system=ted,ag            (in the file header)
    <!-- tags: job=reboot; system=ted,ag -->   (under a heading)

find() keeps the kinds of match apart:
  exact    a ticket, IP, PV or file:line in the question is looked up, never compared by likeness
  tags     system filters the notes; other systems' pieces come back in a separate list, named as such
  meaning  rare words (BM25) and vectors (embed.py), merged by rank; the job tag moves a piece up
  shared   pages for every system (core/: how a change goes to production, how we migrate ...) have a list of
           their own. Beside a system's own words they always lose, and a job that turns into another kind of
           job needs a page that its first message gave no reason to name
  records  the other sources (records.py) are in the same index with a source and a date. They take turns, the
           best of each first, in a list of their own, so a source of any size cannot push the notes out
"""

import hashlib
import re
from collections import Counter, defaultdict

import embed
import lookup
import notes
import numpy as np
import records

TARGET, MAX = 700, 1500      # characters: join pieces up to TARGET, cut above MAX
DEEP = 200                   # pieces each of the two searches may put forward, for the notes and for each source
LIMIT = 24000                # characters of one answer: Claude Code shows about 25k of a tool result
NOTES = "notes"
SHARED = "core/"             # notes that belong to every system
PAGES, SHARED_BUDGET = 2, 1800   # shared pages named per call, and characters for their closest passages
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
                        "id": hashlib.sha256(f"{d['path']}\0{full}".encode()).hexdigest()[:8], "source": NOTES, "date": "",
                        "path": d["path"], "where": where, "text": text, "home": d["system"],
                        "systems": human.get("system") or ({d["system"]} | also) - {""},
                        "jobs": human.get("job") or jobs, "human": bool(human),
                        "exact": {x.lower() for x in EXACT.findall(full)}})
        for r in records.load():
            where = f"{r['key']}: {r['title']}"
            for text in _cut(r["text"].strip()) or [""]:
                full = f"{where}\n{text}"
                self.items.append({
                    "id": hashlib.sha256(f"{r['source']}\0{full}".encode()).hexdigest()[:8], "source": r["source"], "date": r["date"],
                    "path": f"{r['source']}/{r['key']}", "where": where, "text": text, "home": "", "systems": r["systems"],
                    "jobs": set(), "human": False, "exact": {x.lower() for x in EXACT.findall(full)}})
        self._count()
        self.vec = None                     # words answer at once; add_vectors() follows
        self.source = np.array([p["source"] for p in self.items])
        self.shared = np.array([p["path"].startswith(SHARED) for p in self.items], bool)
        self.by_exact: dict[str, list[int]] = defaultdict(list)
        for i, p in enumerate(self.items):
            for x in p["exact"]:
                self.by_exact[x].append(i)

    def _count(self) -> None:
        """For each word, the pieces that hold it and how often."""
        post: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))
        self.len = np.zeros(len(self.items), "float32")
        for i, p in enumerate(self.items):
            name = f"{p['home']} {p['path'][:-3]} " if p["source"] == NOTES else ""
            toks = lookup.words(f"{name}{p['where']} {p['text']}")
            self.len[i] = len(toks)
            for w, n in Counter(toks).items():
                post[w][0].append(i)
                post[w][1].append(n)
        self.post = {w: (np.array(i, "int32"), np.array(n, "float32")) for w, (i, n) in post.items()}
        self.avg = float(self.len.mean()) if len(self.items) else 1.0

    def texts(self) -> list[str]:
        return [f"{p['where']}\n{p['text']}" for p in self.items]

    def add_vectors(self) -> None:
        """Slow the first time (every text once), quick after that."""
        if model := embed.load():
            model.refill()
            self.vec = model.passages(self.texts()) if self.items else None

    def _bm25(self, tokens: list[str]):
        n, out = len(self.items), np.zeros(len(self.items), "float32")
        for w in set(tokens):
            if w in self.post:
                i, f = self.post[w]
                out[i] += np.log(1 + (n - len(i) + 0.5) / (len(i) + 0.5)) * f * 2.2 / (f + 1.2 * (0.5 + 0.5 * self.len[i] / self.avg))
        return out

    def _ranked(self, scores: list, among, group=None) -> Counter:
        """The two searches merged by rank, over the pieces of one source. With `group` (a mask), the pieces in it and
        the others each have DEEP places of their own, so neither can use up the other's; the order is the same."""
        rank: Counter = Counter()
        for s in scores:
            s = np.where(among, s, 0)
            top = np.argsort(-s, kind="stable")
            top = top[s[top] > 0]
            for part in [slice(None)] if group is None else [group[top], ~group[top]]:
                for r, i in zip(np.arange(len(top))[part][:DEEP].tolist(), top[part][:DEEP].tolist()):
                    rank[i] += 1 / (30 + r)
        return rank

    def find(self, situation: str, systems: list[str] = (), job: str = "", have: set = frozenset(),
             budget: int = 18000, per_file: int = 4, records_budget: int = 5000, pages: int = PAGES) -> dict:
        """{"exact": [...], "shared": [...], "inside": [...], "outside": [...], "records": [...]}: whole passages, best first.

        pages: how many shared pages to name. 0 when the caller names them itself: no list of their own then,
        they are ranked with the other notes."""
        toks = lookup.words(situation)
        scores = [self._bm25(toks)]
        if self.vec is not None:
            scores.append(self.vec @ embed.load().query(situation))
        shared = self.shared & (pages > 0)
        want = {s.lower() for s in systems if s}
        mine = np.array([bool(want & p["systems"]) for p in self.items], bool) if want else None
        rank = self._ranked(scores, (self.source == NOTES) & ~shared, mine)
        common = self._ranked(scores, shared)
        for i in rank:
            if job and job in self.items[i]["jobs"]:
                rank[i] *= 1.25
        out = {"exact": [], "shared": [], "inside": [], "outside": [], "records": []}
        left = {"exact": budget // 4, "shared": SHARED_BUDGET, "inside": budget // 2, "outside": budget // 4, "records": records_budget}
        files, used = Counter(), set()

        def take(i: int, k: str) -> bool:
            p = self.items[i]
            size = len(p["text"]) + len(p["where"])
            if p["id"] in have or p["id"] in used or files[p["path"]] >= per_file or size > left[k]:
                return False
            left[k] -= size
            files[p["path"]] += 1
            used.add(p["id"])
            out[k].append(p)
            return True

        asked = {x.lower() for x in EXACT.findall(situation)}
        hits = {i for x in asked for i in self.by_exact.get(x, ())}
        # the record that is the ticket asked for, then notes, then records that only mention it
        order = sorted(hits, key=lambda i: (self.items[i]["path"].rpartition("/")[2].lower() not in asked,
                                            self.items[i]["source"] != NOTES, -rank[i] - common[i], i))
        for i in order:
            take(i, "exact")
        named = set()
        for i, _ in common.most_common():                 # the closest passage of each of the closest pages
            if len(out["shared"]) >= pages:
                break
            if self.items[i]["path"] not in named and take(i, "shared"):
                named.add(self.items[i]["path"])
        for i, _ in rank.most_common():
            take(i, "inside" if not want or want & self.items[i]["systems"] else "outside")
        lists = []
        for s in sorted(set(self.source.tolist()) - {NOTES}):
            best = self._ranked(scores, self.source == s).most_common()
            if best:
                lists.append((best[0][1], s, iter([i for i, _ in best])))
        lists.sort(key=lambda x: (-x[0], x[1]))
        while lists:                                      # one piece from each source in turn
            lists = [x for x in lists if any(take(i, "records") for i in x[2])]
        return out


def fit(found: dict, size) -> None:
    """Drop the weakest passages until size() is within LIMIT: first of other systems, then of other sources."""
    for k in ("outside", "records"):
        while size() > LIMIT and len(found[k]) > 1:
            found[k].pop()


def show(found: dict, systems: list[str]) -> str:
    """The passages as text, each with its id, file and tags."""
    who = " or ".join(systems) or "any system"
    heads = {"exact": "Exact matches (ticket, address, PV or code line you named)",
             "shared": "Shared pages, for every system: the two closest, one passage of each. If one fits what comes next, "
                       "read the whole page (get_note) before that step",
             "inside": f"Closest in meaning, tagged {who}",
             "outside": f"Closest in meaning, NOT tagged {who}: another system; check that it applies",
             "records": "From other sources (fault reports, tickets, documents): what was written at the time, not reviewed. "
                        "Where one disagrees with a note, or you will act on it, check the source"}
    out = []
    for k, title in heads.items():
        if found[k]:
            out.append(f"## {title}")
            for p in found[k]:
                if p["source"] != NOTES:
                    about = ", ".join(x for x in (p["source"], p["date"], ",".join(sorted(p["systems"]))) if x)
                    out.append(f"### [{p['id']}] {p['where']}\n({about})\n{p['text']}")
                    continue
                tags = ",".join(sorted(p["systems"])) + " | " + ",".join(sorted(p["jobs"])) + (" (set by a person)" if p["human"] else "")
                out.append(f"### [{p['id']}] {p['where']}\n({p['path']}; {tags})\n{p['text']}")
    return "\n\n".join(out) or "Nothing found."
