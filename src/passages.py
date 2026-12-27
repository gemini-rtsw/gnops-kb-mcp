"""Passages: the notes cut into self-contained pieces, each with an id, tags and a vector.

The notes stay plain markdown, reviewed as today. After a refresh every file is cut at its headings,
long sections at paragraphs, bullets or table rows. Each piece keeps its file title and headings, so it
says which system and job it belongs to even when read alone.

Tags. system: the folder, plus every system the piece names. job: reboot, restart, install ... guessed
from the words. A person overrides the guess in the text, for a file or for one section:
    tags: job=reboot; system=ted,ag            (in the file header)
    <!-- tags: job=reboot; system=ted,ag -->   (under a heading)

Age. Nothing true at its time is thrown away: history answers why something was done. A mark says how far to trust it:
    <!-- status: older; now=notes/ted/feed.md; since=2026-12-02; why=the feed moved to another host -->
    <!-- status: uncertain; why=seen once, not repeated -->
in the file header (status: older; ...) it covers the file, right under a heading the section, above a paragraph that
paragraph. A record nobody can edit is marked from the note that corrects it:
    <!-- corrects: ABC-123; why=the cable was fine, the driver was at fault -->
With text=the words that are wrong, only the pieces that hold them are marked, not the whole record.
find() labels marked pieces, puts the current text first and brings it along when only the old one matched. Every
result shows its date. Newer is not taken to be right: a stale copy can carry the newer date.

find() keeps the kinds of match apart:
  exact    a ticket, IP, PV or file:line in the question is looked up, never compared by likeness
  tags     system filters the notes; other systems' pieces come back in a separate list, named as such
  meaning  rare words (BM25) and vectors (embed.py), merged by rank; the job tag moves a piece up
  shared   pages for every system (core/: how a change goes to production, how we migrate ...) have a list of
           their own. Beside a system's own words they always lose, and a job that turns into another kind of
           job needs a page that its first message gave no reason to name
  records  the other sources (records.py) are in the same index with a source and a date, in lists of their own, so
           a source of any size cannot push the notes out. Together they have one fixed room (ROOM), split between
           them evenly or by the weights the caller gives: more sources, or more in one, never make an answer longer
"""

import hashlib
import os
import pickle
import re
from array import array
from collections import Counter, defaultdict
from pathlib import Path

import confidence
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
ROOM = 5000                  # characters for all other sources together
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
STATUS = re.compile(r"<!--\s*status:\s*(older|uncertain)\b\s*;?\s*(.*?)\s*-->", re.I | re.S)
CORRECTS = re.compile(r"<!--\s*corrects:\s*([^;>]+?)\s*(?:;\s*(.*?)\s*)?-->", re.I | re.S)
COMMENT = re.compile(r"<!--.*?-->", re.S)
TAGLINE = re.compile(r"<!--\s*tags:\s*(.*?)\s*-->")
EXACT = re.compile(r"\b[A-Z][A-Z0-9]+-\d{2,6}\b|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[A-Za-z][\w]*(?::[\w.]+)+|\b[\w-]+\.(?:c|st|py|dat|def|db|cmd):\d+\b|\b[0-9a-f]{7,10}\b(?=\W|$)")


def _tags(text: str) -> dict:
    out = {}
    for part in text.split(";"):
        k, _, v = part.partition("=")
        if v.strip():
            out[k.strip().lower()] = {x.strip().lower() for x in v.split(",") if x.strip()}
    return out


def weights(text: str) -> dict:
    """faults=4, jira=1 -> {"faults": 4.0, "jira": 1.0}; anything else in the text is left out."""
    return {k.lower(): float(v) for k, v in re.findall(r"([\w-]+)\s*[=:]\s*(\d+(?:\.\d+)?)", text)}


def _fields(text: str) -> dict:
    """now=...; since=...; why=... (the last field may hold anything but a semicolon)"""
    return {k.strip().lower(): v.strip() for k, _, v in (x.partition("=") for x in text.split(";")) if v.strip()}


def _marked(text: str) -> list[tuple[str, dict | None]]:
    """A section's text in runs that share one status mark: [(text, mark or None)]."""
    out, at, first = [], 0, True
    for m in STATUS.finditer(text):
        before = text[at:m.start()]
        if before.strip():
            out.append((before, None))
            first = False
        mark = {"status": m[1].lower(), **_fields(m[2])}
        end = len(text) if first and not out else next((e.start() for e in re.finditer(r"\n\s*\n", text) if e.start() > m.end()), len(text))
        out.append((text[m.end():end], mark))
        at, first = end, False
        if end == len(text):
            break
    if text[at:].strip():
        out.append((text[at:], None))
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


class Words:
    """For each word, the pieces that hold it and how often, in three flat arrays: quick to keep on disk and to read."""

    def __init__(self, items: list[dict]):
        post: dict[str, tuple[array, array]] = defaultdict(lambda: (array("i"), array("f")))
        self.len = np.zeros(len(items), "float32")
        for i, p in enumerate(items):
            name = f"{p['home']} {p['path'][:-3]} " if p["source"] == NOTES else ""
            toks = lookup.words(f"{name}{p['where']} {p['text']}")
            self.len[i] = len(toks)
            for w, n in Counter(toks).items():
                post[w][0].append(i)
                post[w][1].append(n)
        self.at = {w: k for k, w in enumerate(post)}
        self.start = np.cumsum([0, *(len(i) for i, _ in post.values())])
        self.piece = np.concatenate([np.frombuffer(i, "int32") for i, _ in post.values()] or [np.zeros(0, "int32")])
        self.times = np.concatenate([np.frombuffer(n, "float32") for _, n in post.values()] or [np.zeros(0, "float32")])

    def get(self, word: str):
        k = self.at.get(word)
        return None if k is None else (self.piece[self.start[k]:self.start[k + 1]], self.times[self.start[k]:self.start[k + 1]])


def _record_items(path: Path) -> list[dict]:
    out = []
    for r in records.load([path]):
        where = f"{r['key']}: {r['title']}"
        for text in [r["text"].strip()] if r["cut"] else _cut(r["text"].strip()) or [""]:
            full = f"{where}\n{text}"
            out.append({
                "id": hashlib.sha256(f"{r['source']}\0{full}".encode()).hexdigest()[:8], "source": r["source"], "date": r["date"],
                "path": f"{r['source']}/{r['key']}", "where": where, "text": text, "home": "", "systems": r["systems"],
                "jobs": set(), "human": False, "mark": None, "fixes": [], "exact": {x.lower() for x in EXACT.findall(full)}})
    return out


def _kept(path: Path) -> Path:
    """Where the index of a source file is kept, beside the vectors. The name changes with the file and with this code."""
    code = b"".join(Path(m.__file__).read_bytes() for m in (lookup, records)) + Path(__file__).read_bytes()
    st = path.stat()
    return embed.CACHE / f"{path.name.split('.')[0]}-{hashlib.sha256(code + f'{st.st_size}:{st.st_mtime_ns}'.encode()).hexdigest()[:16]}.idx"


def ready() -> bool:
    """True if no source has to be indexed first (minutes for a few hundred thousand pieces, seconds when kept)."""
    return all(_kept(p).exists() for p in records.files())


def _source(path: Path) -> tuple[list[dict], Words]:
    """The pieces and words of one source file, from disk when nothing changed."""
    kept = _kept(path)
    try:
        return pickle.loads(kept.read_bytes())      # written below by this server, never fetched
    except Exception:      # noqa: BLE001  none yet, or cut short
        items = _record_items(path)
        got = items, Words(items)
        try:
            kept.parent.mkdir(parents=True, exist_ok=True)
            tmp = kept.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(pickle.dumps(got, protocol=5))
            tmp.replace(kept)
        except OSError as e:
            print(f"index of {path.name} not kept: {e}", flush=True)
        return got


class Passages:
    def __init__(self, docs: list[dict], sources: bool = True):
        names = {b["system"] for b in notes.briefings()}
        self.names = names
        name_rx = {s: re.compile(rf"(?<![\w-]){re.escape(s)}(?![\w-])", re.I) for s in names}
        self.items: list[dict] = []
        for d in docs:
            if d["path"].startswith("TEAM") or d["system"] == "" and not d["path"].startswith("core/"):
                continue
            filetags = _tags(str(d["meta"].get("tags", "")))
            st, _, more = str(d["meta"].get("status", "")).partition(";")
            filemark = {"status": st.strip().lower(), **_fields(more)} if st.strip().lower() in ("older", "uncertain") else None
            days = notes.line_dates(d["path"])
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
                body = TAGLINE.sub("", rest).strip()
                fixes = [(k.strip().lower(), _fields(m[2] or "")) for m in CORRECTS.finditer(body) for k in m[1].split(",")]
                for text, mark in [(t, k or filemark) for run, k in _marked(CORRECTS.sub("", body)) for t in _cut(run.strip())]:
                    full = f"{where}\n{text}"
                    also = {s for s, rx in name_rx.items() if rx.search(full)}
                    jobs = {j for j, rx in JOB_RX.items() if rx.search(full)}
                    self.items.append({
                        "id": hashlib.sha256(f"{d['path']}\0{full}".encode()).hexdigest()[:8], "source": NOTES, "date": _day(days, text), "mark": mark, "fixes": fixes,
                        "path": d["path"], "where": where, "text": text, "home": d["system"],
                        "systems": human.get("system") or ({d["system"]} | also) - {""},
                        "jobs": human.get("job") or jobs, "human": bool(human),
                        "exact": {x.lower() for x in EXACT.findall(full)}})
        self.parts = [(0, Words(self.items))]                # (first piece, its words), the notes first, then a part per source
        for path in records.files() if sources else []:
            items, words = _source(path)
            self.parts.append((len(self.items), words))
            self.items += items
        self.len = np.concatenate([w.len for _, w in self.parts])
        self.avg = float(self.len.mean()) if len(self.items) else 1.0
        self._link()
        self.trust = confidence.factors(confidence.load(), self.items) if confidence.ON else None
        self.vec = None                     # words answer at once; add_vectors() follows
        self.source = np.array([p["source"] for p in self.items])
        self.shared = np.array([p["path"].startswith(SHARED) for p in self.items], bool)
        self.by_exact: dict[str, list[int]] = defaultdict(list)
        for i, p in enumerate(self.items):
            for x in p["exact"]:
                self.by_exact[x].append(i)

    def texts(self) -> list[str]:
        return [f"{p['where']}\n{p['text']}" for p in self.items]

    def _link(self) -> None:
        """Old pieces point at the text that is current: their mark's now=, or the note that corrects the record."""
        files, keys = defaultdict(list), defaultdict(list)
        for i, p in enumerate(self.items):
            (files if p["source"] == NOTES else keys)[p["path"] if p["source"] == NOTES else p["path"].rpartition("/")[2].lower()].append(i)
        for i, p in enumerate(self.items):
            for key, f in p["fixes"]:
                said, at = f.get("text", ""), keys.get(key, [])
                if said:                          # only the pieces that hold these words, however the record is cut now
                    at = [at[n] for n in confidence.holding(said, [self.items[j]["text"] for j in at])]
                for j in at:
                    self.items[j]["mark"] = {"status": "older", "now": p["path"], "since": p["date"], **f, "at": [i]}
        for i, p in enumerate(self.items):
            if (m := p["mark"]) and "at" not in m and m.get("now"):
                path, _, head = m["now"].partition("#")
                m["at"] = [j for j in files.get(path.strip(), ()) if not self.items[j]["mark"] and head.strip().lower() in self.items[j]["where"].lower()]

    def current(self, i: int, scores: list) -> int | None:
        """The piece that holds the current text for an old one: of those its mark points at, the best for the question."""
        at = (self.items[i]["mark"] or {}).get("at") or []
        return max(at, key=lambda j: (sum(float(s[j]) / (float(s.max()) or 1) for s in scores), -j)) if at else None

    def left_behind(self, path: str, title: str, old: str, new: str, skip: set, most: int = 8) -> list[dict]:
        """Pieces of other files that may still say what an edit takes out. Searched with the sentences the edit
        removes, which finds twice as many as the new text does; a new file has only its own text to go by."""
        def cut(t: str) -> list[str]:
            return [x.strip() for x in re.split(r"(?<=[.;:])\s+|\n|\|", COMMENT.sub("", t)) if len(x.strip()) > 25]
        have, now = cut(old), set(cut(new))
        gone = [x for x in have if x not in now] if old else cut(new)
        if not gone:
            return []
        gone = sorted(gone, key=len, reverse=True)[:12]
        system = path.split("/")[-2] if path.startswith("notes/") else path.rpartition("/")[2][:-3]
        among = np.array([p["source"] == NOTES and p["path"] not in skip and not p["mark"] and (system in p["systems"] or system not in self.names)
                          for p in self.items])
        scores = [np.max([self._bm25(lookup.words(x)) for x in gone], 0)]
        if self.vec is not None:
            scores.append(np.max([self.vec @ embed.load().query(f"{title}\n{x}") for x in gone], 0))
        return [self.items[i] for i, _ in self._ranked(scores, among).most_common(most)]

    def add_vectors(self) -> None:
        """Slow the first time (every text once), quick after that."""
        if model := embed.load():
            model.refill()
            self.vec = model.passages(self.texts()) if self.items else None

    def _bm25(self, tokens: list[str]):
        n, out = len(self.items), np.zeros(len(self.items), "float32")
        for w in dict.fromkeys(tokens):
            got = [(at + g[0], g[1]) for at, part in self.parts if (g := part.get(w))]
            if got:
                i, f = np.concatenate([x for x, _ in got]), np.concatenate([x for _, x in got])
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
        if self.trust is not None:
            for i in rank:
                rank[i] *= float(self.trust[i])
        return rank

    def find(self, situation: str, systems: list[str] = (), job: str = "", have: set = frozenset(),
             budget: int = 18000, per_file: int = 4, pages: int = PAGES, sizes: dict | None = None) -> dict:
        """{"exact": [...], "shared": [...], "inside": [...], "outside": [...], "records": [...]}: whole passages, best first.

        pages: how many shared pages to name. 0 when the caller names them itself: no list of their own then,
        they are ranked with the other notes.
        sizes: weights that split ROOM between the other sources. One not named counts 1, and 0 leaves it out."""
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
        left = {"exact": budget // 4, "shared": SHARED_BUDGET, "inside": budget // 2, "outside": budget // 4, "records": 0}
        files, used = Counter(), set()

        def take(i: int, k: str) -> bool:
            p = self.items[i]
            now = self.current(i, scores) if p["mark"] else None
            if now is not None and self.items[now]["id"] not in used:      # the current text first, at the old one's place
                take(now, k)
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
        share = {s: (sizes or {}).get(s, 1) for _, s, _ in lists}
        if not sum(share.values()):
            share = dict.fromkeys(share, 1)
        for _, s, best in lists:
            left["records"] = int(ROOM * share[s] / sum(share.values()))
            for i in best:
                take(i, "records")
        return out


def fit(found: dict, size) -> None:
    """Drop the weakest passages until size() is within LIMIT: first of other systems, then of other sources."""
    while size() > LIMIT and len(found["outside"]) > 1:
        found["outside"].pop()
    while size() > LIMIT and len(found["records"]) > 1:       # the weakest of the source that holds the most
        most = Counter(p["source"] for p in found["records"]).most_common(1)[0][0]
        found["records"].pop(max(i for i, p in enumerate(found["records"]) if p["source"] == most))


def _day(days: tuple | None, text: str) -> str:
    """The newest date of the lines a piece was made from."""
    if not days:
        return ""
    return max((days[1].get(ln.strip(), "") for ln in text.splitlines() if ln.strip()), default="") or days[0]


def _state(p: dict) -> str:
    """One line above a piece that is not the last word."""
    if m := p["mark"]:
        said = "OLDER, kept for the history: don't act on it as if it were true now" if m["status"] == "older" else "UNCERTAIN: check it before you use it"
        return (f"**{said}.**" + (f" Since {m['since']}." if m.get("since") else "") + (f" Why: {m['why']}." if m.get("why") else "")
                + (f" Now: {m['now']}." if m.get("now") else "") + "\n")
    return ""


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
                    out.append(f"### [{p['id']}] {p['where']}\n({about})\n{_state(p)}{p['text']}")
                    continue
                tags = ",".join(sorted(p["systems"])) + " | " + ",".join(sorted(p["jobs"])) + (" (set by a person)" if p["human"] else "")
                out.append(f"### [{p['id']}] {p['where']}\n({p['path']}; {'written ' + p['date'] + '; ' if p['date'] else ''}{tags})\n{_state(p)}{p['text']}")
    return "\n\n".join(out) or "Nothing found."
