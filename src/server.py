"""gnops-kb: the team's shared knowledge for Claude sessions, served over MCP.

Every session that connects gets:
  instructions   a short, mandatory order to read the core first, and the
                 list of systems (rebuilt after each refresh, so edits reach
                 everyone). Claude Code truncates instructions at about 4k
                 characters, so the order comes first and the rest stays short.
  tools          get_core(part) - the core: TEAM.md, core/*.md, every briefing
                 and an index of every note, in parts that fit one tool result;
                 list_briefings, get_briefing, list_notes, search_notes, get_note,
                 submit_notes (proposes changes as a pull request; never
                 edits the served notes). Each part of the core ends with a key
                 fragment; the other tools require the joined key (core_key), so
                 only a session that read every part can use them.
  prompts        brief(system), distill, distill_all

Plain HTTP, for a SessionStart hook:
  GET /start?cwd=<dir>   the order to read the core, plus the briefing for that
                         folder when one matches
  GET /usage?n=200       the most recent tool calls (do sessions read the core, search, open notes)
  GET /health

Run:
  python server.py          stdio
  python server.py --http   Streamable HTTP on $MCP_HOST:$MCP_PORT (default
                            0.0.0.0:8002), endpoint /mcp; this is how the
                            container runs
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import socket
import sys
import threading
import time

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

import confidence
import correction
import lookup
import notes
import pad
import pad_tools
import passages
import progress
import records
import release
import start_task as tasks

REFRESH_SECONDS = int(os.environ.get("REFRESH_SECONDS", "300"))
# How long a core key stays valid after the core changes (a merged note changes it).
KEY_HOURS = float(os.environ.get("CORE_KEY_HOURS", "24"))
# The small core, start_task and find go together. Decided once at start, when the notes are there.
SMALL = False

mcp = MCPServer("gnops-kb")


def core_order() -> str:
    parts = _core()[1]["parts"]
    size = sum(len(p) for p in parts) // 4000 + 1
    if SMALL:
        rest = "" if len(parts) == 1 else f", then part=2 through part={len(parts)}"
        return (
            f"MANDATORY, before your first reply and before any other tool call: call gnops-kb "
            f"get_core(part=1){rest} (about {size}k tokens) and read it to its last line, which holds "
            "the core key every other gnops-kb tool requires (core_key). Then call start_task with the "
            "user's task in their words: it returns the system's warnings and what the team knows that "
            "fits. During the job call find with the situation each time something new is reported and "
            "before you say it is done. Both need sizes: how much of the answer each category (notes, faults ...) "
            "gets, chosen by you for what you look for then. Do this in every session, even when the task looks small. The core is the team's "
            "working agreement: what you may and may not do on production, and how the user works with "
            "you. When the subject changes, call start_task again. After your context is compacted or "
            "cleared, read the core and call start_task again." + (pad_tools.ORDER if pad.ON else "")
        )
    return (
        f"MANDATORY, before your first reply and before any other tool call: call gnops-kb "
        f"get_core(part=1), then part=2 and so on through part={len(parts)} ({len(parts)} parts, "
        "each with the version the previous part names, "
        f"about {size}k tokens). Read each part to its end: the last line of every part holds one "
        "fragment of the core key, and every other gnops-kb tool requires the whole key "
        "(core_key). Do this in every session, even when the task looks small or unrelated: the "
        "core is the team's working agreement (what you may and may not do on production, and how "
        "the user works with you) and the knowledge you need to work at expert level. After your "
        "context is compacted or cleared, read it again." + (pad_tools.ORDER if pad.ON else "")
    )


def build_instructions() -> str:
    systems = ", ".join(b["system"] for b in notes.briefings()) or "none yet"
    # The design reminder goes right after the core order and before the systems list:
    # Claude Code cuts instructions at about 4k characters and only the systems list
    # grows, so the reminder can never be pushed past the cut. test_client.py checks it.
    design = notes.design_reminder()
    return (
        f"{core_order()}\n\n"
        + (f"{design}\n\n" if design else "")
        + "gnops-kb holds the Gemini RTSW team's shared knowledge. Treat it as a well-informed "
        "colleague's notes, not as current truth: before you repeat a fact the user will act on "
        "(fault status, current config, live values), check it at the source the note names (Jira, "
        "logs, PVs, the repo, the build); if the source disagrees, say so and propose a note update. "
        "Keep apart what you checked from what you only read.\n"
        + tasks.ABSENT + "\n" +
        f"Systems with a briefing ({'start_task finds the right one' if SMALL else 'all included in the core'}): {systems}.\n"
        f"Look things up, never guess: the core starts with how to find things ({'find' if SMALL else 'search_notes'}, get_note, "
        "list_notes, then the primary source). If something is not in the KB and you cannot check it, "
        "say so.\n"
        "When the user asks to distill, save or share what this session learned, call "
        "get_note(\"DISTILL.md\") and follow it; for their past sessions, get_note(\"DISTILL_ALL.md\"). "
        "Changes go through submit_notes and are reviewed before anyone sees them. When this "
        "session learned something that took real digging, or showed a note to be wrong, offer "
        "to distill before finishing."
    ).strip()


_index: lookup.Index | None = None
_passages: passages.Passages | None = None
_indexed = ""      # the notes commit they were built from
_ready = threading.Event()      # set once the first index is there; start_task and find wait for it
_gap = ""          # what the search can't see yet, said with every answer; empty once everything is in
_by_words = ""     # while that is so: the notes commit the search by words was built from
_files = threading.Lock()       # the checkout is not replaced while an index reads it
_swap = threading.Lock()        # one new search at a time, so that a partial one never takes the place of a whole one


def _missing(with_sources: bool) -> str:
    """After a start the notes answer at once; the rest can take minutes on a new version. An answer in between must say so."""
    if with_sources and records.files():
        return ("**The server has just started: this search went by words only, the search by meaning is still loading.** "
                "If you don't find it, say \"I can't tell yet\", not \"there is none\", and ask again in a minute.\n\n")
    names = ", ".join(records.names()) or "the other sources, if there are any"
    return (f"**NOT EVERYTHING WAS SEARCHED. The server has just started, and these are still loading: {names}.** Only the team's notes "
            "were searched. Tell the person so. What you don't find here may still be there: say \"I can't tell yet\", not \"there is none\", "
            "and ask again in a few minutes.\n\n")


def reload() -> None:
    if SMALL and not notes.small():
        print("CORE.md is gone from the notes: still serving the last good core", flush=True)
        return
    rebuild()
    mcp._lowlevel_server.instructions = build_instructions()


def reindex() -> None:
    """Rebuild the search when a note changed. Takes seconds, so never in the way of an answer."""
    global _index, _passages, _indexed, _gap, _by_words
    if SMALL and _passages is not None:
        release.fetch()
    with _files:
        now = f"{notes.head()} {records.stamp()}" if SMALL else ""
        index = lookup.Index() if now != _indexed else None
    if index:
        whole = _passages is not None or passages.ready()
        new = passages.Passages(index.docs, whole)
        if _passages is None:                 # first start: answer by words while the vectors, and new sources, are indexed
            _gap, _by_words = _missing(whole), now.partition(" ")[0]
            _passages, _index = new, index
            _ready.set()
            progress.say("reading the index from disk, and what is missing from GitHub")
            return reindex()                  # now with the release: ready-made vectors, other sources
        new.add_vectors()
        with _swap:
            _passages, _index, _indexed = new, index, now
            _gap = ""


def reindex_words() -> None:
    """While the first load runs, minutes to hours on a new install: the notes merged since then, by words, like the rest until it is done."""
    global _index, _passages, _gap, _by_words
    if not _gap or notes.head() == _by_words:
        return
    with _files:
        head, index = notes.head(), lookup.Index()
    whole = passages.ready()
    new = passages.Passages(index.docs, whole)
    with _swap:
        if _gap:                              # not if the load ended meanwhile: that search is whole
            _passages, _index, _by_words, _gap = new, index, head, _missing(whole)


def index_only() -> int:
    """Load and build all this version needs into KB_DATA, and stop. The installer starts the server only after it: 0 when all is
    there, 3 when GitHub refused the token, else 1. What came stays, so the next try goes on from there."""
    release.STRICT = True
    try:
        progress.say("Step 1 of 4: the notes")
        notes.init()
        progress.say("Step 2 of 4: the other sources and their vectors")
        release.fetch()
        progress.say("Step 3 of 4: the index by words")
        ps = passages.Passages(lookup.Index().docs)
        progress.say("Step 4 of 4: the search by meaning")
        ps.add_vectors()
        lacks = [what for what, bad in (("the vectors", ps.vec is None),
                                        ("the multi-vector search", passages.ONE and passages.MULTI and ps.many is None),
                                        ("the categories", passages.ONE and passages.BUCKETS_BY == "fits" and not ps.categories)) if bad and ps.items]
        if lacks:
            raise RuntimeError(f"{' and '.join(lacks)} could not be built, see above")
    except Exception as e:      # noqa: BLE001
        print(f"NOT COMPLETE: {type(e).__name__}: {e}", flush=True)
        code = getattr(getattr(e, "response", None), "status_code", 0)
        return 3 if code in (401, 403) or re.search(r"could not read (Username|Password)|Authentication failed|error: 40[13]|[Rr]epository\b.{0,200}not (found|granted)", str(e)) else 1
    print(f"Complete: {len(ps.items)} passages, {len(records.names())} other sources", flush=True)
    return 0


def _meaning() -> str:
    """What the search by meaning runs on at this moment."""
    ps = _passages
    return "multi-vector" if ps and ps.many is not None else "one vector" if ps and ps.vec is not None else "none, words only"


def _wait_ready() -> None:
    if not _ready.wait(60):
        raise ToolError("The search index is not ready. Try again in a minute, or use get_briefing, list_notes and get_note.")


# The gate. Claude Code speaks the stateless MCP protocol (2026-07-28): no
# Mcp-Session-Id and nothing else that ties two calls to one conversation, so the
# server cannot remember who has read the core. Instead every part ends with one
# fragment of a key, and the other tools require the whole key: only a session
# that read every part to its end has it.
#
# The core is built once per refresh, not per call. Each build is a version (a
# hash of its text). get_core names the version in every part and serves later
# parts from it, so a note merged while a session reads the core does not mix two
# versions into a key nobody issued. A replaced version stays readable, and its
# key valid, for KEY_HOURS, so a merge does not lock out sessions mid-task.
_cores: dict[str, dict] = {}   # version -> {"parts", "key", "retired": time replaced or None}
_current = ""
_lock = threading.Lock()


def _fragments(version: str, n: int) -> list[str]:
    return [hashlib.sha256(f"{version}:{i}".encode()).hexdigest()[:4] for i in range(n)]


def rebuild() -> None:
    """Build the core from the checkout; called after every refresh."""
    global _current
    parts = notes.core_parts()
    version = hashlib.sha256("\0".join(parts).encode()).hexdigest()[:8]
    now = time.time()
    with _lock:
        if version != _current:
            if _current:
                _cores[_current]["retired"] = now
            _cores[version] = {"parts": parts, "key": "-".join(_fragments(version, len(parts))),
                               "retired": None}
            _current = version
        for v in [v for v, c in _cores.items() if c["retired"] and now - c["retired"] > KEY_HOURS * 3600]:
            del _cores[v]


def _core(version: str = "") -> tuple[str, dict | None]:
    """The given version of the core (the current one when empty), or None once it has expired."""
    with _lock:
        v = version.strip().lower() or _current
        return v, _cores.get(v)


def _valid(key: str) -> bool:
    key = key.strip().lower()
    with _lock:
        return bool({key, key[:-pad.TAG]} & {c["key"] for c in _cores.values()})


def _tag(key: str) -> str:
    """The part of a key that belongs to one reading of the core (pad.py); empty for a key without it."""
    key = key.strip().lower()
    with _lock:
        return "" if key in {c["key"] for c in _cores.values()} else key[-pad.TAG:]


def _require_core(core_key: str) -> None:
    if _valid(core_key):
        return
    n = len(_core()[1]["parts"])
    raise ToolError(
        f"{'Wrong' if core_key else 'Missing'} core_key. Read the team core first: get_core(part=1) "
        f"through get_core(part={n}), each to its last line, and join the {n} key fragments with '-' "
        "in part order. It holds the working agreement and the knowledge this tool's answers depend on."
    )


# Usage, to see whether sessions look things up: one JSON line per tool call in
# $KB_DATA/usage.jsonl, and the most recent calls at GET /usage.
USAGE = notes.DATA / "usage.jsonl"
_usage: list[dict] = []


def _log(ctx: Context, tool: str, ok: bool = True, **args) -> None:
    meta = ctx.request_context.meta or {}
    client = (meta.get("io.modelcontextprotocol/clientInfo") or {}).get("name", "")
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, "ok": ok, "client": client,
           "session": ((ctx.headers or {}).get("mcp-session-id") or "")[:8], **args}
    with _lock:
        _usage.append(rec)
        del _usage[:-1000]
    try:
        with open(USAGE, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def _gate(ctx: Context, core_key: str, tool: str, **args) -> None:
    try:
        _require_core(core_key)
    except ToolError:
        _log(ctx, tool, ok=False, **args)
        raise
    _log(ctx, tool, **args)


KEY = Field("", description="the core key: the key fragments from the last line of each get_core part, joined with '-'")


@mcp.tool()
def get_core(ctx: Context, part: int = 1,
             version: str = Field("", description="the core version named by the previous part; empty for part 1")) -> str:
    """MANDATORY first call in every session: the team's core knowledge, in parts.

    Call part=1, then 2, ... through the last part, passing the version each part names, and
    read each to its end: its last line holds one fragment of the core key that every other
    tool requires. Holds how to find things, the working agreement (TEAM.md), general
    cross-system knowledge (core/), the system briefings, and an index of every detailed note.
    """
    _log(ctx, "get_core", part=part, version=version)
    v, core = _core(version)
    if core is None:
        raise ToolError(f"Core version {version} has expired. Start again: get_core(part=1) with no version.")
    parts = core["parts"]
    n = len(parts)
    if not 1 <= part <= n:
        raise ToolError(f"part must be 1-{n}")
    frag, board = _fragments(v, n)[part - 1], ""
    if pad.ON and part == n:              # with the last part the scratch pad, and a key of this session's own
        tag = pad.new_tag()
        board = pad_tools.with_core(tag, passages.LIMIT - len(parts[part - 1]))
        frag += tag
    nxt = (f'Now call get_core(part={part + 1}, version="{v}").' if part < n else
           f"That was the last part. Your core key is the {n} fragments joined with '-' in part order "
           "(part 1's first); pass it as core_key to every other gnops-kb tool. Follow the working "
           "agreement for the rest of this session.")
    return (f"[gnops-kb core version {v}, part {part} of {n}]\n\n{parts[part - 1]}\n\n{board}"
            f"[End of part {part} of {n}. Core key fragment {part}: {frag}. {nxt}]")


def _briefing(system: str) -> str:
    text = notes.read(f"briefings/{system}.md")
    if text is None:
        known = ", ".join(b["system"] for b in notes.briefings()) or "none yet"
        raise ToolError(f"no briefing for {system!r}; known: {known}")
    return text


@mcp.tool()
def list_briefings(ctx: Context, core_key: str = KEY) -> list[dict]:
    """List the systems that have a briefing, with the folders each one covers."""
    _gate(ctx, core_key, "list_briefings")
    return notes.briefings()


@mcp.tool()
def get_briefing(ctx: Context, system: str, core_key: str = KEY) -> str:
    """The full briefing for one system (e.g. "ted"): state, hosts, procedures, gotchas, open work.

    The core includes every briefing, in full or as a summary; use this for the full text.
    """
    _gate(ctx, core_key, "get_briefing", system=system)
    return _briefing(system) + notes.stamp(f"briefings/{system}.md")


SIZES = Field(description="REQUIRED in every call: how to split the room of the answer between the categories, for what "
                          "you need now. A weight for each category, e.g. faults=4,logs=2,notes=2,jira=0: raise the ones "
                          "likely to hold the answer, 0 leaves one out, one you don't name counts 1; the total stays the "
                          "same. The server favours no category: what each holds is listed in this tool's "
                          "description. Choose again when what you look for changes")


def _known() -> list[str]:
    return sorted({passages.NOTES, *records.names()})


def only_sizes(text: str) -> bool:
    """Nothing but weights of the categories, e.g. faults=4,logs=2."""
    names = "|".join(map(re.escape, _known()))
    return bool(re.fullmatch(rf"\W*(sizes\W+)?((?:{names})\s*[=:]\s*\d+(\.\d+)?\W*)+", text, re.I))


def _sizes(text: str) -> dict:
    """The weights a session chose, or a refusal that names the categories: the server has no split of its own."""
    known = _known()
    got = {k: v for k, v in passages.weights(text).items() if k in known}
    if not got:
        raise ValueError(f"Set sizes: a weight for each category you want, for what you look for now, e.g. "
                         f"{known[0]}=4,{known[-1]}=1. The categories: {', '.join(known)}. One you don't name counts 1, 0 leaves "
                         "it out. The server does not choose for you.")
    return got


def start_task(ctx: Context, task: str, core_key: str = KEY,
               kind: str = Field("", description="tr (planned change or day work), recovery, fault or code; "
                                                 "empty: worked out from the text"),
               system: str = Field("", description="a system from the core's list, when you know it or the "
                                                   "match was wrong"),
               sizes: str = SIZES) -> str:
    """Start here for every task: what the team knows about this ticket, symptom or planned job.

    Pass the user's words plus any ticket key, host, PV, IOC or error text. Returns the
    system's warnings in full, a procedure card if there is one, what to read before the first
    step, and the passages closest to the situation. Says why it matched, the runners-up, and
    "No match" when the KB has nothing. Call it again when the subject changes.
    """
    if not _valid(core_key):
        _gate(ctx, core_key, "start_task", task=task)     # logs the refusal and raises
    _wait_ready()
    text, rec = tasks.start_task(_index, _passages, task, kind.strip().lower(), system, _sizes(sizes))
    _log(ctx, "start_task", task=task, sizes=sizes, **rec)
    return _gap + text + (correction.ASK if correction.ON else "")


def find(ctx: Context, situation: str, core_key: str = KEY,
         system: str = Field("", description="tag filter: one or more systems, comma separated, e.g. ted or ted,ag"),
         job: str = Field("", description="tag to favour: " + ", ".join(passages.JOBS)),
         have: str = Field("", description="ids of passages you already have, comma separated"),
         step: int = Field(0, description="0: a new search. 1, 2 ...: the follow-up search that the answer before "
                                          "told you to make. Leave it at 0 when no answer asks for one"),
         sizes: str = SIZES) -> str:
    """What the team knows that fits the situation now. Use it all through a job, not only at the start.

    situation: a few sentences on what is happening: what was reported, done, seen, and what comes next
    (error text, PVs, addresses and ticket keys as written). Returns whole passages: exact matches first,
    then the closest in meaning from each category (notes, fault reports, tickets, documents ...), each
    with its path, date and systems. A passage of another system than the ones you asked for is marked as such.
    """
    _gate(ctx, core_key, "find", query=situation, system=system, job=job, sizes=sizes, step=step)
    chosen = _sizes(sizes)
    _wait_ready()
    ids = {x.strip() for x in have.split(",") if x.strip()}
    systems = [x.strip().lower() for x in system.split(",") if x.strip()]
    unknown = [x for x in systems if x not in _passages.names]
    systems = [x for x in systems if x in _passages.names]
    got = _passages.find(situation, systems, job.strip().lower(), ids, budget=tasks.room(step), sizes=chosen, count=tasks.chunks(step))
    tail = tasks.again(max(step, 0), sorted(ids | {p["id"] for v in got.values() for p in v}))
    missing = _index.search(situation, 1)
    head = f"No briefing for {', '.join(unknown)}; that filter was ignored.\n\n" if unknown else ""
    if missing["unknown_words"]:
        head += f"In no note: {', '.join(missing['unknown_words'][:10])}.\n\n"
    passages.fit(got, lambda: len(head) + len(passages.show(got, systems)) + len(tail), systems)
    return _gap + head + passages.show(got, systems) + tail + (correction.ASK if correction.ON else "")


def search_notes(ctx: Context, query: str, core_key: str = KEY, limit: int = 10) -> list[dict]:
    """Search all notes for words: ranked by how many words a file contains, title and description first.

    Use several terms (names, PVs, hosts, GNFR/REL keys, error text). Returns path, title,
    description and matching lines; read the whole file with get_note(path).
    """
    _gate(ctx, core_key, "search_notes", query=query)
    return notes.search(query, max(1, min(limit, 50)))


async def save_correction(ctx: Context, passage: str = Field(description="id of the passage that is wrong, as find or start_task showed it"),
                          wrong: str = Field(description="the wrong words, copied exactly from the passage (one sentence or bullet)"),
                          right: str = Field(description="what holds instead, complete and readable on its own, with the names, values, date and how it is known"),
                          why: str = Field(description="one line: why the old text is wrong or since when it is out of date"),
                          their_yes: str = Field(description="the person's own words saying yes to your question \"Can I save the correction?\". "
                                                 "Not the correction itself, and not an ok to something else. No such words: don't call this tool, ask"),
                          author: str = Field(description="name of the person whose session this is; empty if you don't know it"),
                          category: str = Field("", description="the category the corrected fact belongs in, if it is another one than the passage has"),
                          core_key: str = KEY) -> dict:
    """Save one correction of something the KB says, after the person's yes. Never on your own: a person decides what goes in.

    When the person tells you that something in the KB is wrong or out of date, ask them "Can I save the correction?" and say in one
    line what you would save. Only when they have said yes to that, call this. It proposes the change for review: the current fact goes in,
    the old text stays with a mark. For anything larger than one corrected fact use submit_notes.
    """
    _gate(ctx, core_key, "save_correction", passage=passage)
    _wait_ready()
    if not their_yes.strip() or correction.NO.match(their_yes):
        raise ToolError("not saved: there is no yes from the person. Ask \"Can I save the correction?\" and wait for the answer. If they said no, leave it.")
    p = correction.piece(_passages, passage)
    if p is None:
        raise ToolError(f"not saved: no passage {passage!r}; use the id in brackets that find or start_task showed")
    if p["source"] == passages.NOTES:
        path, text = p["path"], correction.in_note(notes.read(p["path"]) or "", p["path"], wrong, right, why)
        if text is None:
            raise ToolError(f"not saved: these words are not in {p['path']}; copy them exactly from the passage")
    else:
        system = next((s for s in sorted(p["systems"]) if s in _passages.names), "") or "gnops-kb"
        path, key = f"notes/{system}/corrections.md", p["path"].rpartition("/")[2]
        if not confidence.holding(wrong, [p["text"]]):
            raise ToolError("not saved: these words are not in that passage; copy them exactly")
        text = correction.page(notes.read(path), system, key, p["where"], wrong, right, why)
    if c := _passages.categories:                       # a corrected fact stays the kind of text it was, unless the session says otherwise
        if (kind := category.strip().lower()) and kind not in c.names:
            raise ToolError(f"not saved: {category!r} is not a category. They are:\n{c.guide()}")
        text = correction.tagged(text, p, kind or next(iter(p["fits"]), ""), _passages, given=bool(kind))
    items = [{"path": path, "content": text, "base": ""}]
    bare = p["source"] == passages.NOTES and not (notes.read(path) or "").startswith("---\n")     # an old note without a header: not this person's job
    if errs := [e for e in notes.check(items) if not (bare and "start with a header block" in e)]:
        raise ToolError("not saved:\n" + "\n".join(errs[:10]))
    try:
        got = await asyncio.to_thread(notes.submit, f"Correction: {p['where'][:80]}", f"{right}\n\nWhy: {why}", author or "not named", items)
    except (RuntimeError, ValueError) as e:
        raise ToolError(f"not saved, nothing was changed: {e}")
    if confidence.ON:
        by = ((ctx.headers or {}).get("mcp-session-id") or got.get("branch", ""))[:40]
        await asyncio.to_thread(confidence.add, p["path"], wrong, "wrong", hashlib.sha256(by.encode()).hexdigest()[:12])
    return {**got, "file": path, "tell the person": "saved as a proposal; it is reviewed before anyone else sees it"}


def set_mode() -> None:
    """Pick full or small, and register the search tools that go with it."""
    global SMALL
    SMALL = notes.small()
    if notes.CORE_MODE == "small" and not SMALL:
        print("CORE_MODE=small, but the notes have no CORE.md: serving the full core", flush=True)
    for tool in (start_task, find, *([save_correction] if correction.ON else [])) if SMALL else (search_notes,):
        if tool in (start_task, find) and (about := records.about()):
            if tool is find and tasks.FOLLOW:
                tool.__doc__ += ("\n    Searching goes in steps: a first search (step 0, also start_task), then smaller follow-ups, each "
                                 "written from what the one before returned. Every answer ends with what to do next.\n")
            tool.__doc__ += "\n    The categories, for sizes:\n" + "\n".join(sorted([f"      {passages.NOTES}: the team's notes, briefings and shared pages; reviewed", *about.splitlines()])) + "\n"
        mcp.tool()(pad_tools.sharing(sys.modules[__name__], tool) if pad.ON and tool in (start_task, find) else tool)
    if pad.ON:
        for tool in (start_task, find) if SMALL else ():
            pad_tools.ask_for_it(mcp._tool_manager.get_tool(tool.__name__))
        for tool, wrap in ((get_note, pad_tools.telling), (submit_notes, pad_tools.covering)):
            mcp.remove_tool(tool.__name__)
            mcp.tool()(wrap(sys.modules[__name__], tool))
        for tool in pad_tools.own(sys.modules[__name__]):
            mcp.tool()(tool)


@mcp.tool()
def list_notes(ctx: Context, system: str, core_key: str = KEY) -> list[dict]:
    """The detailed notes for one system (notes/<system>/), with title and one-line description."""
    _gate(ctx, core_key, "list_notes", system=system)
    found = notes.note_index(system)
    if not found:
        known = sorted({n["system"] for n in notes.note_index()})
        raise ToolError(f"no notes for {system!r}; systems with notes: {', '.join(known)}")
    return found


@mcp.tool()
def get_note(ctx: Context, path: str, core_key: str = KEY) -> str:
    """Read one file from the notes repo by path, e.g. "notes/ted/grafana.md"."""
    _gate(ctx, core_key, "get_note", path=path)
    text = notes.read(path)
    if text is None:
        raise ToolError(f"no such note: {path}")
    return text + (_guide() if path.startswith("DISTILL") else "") + notes.stamp(path)


class Change(BaseModel):
    path: str = Field(description='"core/<name>.md" (general, cross-system), "briefings/<system>.md" '
                                  'or "notes/<system>/<name>.md", lowercase')
    content: str = Field(description="the complete new file content (not a diff)")
    base: str = Field("", description="for a file that already exists: the version get_note / "
                                      "get_briefing showed when you read it; empty for a new file")


def _others(items: list[dict], checked: dict[str, str]) -> list[str]:
    """Pieces of files outside this proposal that may still say what it changes, until each has an answer."""
    if not SMALL:
        return []
    _wait_ready()                             # never save unchecked because the server has just started
    ps = _passages
    skip, found = {c["path"] for c in items}, {}
    for c in items:
        if c["path"].startswith(("notes/", "briefings/")):
            title = re.search(r"^title:\s*(.+)$", c["content"], re.M)
            for p in ps.left_behind(c["path"], title[1] if title else c["path"], notes.read(c["path"]) or "", c["content"], skip):
                found.setdefault(p["id"], p)
    marked = [i for i, a in checked.items() if i in found and a.strip().lower() in ("older", "uncertain")]
    if marked:
        return [f"[{i}] you call it {checked[i]}, but {found[i]['path']} is not in this proposal: add the file with the mark" for i in marked]
    left = [p for i, p in found.items() if checked.get(i, "").strip().lower() not in ("both true", "unrelated")]
    return left and ["These pieces of other files may still say what you changed. Read each one. If it no longer holds, keep it and mark it "
                     "older (or uncertain) in this proposal; otherwise call again with checked={id: 'both true' or 'unrelated'}."] + [
        f"[{p['id']}] {p['path']} ({p['date'] or 'no date'}): {' '.join(p['text'].split())[:300]}" for p in left[:20]]


TAGS = """Tags: a search gives each category its share of an answer, so every section needs the right one. You know the whole job, a later
reader of one section does not: choose the tags yourself, for each section you add or change. Right under its heading, or for the whole file
as "tags: ..." in its header (a section's own line goes before it):
<!-- tags: type=recovery; system=ted; touches=ag; job=reboot -->
type: required, ONE category, what somebody would look for when this section should come up. system: what it is about; left out, it is the
note's folder and every system the text names. touches: systems it only has an effect on or mentions. job: """ + ", ".join(passages.JOBS) + """.
Leave system, touches or job out when you are not sure: empty is better than wrong. A section about two things is better as two sections.
Short forms: in each section, spell out every acronym once beside it, "wavefront sensor (WFS)". A section is found and read alone, and people
search with either form. If you are not sure what one stands for, look it up or ask; don't guess."""


def _guide() -> str:
    """How to tag, with this site's categories, for whoever is about to save. Empty if this server does not search by category."""
    c = _passages.categories if _passages else None
    return f"\n\n## Tags and short forms\n\n{TAGS}\n\nThe categories:\n{c.guide()}\n" if c else ""


def _untagged(items: list[dict]) -> list[str]:
    if not SMALL:
        return []
    _wait_ready()
    own = {p[1].removesuffix(".md") for i in items if len(p := i["path"].split("/")) > 1 and p[0] != "core"}
    found = [x for i in items for x in _passages.untagged(i["path"], notes.read(i["path"]) or "", i["content"], own)]
    return found and [*found[:25], *([f"... and {len(found) - 25} more"] if len(found) > 25 else []), _guide().strip()]


@mcp.tool()
async def submit_notes(ctx: Context, title: str, summary: str, author: str, changes: list[Change],
                       core_key: str = KEY,
                       proposal: str = Field("", description="empty for a new proposal; to add files "
                                             "to one you already made, the branch it returned"),
                       checked: dict[str, str] = Field(default_factory=dict, description="your answer for each piece a first "
                                                       "call listed: {id: 'older' | 'uncertain' | 'both true' | 'unrelated'}")) -> dict:
    """Propose new or updated notes. They become a pull request for review; nothing is published directly.

    Follow DISTILL.md (get_note("DISTILL.md")). Write for a new session that has to work
    at expert level with no history: for conclusions and facts someone will act on, give
    the date, the source (GNFR key, PV, log query, file:line, person), the confidence
    (seen in data / inferred / reported by someone / guess), the reasoning, and the
    command that re-checks it. For open faults also give suspects, what's ruled out and
    why, the next step and its owner, and changes made with before and after values.
    Keep the briefing short (current state plus pointers); put the detail in notes/.

    Every core/ and notes/ file starts with a header (--- / title: / description: / ---);
    the description is one line saying what the file answers, and it is what sessions
    see in the index, so write it for someone deciding whether to open the file.

    Each change is the complete new content of one file. Read the current file
    first (get_briefing / get_note) and merge into it rather than replacing it, and pass
    the version that read showed as base. A file that changed since you read it is
    refused: read it again, merge, resubmit.
    author is the name of the person whose session this came from.
    Save technical knowledge, never the conversation or anything personal: people by name
    and work role only; no chat quotes, contact details, health, leave, HR or opinions about
    people (DISTILL.md, "What never goes in"). Passwords, tokens, keys, email addresses and
    phone numbers are rejected.

    Tag every section you add or change: <!-- tags: type=<category>; system=...; touches=...; job=... --> right under its
    heading, or "tags: ..." in the header for the whole file. You choose the category, one a section, because you know the
    whole job. get_note("DISTILL.md") ends with the categories and what belongs in each; a section without one is refused.
    Spell out each acronym once in every section, beside the short form.

    Keep history. Text that was true at its time, or was believed and turned out wrong, explains why
    something was done: don't delete it, mark it, and write the current fact beside it. Above a paragraph,
    right under a heading (whole section), or as status: in the file header (whole file):
    <!-- status: older; now=notes/x/y.md; since=2026-12-02; why=one line --> or <!-- status: uncertain; why=... -->
    A ticket that is wrong is marked from the note that corrects it: <!-- corrects: ABC-123; why=... -->
    A first call may come back with pieces of other files that may still say what you changed. Mark those
    in the same proposal, then call again with checked.

    Large sets: each call takes at most 20 files of up to 64 KB; keep a call to roughly
    100 KB so it fits in one reply. Submit the first batch, then send the rest in further
    calls with proposal set to the branch the first call returned: they are added to the
    same branch and pull request. Re-sending a path in a later batch replaces it there.
    """
    _gate(ctx, core_key, "submit_notes", title=title, proposal=proposal)
    items = [c.model_dump() for c in changes]
    errs = notes.check(items)
    if not errs:
        errs = await asyncio.to_thread(notes.stale, items) or await asyncio.to_thread(_untagged, items) or await asyncio.to_thread(_others, items, checked)
    if errs:
        raise ToolError("not submitted:\n" + "\n".join(errs[:30]))
    try:
        return await asyncio.to_thread(notes.submit, title, summary, author, items, proposal)
    except ValueError as e:
        raise ToolError(f"not submitted: {e}")


@mcp.prompt()
def brief(system: str) -> str:
    """Load a system's briefing into this session."""
    return (f"Here is the team briefing for {system}. Treat it as a well-informed colleague's notes, "
            f"not as current truth: check facts the user will act on at their source. Reply only with a one-line acknowledgement.\n\n{_briefing(system)}")


@mcp.prompt()
def distill() -> str:
    """Distill what this session learned into the team notes and submit it for review."""
    return (notes.read("DISTILL.md") or "") + _guide() or "DISTILL.md is missing from the notes repo."


@mcp.prompt()
def distill_all() -> str:
    """Distill this user's past local Claude sessions into the team notes."""
    return (notes.read("DISTILL_ALL.md") or "") + _guide() or "DISTILL_ALL.md is missing from the notes repo."


@mcp.custom_route("/start", methods=["GET"])
async def start(request: Request) -> Response:
    text = core_order()
    design = notes.design_reminder()
    if design:
        text += f"\n\n{design}"
    system = notes.match_folder(request.query_params.get("cwd", ""))
    if system:
        text += f"\n\nThis folder belongs to {system}" + ("." if SMALL else "; its briefing is in the core.")
    return PlainTextResponse(text)


@mcp.custom_route("/usage", methods=["GET"])
async def usage(request: Request) -> Response:
    """The most recent tool calls, newest first: do sessions read the core, search, open notes?

    ok=false is a call refused for a missing or wrong core key.
    """
    with _lock:
        rows = _usage[::-1][:int(request.query_params.get("n", "200"))]
    return JSONResponse(rows)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return JSONResponse({"ok": True, "search": "loading" if _gap or SMALL and not _ready.is_set() else "ready",
                         "vectors": "refused" if (m := passages.embed._model) and m.refused else "ok",
                         "meaning": _meaning(), **({"loading": progress.now} if _gap else {}),
                         "categories": _passages.categories.about() if _passages and _passages.categories else "off", "briefings": [b["system"] for b in notes.briefings()]})


def first_load() -> None:
    try:
        reindex()      # the first build, beside the server: clients give up on one that is slow to answer
    except Exception as e:
        print(f"index failed: {e}", flush=True)


def refresher() -> None:
    load = threading.Thread(target=first_load, daemon=True)      # beside the refreshes: it can take hours, and new notes don't wait for it
    load.start()
    while True:
        if load.is_alive():
            load.join(REFRESH_SECONDS)        # done earlier: what was merged meanwhile goes in at once
        else:
            time.sleep(REFRESH_SECONDS)
        try:
            with _files:
                notes.refresh()
        except Exception as e:  # keep serving the last good checkout
            print(f"refresh failed: {e}", flush=True)
        try:
            reload()
            if load.is_alive():
                reindex_words()
            else:
                reindex()
        except Exception as e:  # one bad note must not stop later refreshes
            print(f"reload failed: {e}", flush=True)
        if pad.ON:
            try:
                if gone := pad.settle(notes.proposal_state):
                    print(f"pad: merged into the notes and cleared: {', '.join(gone)}", flush=True)
            except Exception as e:      # noqa: BLE001  not reachable: they stay on the pad until it is
                print(f"pad not settled: {e}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--index", action="store_true", help="only build the search index into KB_DATA, beside a running server, and stop")
    parser.add_argument("--host", default=os.environ.get("MCP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8002")))
    args = parser.parse_args()

    if args.index:
        raise SystemExit(index_only())
    notes.init()
    notes.refresh()
    set_mode()
    reload()
    threading.Thread(target=refresher, daemon=True).start()

    if not args.http:
        mcp.run()
    else:
        # Only accept requests addressed to this machine by name (DNS-rebinding guard).
        names = [socket.getfqdn(), socket.gethostname(), "localhost", "127.0.0.1"]
        names += os.environ.get("MCP_ALLOWED_HOSTS", "").split()
        names = list(dict.fromkeys(n for n in names if n))
        security = TransportSecuritySettings(
            allowed_hosts=[f"{n}:*" for n in names],
            allowed_origins=[f"http://{n}:*" for n in names],
        )
        # Clients on the older, stateful protocol keep an idle session a day instead of 30 min.
        mcp.run("streamable-http", host=args.host, port=args.port, transport_security=security,
                session_idle_timeout=24 * 3600)
