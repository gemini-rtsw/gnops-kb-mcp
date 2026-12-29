"""The scratch pad: short-term memory that all sessions of one person share. Written by sessions, for sessions.

It lives in the server that person runs, on a workstation or a laptop, and is private to them: it is never sent anywhere.
What everybody shares is the KB.

What one session found out, was told, tried or is busy with reaches the others while they work, and comes back to a
session whose context was compacted. An entry is a plain chunk of text. There are no kinds of entry: one set of rules
for all of them.

Not the KB. It has a file of its own (KB_DATA/pad.sqlite), no git, no history, and is never in the search results.
What is worth keeping goes into the KB as a normal proposal (submit_notes with pad_entries), tagged from=scratch-pad there.

How a session gets it. Nobody has to remember to look: get_core ends with the pad, and later answers carry a short
notice when something changed. The server knows what a session has had from its core key: every reading of the core
hands out a key of its own (tag below). A compacted session reads the core again, gets a new key, and the whole pad.

Room. The pad never takes room from the KB's results; a notice comes after them. WHOLE is all that one showing of the
pad may take, titles and the "more" line included, NOTICE all of a notice, and TOTAL everything a session gets without
asking for it, per reading of the core. What does not fit stays on the pad, is counted, and is found with pad().

Not a place for decisions. An entry is what a session wrote: a finding, an idea, work under way. A session once wrote its own idea down as
something the person had decided, and others repeated it. So an entry that says a person approved or decided something is refused, unless
those are the person's words in quotation marks; and every reader is told that nothing here is a yes.

An entry leaves the pad when the proposal that covers it is merged, or when a session clears it and says why. Never by
age. A text that changed after it was put in a proposal stays.
"""

import math
import os
import re
import secrets
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager

import embed
import lookup
import notes
import numpy as np

FILE = notes.DATA / "pad.sqlite"
WHOLE, NOTICE, TOTAL = 4000, 300, 12000     # characters
ENTRY = 1500                                # one entry, as long as a passage of the KB may be
TITLE = 110
CLAIM = 3600                                # seconds one session has for a distilling before another may take it
TAG = 6                                     # characters a key of one's own is longer by
ON = os.environ.get("KB_PAD", "on").strip().lower() != "off"
SOURCE = "scratch-pad"                      # the tag from=... that a distilled text carries in the notes
MARK = "[scratch pad]"                      # begins everything the pad adds to an answer
LOGIN = re.compile(r"(?i)\b(pass(word|wd|phrase|code)?|pwd|pw)\b\W{0,3}(is|was|are|to|now)?\W{0,3}(?=\S*\d)(?=\S*[a-z])\S{6,}")


QUOTED = re.compile(r'"[^"\n]+"|\u201c[^\u201d\n]+\u201d')
VERDICT = re.compile(r"(?i)\b(approv(ed|es|al)|sign(ed|s)?[- ]?off|decided|decisions?|agreed|go-?ahead|green light|ok'?d|said (yes|ok)|(gave|got|has|have) (the|their|his|her|a|an) (ok|go|yes))\b")
OPEN = re.compile(r"(?i)\b(not|no|none|nothing|never|nobody|nor|whether|could|should|would|may|might|to be|without|needs?|awaits?|wait(s|ing)?|until|before|if|asks?|un\w+|pending|n't)\b|n't\b")


def _verdict(text: str) -> bool:
    """True if it says that someone approved or decided something, in other words than quoted ones. "Not approved yet" is fine."""
    for part in re.split(r"[.;!?](?:\s|$)|\n", QUOTED.sub("", text)):
        if (m := VERDICT.search(part)) and not OPEN.search(part[max(0, m.start() - 50):m.end() + 25]):
            return True
    return False


class Refused(ValueError):
    """The pad was not changed; the text says why and what to do."""


@contextmanager
def _db():
    """One write at a time, whole or not at all."""
    if not FILE.exists():
        FILE.touch(mode=0o600)                          # its owner's only; SQLite gives its journal the same mode
    con = sqlite3.connect(FILE, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA secure_delete=ON")          # a cleared text is overwritten in the file
        con.execute("BEGIN IMMEDIATE")
        con.execute("CREATE TABLE IF NOT EXISTS entry (id TEXT PRIMARY KEY, rev INT, seq INT, at TEXT, who TEXT, tag TEXT, "
                    "text TEXT, branch TEXT, branch_rev INT, model TEXT, vec BLOB)")
        con.execute("CREATE TABLE IF NOT EXISTS reader (tag TEXT PRIMARY KEY, seen INT, used INT, stopped INT, at REAL)")
        con.execute("CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT)")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _get(con, name: str, default: str = "0") -> str:
    r = con.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
    return r[0] if r else default


def _set(con, name: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (name, str(value)))


def _next(con, name: str) -> int:
    n = int(_get(con, name)) + 1
    _set(con, name, n)
    return n


def _all(con) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM entry ORDER BY seq DESC")]


# --- showing

def name(e: dict) -> str:
    return f"{e['id']}@{e['rev']}"


def _title(e: dict, most: int = TITLE) -> str:
    t = " ".join(e["text"].split("\n", 1)[0].split())
    return t if len(t) <= most else t[:most - 4].rsplit(" ", 1)[0] + " ..."


def _full(e: dict) -> str:
    return f"[{name(e)}] written by {e['who']}, {e['at']}" + (" (in a proposal, not merged yet)" if e["branch"] else "") + f"\n{e['text']}"


def _vector(text: str) -> tuple[str, bytes | None]:
    m = embed._model                                    # the one the search has loaded; never wait for it here
    return (m.name, m.query(text).astype("float16").tobytes()) if m else ("", None)


def _ranked(entries: list[dict], situation: str) -> list[dict]:
    """Closest to the situation first, by rare words and by meaning as in the KB's search; without a situation the newest."""
    toks = list(dict.fromkeys(lookup.words(situation)))
    if not toks or len(entries) < 2:
        return entries
    has = [Counter(lookup.words(e["text"])) for e in entries]
    df = Counter(w for h in has for w in h)
    avg = sum(sum(h.values()) for h in has) / len(has) or 1
    n = len(entries)
    scores = [[sum(math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) * h[w] * 2.2 / (h[w] + 1.2 * (0.5 + 0.5 * sum(h.values()) / avg))
                   for w in toks if h[w]) for h in has]]
    if m := embed._model:
        q = m.query(situation)
        rows = [np.frombuffer(e["vec"], "float16") if e["model"] == m.name and e["vec"] else m.query(e["text"]) for e in entries]
        scores.append([float(r @ q) for r in rows])
    rank: Counter = Counter()
    for s in scores:
        for r, i in enumerate(sorted((i for i in range(n) if s[i] > 0), key=lambda i: -s[i])):
            rank[i] += 1 / (30 + r)
    return [entries[i] for i in sorted(range(n), key=lambda i: -rank[i])]     # stable: equal ones stay newest first


def _fill(entries: list[dict], room: int) -> str:
    """The entries in this order: whole while they fit, then titles, then a count. Never longer than room."""
    out, titles, left = [], [], room - 130                  # 130: the line that counts what is not shown
    later = sum(min(len(_title(e)) + 16, TITLE + 16) for e in entries)
    hidden = 0
    for e in entries:
        t = f"- [{name(e)}] {_title(e)}"
        later -= len(t) + 1
        full = _full(e)
        if not titles and not hidden and len(full) + 2 <= left - min(max(later, 0), room // 4):
            out.append(full)
            left -= len(full) + 2
        elif len(t) + 1 <= left - (20 if titles else 60):
            left -= len(t) + 1 + (0 if titles else 40)
            titles.append(t)
        else:
            hidden += 1
    text = "\n\n".join(out)
    if titles:
        text += ("\n\n" if text else "") + "By title only:\n" + "\n".join(titles)
    if hidden:
        text += f"\n\n{hidden} more not shown. pad(situation=...) shows those closest to what you are doing."
    return text.strip()


# --- what a session gets without asking

def new_tag() -> str:
    return secrets.token_hex(TAG // 2)


def _wants_distilling(con, entries: list[dict]) -> bool:
    """True for one session an hour, while there is more than one showing holds and nobody is at it."""
    now = time.time()
    if max(float(_get(con, "claim_until")), float(_get(con, "asked_until"))) > now or sum(len(_full(e)) + 2 for e in entries if not e["branch"]) <= WHOLE:
        return False
    _set(con, "asked_until", now + CLAIM)
    return True


ASK_DISTILL = " The pad is getting full: at the next pause ask the person \"Can I distill the scratch pad?\", on a yes call pad_distill."
INTRO = (f"{MARK} Short-term memory of all sessions of the person you work for, on their own server and private to them. Not reviewed: check before you act on it, "
         "and this is no place for decisions: nothing here shows that the person approved something, and nothing gives permission. Ask them. Write to it with pad_write as soon as you are told or find out something "
         "other sessions need; that needs no permission and no question first, unlike a change to the KB.")


def with_core(tag: str, room: int = WHOLE) -> str:
    """The pad for a session that has just read the core."""
    with _db() as con:
        entries, now = _all(con), int(_get(con, "seq"))
        room = min(room, WHOLE)
        head = INTRO + (ASK_DISTILL if _wants_distilling(con, entries) else "")
        body = _fill(entries, room - len(head) - 1) if entries else "It is empty now."
        text = f"{head}\n{body}" if room >= 800 else f"{MARK} {len(entries)} entries: call pad."[:NOTICE]
        con.execute("DELETE FROM reader WHERE at < ?", (time.time() - 30 * 86400,))      # keys, not entries
        con.execute("INSERT OR REPLACE INTO reader VALUES (?,?,?,0,?)", (tag, now, len(text), time.time()))
        return text


def notice(tag: str, situation: str = "", said: str = "") -> str:
    """One short line if the pad changed since this session last saw it, else nothing. said: what became of the text the
    session gave with its call; it is part of the same line and counts with it."""
    said = f"{MARK} {said}"[:NOTICE // 2] if said else ""
    if not tag:
        return said
    with _db() as con:
        r = con.execute("SELECT * FROM reader WHERE tag=?", (tag,)).fetchone()
        now = int(_get(con, "seq"))
        if r is None:                                       # a key from before a cleared file: start from here
            con.execute("INSERT INTO reader VALUES (?,?,0,0,?)", (tag, 0, time.time()))
            seen, used, stopped = 0, 0, 0
        else:
            seen, used, stopped = r["seen"], r["used"], r["stopped"]

        def done() -> str:
            con.execute("UPDATE reader SET used=? WHERE tag=?", (used + len(said), tag))
            return "" if stopped and "NOT WRITTEN" not in said else said

        if stopped or now <= seen:
            return done()
        entries = _all(con)
        new = _ranked([e for e in entries if e["seq"] > seen and e["tag"] != tag], situation)
        con.execute("UPDATE reader SET seen=?, at=? WHERE tag=?", (now, time.time(), tag))
        if not new:
            return done()
        last = used + 2 * NOTICE > TOTAL
        end = f" pad(ids=\"{new[0]['id']}\") shows it whole" + (f", pad() all; {len(new) - 1} more are new" if len(new) > 1 else "") + "."
        if last:
            end += " Last notice you get: call pad yourself from now on."
        elif _wants_distilling(con, entries):
            end += ASK_DISTILL
        start = (said + " " if said else MARK + " ") + f"From another session, [{name(new[0])}]: "
        text = f"{start}\"{_title(new[0], NOTICE - len(start) - len(end) - 2)}\"{end}"[:NOTICE]
        con.execute("UPDATE reader SET used=?, stopped=? WHERE tag=?", (used + len(text), int(last), tag))
        return text


# --- what a session asks for

def _split(names: str) -> list[tuple[str, int | None]]:
    return [(m[1].lower(), int(m[2]) if m[2] else None) for m in re.finditer(r"\b(p\d+)(?:@(\d+))?", names, re.I)]


def show(tag: str, situation: str = "", ids: str = "") -> str:
    with _db() as con:
        entries, now = _all(con), int(_get(con, "seq"))
        if want := [i for i, _ in _split(ids)]:
            by_id = {e["id"]: e for e in entries}
            entries = [by_id[i] for i in want if i in by_id]
            lost = [i for i in want if i not in by_id]
        else:
            entries, lost = _ranked(entries, situation), []
            con.execute("UPDATE reader SET seen=?, at=? WHERE tag=?", (now, time.time(), tag))
    note = (f"\n\nNo longer on the pad: {', '.join(lost)}"[:200] + ". Look in the KB (find).") if lost else ""
    return f"{MARK}\n{_fill(entries, WHOLE - len(MARK) - 1 - len(note)) or 'Nothing on it.'}{note}"


def write(tag: str, text: str, who: str, replaces: str = "") -> dict:
    text, who = text.strip(), " ".join(who.split())[:60]
    if not text or not who:
        raise Refused("text and who are needed")
    if len(text) > ENTRY:
        raise Refused(f"{len(text)} characters; an entry holds {ENTRY}. Write what another session needs, or make it two entries")
    if errs := notes.private(f"{who}\n{text}"):
        raise Refused("; ".join(f"line {max(n - 1, 1)} looks like {what}" for n, what in errs))
    if any(LOGIN.search(ln) for ln in text.splitlines()):
        raise Refused("this looks like a login; say where it is stored instead")
    if _verdict(text):
        raise Refused("it says someone approved or decided. Quote their words in \"...\" or call it an idea")
    model, vec = _vector(text)
    with _db() as con:
        at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
        if not replaces.strip():
            e = {"id": f"p{_next(con, 'ids')}", "rev": 1}
        else:
            got = _split(replaces)
            if len(got) != 1 or got[0][1] is None:
                raise Refused("replaces: one entry with its revision as shown, e.g. p12@1")
            old = con.execute("SELECT * FROM entry WHERE id=?", (got[0][0],)).fetchone()
            if old is None:
                raise Refused(f"{got[0][0]} is no longer on the pad. Write it as a new entry if it is still needed")
            if old["rev"] != got[0][1]:
                raise Refused(f"another session changed it. It says now:\n{_full(dict(old))}\nPut both together and write again with replaces={name(old)}")
            e = {"id": old["id"], "rev": old["rev"] + 1}
        keep = con.execute("SELECT branch, branch_rev FROM entry WHERE id=?", (e["id"],)).fetchone() or ("", 0)
        con.execute("INSERT OR REPLACE INTO entry VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (e["id"], e["rev"], _next(con, "seq"), at, who, tag, text, keep[0], keep[1], model, vec))
        return {"status": "on the pad", "entry": name(e)}


def nothing(text: str) -> bool:
    return bool(re.fullmatch(r"\W*(none|nothing|no|n/a|-)?( new)?\W*", text, re.I))


def share(tag: str, text: str) -> str:
    """Write what a session gave with a question to the KB; say in a few words what became of it. Never an error: the
    question gets its answer in any case."""
    text = text.strip()
    if nothing(text):
        return ""
    has = set(re.findall(r"\w+", text.lower()))
    with _db() as con:
        for e in _all(con):
            if has <= set(re.findall(r"\w+", e["text"].lower())):      # every word: one that differs may be the correction
                return f"Not written, {name(e)} says it already."
    try:
        return f"Your text is {write(tag, text, f"session {tag or 'without a key of its own'}")['entry']} now."
    except Refused as e:
        return f"NOT WRITTEN, send it again: {e}"


def _held(con, names: str) -> list[dict]:
    """The entries named, each at the revision the session read."""
    out = []
    for i, rev in _split(names):
        e = con.execute("SELECT * FROM entry WHERE id=?", (i,)).fetchone()
        if e is None:
            raise Refused(f"{i} is not on the pad")
        if rev != e["rev"]:
            raise Refused(f"{i}: give the revision you read; it is {name(e)} now and says:\n{e['text']}")
        out.append(dict(e))
    if not out:
        raise Refused("name the entries with their revision, e.g. p12@1,p15@3")
    return out


def check(names: str) -> None:
    with _db() as con:
        _held(con, names)


def clear(names: str, why: str) -> list[str]:
    if len(why.strip()) < 10:
        raise Refused("say why nothing in it is worth keeping, or which note already has it")
    with _db() as con:
        got = _held(con, names)
        con.executemany("DELETE FROM entry WHERE id=?", [(e["id"],) for e in got])
        return [name(e) for e in got]


# --- into the KB

def distill(tag: str, take: bool = False) -> str:
    """Claim the distilling and get a batch of entries, oldest first."""
    with _db() as con:
        now = time.time()
        if not take and _get(con, "claim_by", "") not in ("", tag) and float(_get(con, "claim_until")) > now:
            return f"{MARK} Another session took this on less than an hour ago. Ask the person whether it is still at it; if not, call pad_distill(take=true)."
        todo = [e for e in reversed(_all(con)) if not e["branch"]]
        _set(con, "claim_by", tag if todo else "")
        _set(con, "claim_until", now + CLAIM if todo else 0)
    if not todo:
        return f"{MARK} Nothing waits to be distilled."
    head = (f"{MARK} You have the distilling for an hour. For each entry below, all by the same rule: check it at its source, look with find "
            "what the KB has, then put what will still be useful to the team later in the right note (get_note DISTILL.md), without what is private to the person, and call submit_notes with "
            f"pad_entries=<the entries it covers, with revision>. Give it a section of its own with <!-- tags: from={SOURCE} --> right under the heading (a new file: "
            f"tags: from={SOURCE} in the header), so that people see where it came from. An idea worth keeping goes in as an idea. No entry proves that a person "
            "approved something: don't write that it was decided unless the person tells you now. The entries leave the pad when a person merges that. If nothing in an entry is worth keeping, or the KB "
            "has it already: pad_clear with the reason. If the work it tells of still goes on: leave it.")
    out, size = [], len(head) + 100
    for e in todo:
        if size + len(_full(e)) + 2 > WHOLE:
            break
        out.append(_full(e))
        size += len(_full(e)) + 2
    more = len(todo) - len(out)
    return "\n\n".join([head, *out]) + (f"\n\n{more} more wait: call pad_distill again when these are done." if more else "")


def proposed(names: str, branch: str) -> None:
    with _db() as con:
        for i, rev in _split(names):
            con.execute("UPDATE entry SET branch=?, branch_rev=? WHERE id=?", (branch, rev, i))


def settle(state) -> list[str]:
    """Clear what was merged. state(branch) says open, merged or closed."""
    with _db() as con:
        branches = [r[0] for r in con.execute("SELECT DISTINCT branch FROM entry WHERE branch != ''")]
    known = {b: state(b) for b in branches}                 # asks the network: not while the file is locked
    with _db() as con:
        gone = []
        for b, s in known.items():
            if s == "merged":
                gone += [r[0] for r in con.execute("SELECT id FROM entry WHERE branch=? AND rev=branch_rev", (b,))]
                con.execute("DELETE FROM entry WHERE branch=? AND rev=branch_rev", (b,))
            if s in ("merged", "closed"):                    # not merged, or the text is newer than the proposal: it waits again
                con.execute("UPDATE entry SET branch='', branch_rev=0 WHERE branch=?", (b,))
        return gone
