"""Passages: everything the KB holds, cut into self-contained pieces, each with an id, a category, tags and a vector.

One kind of thing. A piece comes from a note or from a record of another source (records.py); its category is the
name of where it came from (notes, faults, jira ...). Loading, ranking, the room in an answer, marks and the way a
piece is shown are the same for every category. A new category is a new file, no code.

The notes stay plain markdown, reviewed as today. After a refresh every file is cut at its headings,
long sections at paragraphs, bullets or table rows. Each piece keeps its file title and headings, so it
says which system and job it belongs to even when read alone.

Tags. system: what the source says (a note's folder, a record's systems), plus every system the piece names; a piece
with none belongs to every system. job: reboot, restart, install ... guessed from the words. A person overrides the
guess in a note's text, for a file or for one section:
    tags: job=reboot; system=ted,ag            (in the file header)
type: what kind of text it is: a category of the site's list (categories.py). The session that saves a note chooses it, for the
file or a section, because it knows the whole job:   tags: type=recovery; system=ted; touches=ag; job=reboot
touches: systems the text only mentions or has an effect on, beside those it is about (system).
from: where a text came from before it was a note, e.g. from=scratch-pad (pad.py). It is shown with the piece, and changes nothing in the search.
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

find():
  exact    a ticket, IP, PV or file:line in the question is looked up, never compared by likeness
  meaning  rare words (BM25) and vectors (embed.py), merged by rank within each category; the job tag moves a piece up
  tags     the asked systems' pieces and the others each have places of their own in a category's ranking; another
           system's pieces get at most a third of the category's room and are named as such
  room     one room for an answer, split between the categories evenly or by the weights the caller gives (sizes),
           so a category of any size cannot push another out, and more categories never make an answer longer.
           The session sets the weights in every call, for what it needs then; the tools refuse a call without them.
           What a category does not use goes to the others
"""

import hashlib
import os
import pickle
import re
from array import array
from collections import Counter, defaultdict
from pathlib import Path

import categories
import confidence
import embed
import lookup
import multi
import notes
import progress
import numpy as np
import records
import short_forms

TARGET, MAX = 700, 1500      # characters: join pieces up to TARGET, cut above MAX
EVERY = 2                    # in each category, files that belong to every system (no system tag) that get one passage first
PER_FILE = int(notes.number("KB_PER_FILE", 6))      # passages one file or record may give to an answer. Measured 2026-12-28: 4 shows 213 of 339 points, 6 220, 12 221
OTHER = 1 / 3                # the part of a category's room that another system's pieces may use
DEEP = 200                   # pieces each of the two searches may put forward in each category
MATCH = notes.number("KB_MATCH", 8)     # room by match: the weight the session gave a category is multiplied by (the category's
#                                         best match / the best match of any category) ** MATCH. off: the session's weights
#                                         stand exactly as given. Measured 2026-12-28 with 8: 234 against 221 of 339 points
LIMIT = int(notes.number("KB_LIMIT", 24000))     # characters of one answer, warnings included; with KB_CHUNKS, CAP + 3000
ROOM = int(notes.number("KB_ROOM", 22000))       # characters of passages in one answer, for all categories together
# One ranking over everything, with a guaranteed minimum per bucket (find_one). off: a fixed room per category.
# buckets x minimum is the breadth of an answer; what is left of the return size goes to the best hits wherever they are.
ONE = os.environ.get("KB_ONE_RANKING", "off").strip().lower() == "on"
SIZE = int(notes.number("KB_FIRST", 8000))       # the return size BUCKETS is meant for; a smaller answer has fewer
BUCKETS_BY = os.environ.get("KB_BUCKETS_BY", "source").strip().lower()     # category (categories.py), type (records.types), source,
#                                                                            tags (systems and sources) or off
BUCKETS_BY = "fits" if BUCKETS_BY == "category" else BUCKETS_BY      # "fits": the categories a passage fits, the best first
BUCKETS = int(notes.number("KB_BUCKETS", 7))
SYSTEM_BUCKETS = int(notes.number("KB_SYSTEM_BUCKETS", 0))      # beside them: one more for each of the best systems not shown yet
BUCKET_MIN = int(notes.number("KB_BUCKET_MIN", 700))
# By number of passages instead of characters: each passage whole, none left out for being long. 0: by characters.
CHUNKS = int(notes.number("KB_CHUNKS", 0))                      # passages in a first search
MORE_CHUNKS = int(notes.number("KB_MORE_CHUNKS", 8))            # ... in each follow-up
BUCKET_CHUNKS = int(notes.number("KB_BUCKET_CHUNKS", 1))        # ... that each bucket is sure of
BUCKET_SHAPE = [float(x) for x in os.environ.get("KB_BUCKET_SHAPE", "").replace(",", " ").split()]       # graded: "4,3,2" gives the
#                                                 best-matching bucket 4 times BUCKET_CHUNKS (or BUCKET_MIN), the next 3, then 2; the others once
CAP = int(notes.number("KB_CAP", 45000))        # with KB_CHUNKS: characters where a search stops taking more. Only a safety net: Claude Code
#                                                 gave results of 48,500 characters whole and put those of 63,000 in a file (seen in December 2026)
EXACT_SHARE = notes.number("KB_EXACT_SHARE", 0.2)               # the part of an answer that exact mentions (a key, a file) may use
JOB_BOOST = notes.number("KB_JOB_BOOST", 0.25)                  # a passage for the job the session named is raised by this share
CONSIDERED = int(notes.number("KB_CONSIDERED", 3000))           # best passages looked at, for the buckets and the rest
BUCKET_BEST = os.environ.get("KB_BUCKET_BEST", "off").strip().lower() == "on"                # a bucket's best passage is taken even if it is longer than BUCKET_MIN
BUCKET_GOOD = notes.number("KB_BUCKET_GOOD", 0)                # a bucket gets its room only if its best passage has this share of the top score
BUCKET_SHARED = os.environ.get("KB_BUCKET_SHARED", "off").strip().lower() == "on"            # a passage already taken counts in each of its buckets
BUCKET_NAMED = notes.number("KB_BUCKET_NAMED", 0)              # inside a bucket, a passage of a system the session named is raised by this share
TOUCHES = notes.number("KB_TOUCHES", 0)                        # a system a passage only touches counts this much of one it is about, 0 to 1
SIZES_BY = os.environ.get("KB_SIZES_BY", "source").strip().lower()       # type: the session's sizes raise a type of text as well as a source
KIND_OF = {"faults": "faults", "logs": "logs", "tickets": "jira", "manuals": "manuals", "procedures": "quickfix", "notes": "notes"}
BOOST = notes.number("KB_BOOST", 0.1)
BUCKET_BOOST = notes.number("KB_BUCKET_BOOST", 0)              # what the session asked for (its sizes and systems) makes a bucket larger, not only its passages higher
BUCKET_POOL = notes.number("KB_BUCKET_POOL", 0)                # this share of an answer goes to the buckets by how well each matches, at least one passage each
REPEATS = os.environ.get("KB_REPEATS", "on").strip().lower()  # a text copied from page to page: on = every copy may show; once = one copy, if the words are
#                                                 the same; dates = also when only dates and numbers differ; 0.5 to 1 = also when this share of the words is the same
FITS = [float(x) for x in os.environ.get("KB_BUCKET_FITS", "1").replace(",", " ").split()]         # KB_BUCKETS_BY=category: what a passage counts in its main
#                                                 bucket, in its second, its third; as many buckets for a passage as there are numbers
GRADES = [float(x) for x in os.environ.get("KB_BUCKET_GRADES", "1,1,1").replace(",", " ").split()]       # and by how well it fits: 3 (what it is about),
#                                                 2 (a good part of it), 1 (touches it)
DAY = re.compile(r"^(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|mon|tue|wed|thu|fri|sat|sun)[a-z]*$")
RATIO = notes.number("KB_RATIO", 0.9)            # 0: word search only, 1: meaning only
MULTI = notes.number("KB_MULTI", 1)              # meaning by multi.py; off, or without its model: by embed.py, and then RATIO is at most 0.5,
#                                                  which is best for it (test of 2026-12-29)
NONE = frozenset()
NOTES = "notes"              # the category of the pieces cut from the notes repo. Searching treats it as any other;
                             # the name is used only where a person's edit is concerned (submit check, corrections): notes can be edited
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


def sections(title: str, meta: dict, body: str):
    """A note's sections: (title and headings, text without its tag line, the tags a person or session gave it)."""
    filetags, trail = _tags(str(meta.get("tags", ""))), []
    for sec in re.split(r"(?m)^(?=#{1,4} )", body):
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
        yield " > ".join([title, *trail]), TAGLINE.sub("", rest).strip(), {**filetags, **(_tags(own[1]) if own else {})}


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
            toks = lookup.words(f"{p['home']} {p['path'].removesuffix('.md')} {p['where']} {p['text']}")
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


def _names_rx(names) -> re.Pattern | None:
    return re.compile(rf"(?<![\w-])(?:{'|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True))})(?![\w-])", re.I) if names else None


def _piece(source: str, path: str, where: str, text: str, date: str, home: str, systems: set, names: re.Pattern | None,
           human: dict | None = None, mark: dict | None = None, fixes: list | None = None) -> dict:
    """One piece, made the same way whatever it was cut from."""
    full, human = f"{where}\n{text}", human or {}
    also = {x.lower() for x in names.findall(full)} if names else set()
    return {"id": hashlib.sha256(f"{path}\0{full}".encode()).hexdigest()[:8],
            "source": source, "type": min(human.get("type", ()), default=""), "date": date, "path": path, "where": where, "text": text, "home": home,
            "systems": human.get("system") or (set(systems) | also) - {""}, "touches": human.get("touches", set()),
            "jobs": human.get("job") or {j for j, rx in JOB_RX.items() if rx.search(full)},
            "human": bool(human.keys() - {"from", "type"}), "from": sorted(human.get("from", ())),
            "mark": mark, "fixes": fixes or [], "exact": {x.lower() for x in EXACT.findall(full)}}


def _record_items(path: Path, names: re.Pattern | None = None) -> list[dict]:
    out = []
    for r in records.load([path]):
        where = f"{r['key']}: {r['title']}"
        for text in [r["text"].strip()] if r["cut"] else _cut(r["text"].strip()) or [""]:
            out.append(_piece(r["source"], f"{r['source']}/{r['key']}", where, text, r["date"], "", r["systems"], names))
    return out


def _kept(path: Path) -> Path:
    """Where the index of a source file is kept, beside the vectors. The name changes with the file, this code and the systems' names."""
    code = b"".join(Path(m.__file__).read_bytes() for m in (lookup, records)) + Path(__file__).read_bytes()
    code += ",".join(sorted(b["system"] for b in notes.briefings())).encode()
    st = path.stat()
    return embed.CACHE / f"{path.name.split('.')[0]}-{hashlib.sha256(code + f'{st.st_size}:{st.st_mtime_ns}'.encode()).hexdigest()[:16]}.idx"


def ready() -> bool:
    """True if no source has to be indexed first (minutes for a few hundred thousand pieces, seconds when kept)."""
    return all(_kept(p).exists() for p in records.files())


def _source(path: Path, names: re.Pattern | None = None) -> tuple[list[dict], Words]:
    """The pieces and words of one source file, from disk when nothing changed."""
    kept = _kept(path)
    try:
        return pickle.loads(kept.read_bytes())      # written below by this server, never fetched
    except Exception:      # noqa: BLE001  none yet, or cut short
        progress.say(f"indexing by words: {path.name}")
        items = _record_items(path, names)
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
    forms = None                            # acronyms (short_forms.py), only with multi-vector and KB_SHORT_FORMS

    def __init__(self, docs: list[dict], sources: bool = True):
        self.names = {b["system"] for b in notes.briefings()}
        names = _names_rx(self.names)
        self.items: list[dict] = []
        for d in docs:
            if d["path"].startswith("TEAM") or d["system"] == "" and not d["path"].startswith("core/"):
                continue
            st, _, more = str(d["meta"].get("status", "")).partition(";")
            filemark = {"status": st.strip().lower(), **_fields(more)} if st.strip().lower() in ("older", "uncertain") else None
            days = notes.line_dates(d["path"])
            for where, body, human in sections(d["title"], d["meta"], d["body"]):
                fixes = [(k.strip().lower(), _fields(m[2] or "")) for m in CORRECTS.finditer(body) for k in m[1].split(",")]
                for text, mark in [(t, k or filemark) for run, k in _marked(CORRECTS.sub("", body)) for t in _cut(run.strip())]:
                    self.items.append(_piece(NOTES, d["path"], where, text, _day(days, text), d["system"], {d["system"]}, names, human, mark, fixes))
        self.parts = [(0, Words(self.items))]                # (first piece, its words): one part per file that pieces came from
        for path in records.files() if sources else []:
            items, words = _source(path, names)
            self.parts.append((len(self.items), words))
            self.items += items
        self.len = np.concatenate([w.len for _, w in self.parts])
        self.avg = float(self.len.mean()) if len(self.items) else 1.0
        self._link()
        self.trust = confidence.factors(confidence.load(), self.items) if confidence.ON else None
        self.vec = None                     # words answer at once; add_vectors() follows
        self.many = None                    # the same for multi.py
        self.source = np.array([p["source"] for p in self.items])
        self.categories = categories.load() if ONE and BUCKETS_BY == "fits" else None
        self.unread = self.categories.put(self.items) if self.categories else []
        types = records.types()             # not kept in the index: a corrected type counts at the next load
        for p in self.items:
            p["type"] = p["type"] or types.get(p["path"]) or types.get(p["source"]) or p["source"]
        self.by_exact: dict[str, list[int]] = defaultdict(list)
        for i, p in enumerate(self.items):
            for x in p["exact"]:
                self.by_exact[x].append(i)

    def texts(self) -> list[str]:
        return [f"{p['where']}\n{p['text']}" for p in self.items]

    def _link(self) -> None:
        """Old pieces point at the text that is current: their mark's now=, or the note that corrects the record."""
        files, keys = defaultdict(list), defaultdict(list)      # by whole path (now=), and by its last part (corrects:)
        for i, p in enumerate(self.items):
            files[p["path"]].append(i)
            keys[p["path"].rpartition("/")[2].lower()].append(i)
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

    def untagged(self, path: str, old: str, new: str, own: set) -> list[str]:
        """What is wrong with the tags of the sections an edit adds or changes; none without a category list. Sections left alone
        are not asked about: they keep what was read of them. A changed text is a new passage, the old reading is gone."""
        def cut(text: str) -> list:
            meta, body = notes._header(text)
            return list(sections(str(meta.get("title") or path), meta, body))
        before, out, known = cut(old), [], self.names | own
        for where, body, tags in cut(new) if self.categories else ():
            if not COMMENT.sub("", body).strip() or (where, body, tags) in before:
                continue
            kind = tags.get("type", set())
            if len(kind) != 1 or not kind <= set(self.categories.names):
                out.append(f"{path}, \"{where}\": " + (f"type={','.join(sorted(kind))} is not one category of the list" if kind else "no type"))
            for tag, may in (("system", known), ("touches", known), ("job", set(JOBS))):
                if odd := tags.get(tag, set()) - may:
                    out.append(f"{path}, \"{where}\": {tag}={','.join(sorted(odd))} is not known; use one of {', '.join(sorted(may))}, or leave {tag} out")
        return out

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
            if self.categories:
                self.categories.near(self.items, self.unread, self.vec)
        if ONE and MULTI and self.items and (model := multi.load()):
            if short_forms.ON:
                self.forms = short_forms.ShortForms(self.items)
                print(f"short forms: {len(self.forms.of)} names", flush=True)
            try:
                self.many = model.passages(self.texts(), self.source)
            except OSError as e:                # the files can't be written (another process holds them, a full disk): one vector per passage
                print(f"multi-vector left out until the next index: {type(e).__name__}: {e}", flush=True)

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

    def scores(self, text: str) -> list:
        out = [self._bm25(lookup.words(text))]
        if self.vec is not None:
            out.append(self.vec @ embed.load().query(text))
        return out

    def systems(self, text: str, top: int = 10) -> dict:
        """{system: (score, [paths])}: the systems that the best pieces of every category are tagged with, for these words."""
        scores, out = self.scores(text), {}
        for c in sorted(set(self.source.tolist())):
            for i, r in self._ranked(scores, self.source == c).most_common(top):
                tagged = self.items[i]["systems"] & self.names
                for s in tagged:
                    score, why = out.setdefault(s, [0.0, []])
                    out[s][0] = score + r / len(tagged)
                    if self.items[i]["path"] not in why:
                        why.append(self.items[i]["path"])
        return out

    def unknown(self, text: str) -> list[str]:
        """The words that no piece of any category holds."""
        return [w for w in dict.fromkeys(lookup.words(text)) if not any(part.get(w) for _, part in self.parts)]

    def find(self, situation: str, systems: list[str] = (), job: str = "", have: set = frozenset(),
             budget: int = ROOM, per_file: int = PER_FILE, sizes: dict | None = None, count: int = 0) -> dict:
        """{"exact": [...], "<category>": [...], ...}: whole passages, best first; the categories in the order of their best match.

        sizes: weights that split the room between the categories. One not named counts 1; 0 leaves it out. No category
        has a weight of its own here: the caller says what it needs."""
        if ONE:
            return self.find_one(situation, systems, job, have, budget, per_file, sizes, count)
        scores = self.scores(situation)
        want = {s.lower() for s in systems if s}
        mine = np.array([not p["systems"] or bool(want & p["systems"]) for p in self.items], bool) if want else None
        ranks = {}
        for c in sorted(set(self.source.tolist())):
            rank = self._ranked(scores, self.source == c, mine)
            for i in rank:
                if job and job in self.items[i]["jobs"]:
                    rank[i] *= 1.25
            if rank:
                ranks[c] = rank
        order = sorted(ranks, key=lambda c: (-max(ranks[c].values()), c))
        out = {"exact": [], **{c: [] for c in order}}
        left = {"mine": 0, "other": 0}
        files, used = Counter(), set()

        def take(i: int, k: str, room: str = "mine") -> bool:
            p = self.items[i]
            now = self.current(i, scores) if p["mark"] else None
            if now is not None and self.items[now]["id"] not in used:      # the current text first, at the old one's place
                take(now, k, room)
            size = len(p["text"]) + len(p["where"])
            if p["id"] in have or p["id"] in used or files[p["path"]] >= per_file or size > left[room]:
                return False
            left[room] -= size
            files[p["path"]] += 1
            used.add(p["id"])
            out.setdefault(self.items[i]["source"] if k != "exact" else k, []).append(p)
            return True

        def fill(c: str, room: int) -> int:
            """Give a category this much room; return what it did not use. Another system's pieces: a third at most."""
            left["mine"], left["other"] = room, int(room * OTHER) if want else room
            named = set()
            for i, _ in ranks[c].most_common():           # beside a system's own words a page for every system always loses
                if len(named) >= EVERY:
                    break
                if not self.items[i]["systems"] and self.items[i]["path"] not in named and take(i, c):
                    named.add(self.items[i]["path"])
            for i, _ in ranks[c].most_common():
                if mine is None or mine[i]:
                    take(i, c)
                else:
                    before = left["other"] = min(left["other"], left["mine"])
                    take(i, c, "other")
                    left["mine"] -= before - left["other"]
            return left["mine"]

        asked = {x.lower() for x in EXACT.findall(situation)}
        hits = {i for x in asked for i in self.by_exact.get(x, ())}
        # the piece whose own name was asked for, then those that mention it, best first
        left["mine"] = budget // 5
        for i in sorted(hits, key=lambda i: (self.items[i]["path"].rpartition("/")[2].lower().removesuffix(".md") not in asked,
                                             -ranks.get(self.items[i]["source"], {}).get(i, 0), i)):
            take(i, "exact")
        room = budget - budget // 5 + left["mine"]
        share = {c: (sizes or {}).get(c, 1) for c in order}
        if not sum(share.values()):
            share = dict.fromkeys(share, 1)
        # Room by match, one rule for every category: one that matches the situation badly gives room to those that
        # match it well. The match is the category's best raw score over the best of any, the mean of the two searches.
        near = [{c: float(np.where(self.source == c, s, 0).max()) for c in order} for s in scores]
        match = {c: sum(n[c] / (max(n.values()) or 1) for n in near) / len(near) for c in order}
        if MATCH and sum(share[c] * match[c] ** MATCH for c in order):
            share = {c: share[c] * match[c] ** MATCH for c in order}
        spare = sum(fill(c, int(room * share[c] / sum(share.values()))) for c in order if share[c])
        for c in order:                                   # what one did not use, to the others, the best match first
            if share[c] and spare > 0:
                spare = fill(c, spare)
        return {k: v for k, v in out.items() if v or k == "exact"}

    def find_one(self, situation: str, systems=(), job: str = "", have=frozenset(), budget: int = ROOM,
                 per_file: int = PER_FILE, sizes: dict | None = None, count: int = 0) -> dict:
        """One ranking for all: (1 - RATIO) x words + RATIO x meaning, each search on a 0 to 1 scale of its own, so that
        neither counts more only because its numbers are larger. The session's sizes and systems raise what they name by up
        to BOOST. Each bucket first takes BUCKET_MIN of its best passages, then the best of all fill the rest.
        With count, room is counted in passages: count in all, BUCKET_CHUNKS per bucket, and CAP characters as the safety net."""
        def scale(s, low: float):
            return np.clip((s - low) / max(float(s.max()) - low, 1e-9), 0, 1)
        if self.many is not None:
            meaning = multi.load().scores(situation, self.many)
            if self.forms and (short := self.forms.shorten(situation)) != situation:     # also with the acronyms in place of the names
                other = multi.load().scores(short, self.many)
                meaning = np.maximum(*(scale(s, float(np.median(s))) for s in (meaning, other)))
            scores = [self._bm25(lookup.words(situation)), meaning]
        else:
            scores = self.scores(situation)
        ratio = RATIO if self.many is not None else min(RATIO, 0.5)
        part = min(1, count / CHUNKS if count and CHUNKS else 1 if count else budget / SIZE)      # a smaller answer has fewer buckets
        buckets = round(BUCKETS * part)
        least, enough = (BUCKET_CHUNKS, 1) if count else (BUCKET_MIN, 150)       # a bucket's room; less than enough is no room
        both = scale(scores[0], 0.0)
        if len(scores) > 1:
            both = (1 - ratio) * both + ratio * scale(scores[1], float(np.median(scores[1])))
        if self.trust is not None:
            both = both * self.trust
        want = {s.lower() for s in systems if s} & self.names
        near = None
        if BOOST or BUCKET_BOOST:
            most = max([(sizes or {}).get(c, 1) for c in set(self.source.tolist())] + [1e-9])
            near = np.array([(sizes or {}).get(c, 1) / most for c in self.source.tolist()])
            if SIZES_BY == "type":
                kind = [(sizes or {}).get(KIND_OF.get(p["type"], "gdocs"), 1) / most for p in self.items]
                near = np.maximum(near, kind)
            if want:
                near = (near + np.array([1 if want & p["systems"] else TOUCHES * bool(want & p.get("touches", NONE)) for p in self.items])) / 2
            both = both * (1 + BOOST * near)
        if job:
            both = both * np.where([job in p["jobs"] for p in self.items], 1 + JOB_BOOST, 1)
        none = {c for c, w in (sizes or {}).items() if w == 0}          # left out, also from the buckets; exact mentions stay
        ranked = np.where(np.isin(self.source, list(none)), 0, both) if none else both
        top = [i for i in np.argsort(-ranked, kind="stable")[:CONSIDERED].tolist() if ranked[i] > 0]
        systems_of = {i: self.items[i]["systems"] & self.names for i in top}
        asked_for = want
        if BUCKETS_BY == "type/asked" and not want:             # no system named: those most common among the best passages
            guess = Counter()
            for n, i in enumerate(top[:20]):
                for t in systems_of[i]:
                    guess[t] += 1 / (10 + n)
            asked_for = {t for t, _ in guess.most_common(2)}

        def labels(i: int) -> set:
            p = self.items[i]
            if BUCKETS_BY == "type/system":
                return {f"{p['type']}/{s}" for s in systems_of[i] or [""]}
            if BUCKETS_BY == "type/asked":        # what is about the systems asked for has buckets of its own
                return {p["type"] + ("/asked" if asked_for & (systems_of[i] | (p.get("touches", NONE) if TOUCHES else NONE)) else "")}
            if BUCKETS_BY == "fits":              # the buckets it fits, the best first
                return set(list(p.get("fits", [p["type"]]))[:len(FITS)])          # fits: names, or {name: 3, 2 or 1}; empty: no bucket
            if BUCKETS_BY == "types":             # a passage may be of a second type; it counts once
                return {p["type"], p.get("also") or p["type"]}
            if BUCKETS_BY == "type+system":
                return {p["type"], *systems_of[i]}
            return {p["type"]} if BUCKETS_BY == "type" else {p["source"], *systems_of[i]}
        tags = {i: labels(i) for i in top}

        def fit_of(i: int, t: str) -> float:
            """What a passage counts in this bucket: most in its main one."""
            fits = self.items[i].get("fits") if BUCKETS_BY == "fits" else None
            if not fits or t not in list(fits)[:len(FITS)]:
                return 1
            return FITS[list(fits).index(t)] * (GRADES[3 - fits[t]] if isinstance(fits, dict) else 1)
        used, files, got, left, cap = set(), Counter(), {}, count or budget, CAP
        once = "" if REPEATS in ("on", "") else REPEATS if REPEATS in ("once", "dates") else float(REPEATS)

        def words_of(p: dict) -> tuple:
            """The words that make two texts copies of each other, and as a set where a share of them is enough."""
            words = re.findall(r"\w+", p["text"].lower())
            bare = [w for w in words if not any(c.isdigit() for c in w) and not DAY.match(w)] if once != "once" else words
            bare = bare if len(bare) >= 12 else words                 # a short text without its numbers says too little
            return " ".join(bare), frozenset(bare) if isinstance(once, float) and len(bare) >= 12 else None

        def copied(same: tuple) -> bool:
            return any(same[0] == s[0] or same[1] and s[1] and len(same[1] & s[1]) >= once * len(same[1] | s[1]) for s in seen)
        seen = [words_of(self.items[i]) for i in top if self.items[i]["id"] in have] if once else []

        def cost(p: dict) -> int:
            return 1 if count else len(p["text"]) + len(p["where"])

        def take(i: int, room: int, key: str = "") -> int:
            """Take a passage if it fits; return the room used. The current text first, at an old one's place."""
            nonlocal left, cap
            p, spent = self.items[i], 0
            now = self.current(i, scores) if p["mark"] else None
            if now is not None and self.items[now]["id"] not in used:
                spent = take(now, room, key)
            size = cost(p)
            if p["id"] in have or p["id"] in used or files[p["path"]] >= per_file or size > min(room - spent, left):
                return spent
            if once:
                if copied(same := words_of(p)):
                    return spent
                seen.append(same)
            if count:
                cap -= len(p["text"]) + len(p["where"])
                if cap < 0:                       # the safety net: stop here, rather than look for shorter ones further down
                    left = 0
                    return spent
            used.add(p["id"])
            files[p["path"]] += 1
            left -= size
            got.setdefault(key or p["source"], []).append((float(both[i]), p))
            return spent + size

        asked = {x.lower() for x in EXACT.findall(situation)}
        room = int(left * EXACT_SHARE)
        for i in sorted({i for x in asked for i in self.by_exact.get(x, ())}, key=lambda i: (
                self.items[i]["path"].rpartition("/")[2].lower().removesuffix(".md") not in asked, -both[i], i)):
            room -= take(i, room, "exact")
        if BUCKETS_BY != "off":
            common = Counter()
            for n, i in enumerate(top[:60]):
                for t in tags[i]:
                    common[t] += fit_of(i, t) * (1 + BUCKET_BOOST * float(near[i]) if BUCKET_BOOST else 1) / (10 + n)
            if BUCKETS_BY == "tags":
                names = [t for t, _ in common.most_common()]
            else:                                 # also those with nothing among the best 60: they are the ones that get drowned out
                every = set(self.source.tolist()) - none if BUCKETS_BY == "source" else {t for i in top for t in tags[i]}
                names = sorted(every, key=lambda c: (-common[c], c))

            def fill(t: str, of: dict, times: float = 1) -> None:
                room, mine = least * times, [i for i in top if t in of[i]][:150]
                if BUCKET_NAMED and want or BUCKETS_BY == "fits":
                    mine.sort(key=lambda i: -ranked[i] * fit_of(i, t) * (1 + BUCKET_NAMED * bool(want & systems_of[i])))
                if not mine or ranked[mine[0]] < BUCKET_GOOD * ranked[top[0]]:
                    return
                for n, i in enumerate(mine):
                    if room < enough:
                        break
                    if self.items[i]["id"] not in used:
                        room -= take(i, left if BUCKET_BEST and n == 0 else room)
                    elif BUCKET_SHARED:
                        room -= cost(self.items[i])
            total = sum(common[t] for t in names[:buckets])
            for n, t in enumerate(names[:buckets]):
                if BUCKET_POOL and total:
                    fill(t, tags, max(1, round(BUCKET_POOL * (count or budget) * common[t] / total / least)))
                    continue
                times = BUCKET_SHAPE[n] if n < len(BUCKET_SHAPE) else 1
                fill(t, tags, max(1, round(times * part)) if times > 1 else times)
            if SYSTEM_BUCKETS:
                common = Counter()
                for n, i in enumerate(top[:60]):
                    for t in systems_of[i]:
                        common[t] += 1 / (10 + n)
                more = round(SYSTEM_BUCKETS * part)
                for t, _ in common.most_common():
                    if more and not any(t in p["systems"] for v in got.values() for _, p in v):
                        fill(t, systems_of)
                        more -= 1
        for i in top:
            if left < enough:
                break
            take(i, left)
        out = {"exact": [p for _, p in got.pop("exact", [])]}
        for c in sorted(got, key=lambda c: -max(s for s, _ in got[c])):
            out[c] = [p for _, p in sorted(got[c], key=lambda x: -x[0])]
        return out


def other(p: dict, systems) -> bool:
    """True if the piece is tagged, and for none of these systems."""
    want = {s.lower() for s in systems if s}
    return bool(want and p["systems"] and not want & p["systems"])


def fit(found: dict, size, systems=()) -> None:
    """Drop the weakest passages until size() is within the limit: from the category that holds the most, another system's first."""
    limit = max(LIMIT, CAP + 3000) if ONE and CHUNKS else LIMIT
    while size() > limit:
        chars = {k: sum(len(p["text"]) + len(p["where"]) for p in v) for k, v in found.items() if k != "exact" and len(v) > 1}
        if not chars:
            break
        v = found[max(chars, key=chars.get)]
        v.pop(max((i for i, p in enumerate(v) if other(p, systems)), default=len(v) - 1))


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


HEAD = ("Each passage: [id], where it is from, then (path; date; systems | jobs). Only notes are reviewed; everything else is "
        "what was written at the time: where it disagrees with a note, or you will act on it, check the source.")


def show(found: dict, systems: list[str]) -> str:
    """The passages as text, each with its id, file and tags, in one form for every category."""
    who = " or ".join(systems)
    out = []
    for k, ps in found.items():
        if ps:
            out.append("## Exact matches (ticket, address, PV or code line you named)" if k == "exact" else f"## {k}: closest in meaning")
            for p in ps:
                tags = ",".join(sorted(p["systems"])) + " | " + ",".join(sorted(p["jobs"])) + (" (set by a person)" if p["human"] else "") + (f" | from: {','.join(p['from'])}" if p["from"] else "")
                apart = f"**ANOTHER SYSTEM, not tagged {who}: check that it applies.**\n" if other(p, systems) else ""
                out.append(f"### [{p['id']}] {p['where']}\n({p['path']}; {p['date'] or 'no date'}; {tags})\n{apart}{_state(p)}{p['text']}")
    return HEAD + "\n\n" + "\n\n".join(out) if out else "Nothing found."
