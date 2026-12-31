"""start_task: one call that turns a ticket, symptom or planned job into what a session needs.

Returns, in this order: what was matched and why (with the runners-up), what to read before the
first step, the system's gotchas in full, a matching procedure card in full, the passages closest to
the situation, and the names of the system's other notes.

Two rules keep a small core safe:
- The gotchas of the matched system are never cut. If the match is close, the runner-up's come too.
- Nothing is dropped silently: whatever did not fit is named, with its size and the call that shows it.
"""

import re

import lookup
import notes
import passages

LIMIT = passages.LIMIT
# Searching in steps: a small first search, then follow-ups the session writes after reading the answer before.
# Measured 2026-12-28 on 186 recorded questions: 8000 + 2 x 5500 shows the answer more often than one search of 19000.
FOLLOW = int(notes.number("KB_FOLLOW", 2))       # follow-ups a session is told to make after each first search. off: none,
#                                                  and every search is one full answer, as before
FIRST = int(notes.number("KB_FIRST", 8000))      # characters of passages in a first search (start_task, or find with step 0)
MORE = int(notes.number("KB_MORE", 5500))        # ... and in each follow-up
# The rule on "there is none": in the server's instructions, and again where a search ends. A session once said twice that a setting did
# not exist; its name stood in an interface document and in the code.
ABSENT = ("Before you say that something does not exist, is not set or is not possible, look where it would be defined: the interface "
          "documents (find, with room for the documents) and the current code (is your copy up to date?). If you could not look there, a "
          "tool failed, or the KB says it is still loading, say \"I can't tell yet\" and what is missing, not \"there is none\".")
CLOSE = 0.6          # a runner-up this near the best system counts as "could be this one"
TICKET = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{2,6})\b", re.I)

# Words that say what kind of job it is, checked in this order; the caller can also just say.
KINDS = {
    "tr": r"\b(TRs?|task request|change request|install|upgrade|downgrade|deploy|roll ?back|planned|swap|"
          r"move to|day ?work|checklist|procedure)\b",
    "recovery": r"\b(restart(ed)?|reboot(ed)?|recover(y|ing)?|power (glitch|cut|failure)|outage|went down|is down)\b",
    "code": r"\b(branch|pull request|PR|merge|build|compile|spec|rpm|port(ing)?|migrat\w+|refactor|review|repo|"
            r"gitlab|github|ci)\b",
    "fault": r"\b(fault|fail\w*|error|stuck|hung|hang|froze\w*|frozen|crash\w*|not |won't|"
             r"will not|stopped|lost|wrong|slow|timeout)",
}
KIND_NAMES = {*KINDS, "general"}


def routing() -> dict:
    """What to read first and which ticket prefixes count: the header of CORE.md in the notes repo.

        read core/<file>.md: kind tr, recovery        for these kinds of job
        read core/<file>.md: words gitlab|\\bsvn\\b      when the task or its system matches
        tickets: ABC=fault, XYZ=tr, REL               prefix, and the kind of job it means (optional)

    It lives there because this repo is public and the notes are not. A bad line is skipped.
    """
    meta, _ = notes._header(notes.read("CORE.md") or "")
    out = {"read": [], "tickets": {}}
    for k, v in meta.items():
        how, _, what = v.partition(" ")
        if k == "tickets":
            out["tickets"] = {p.strip().upper(): kind.strip() for p, _, kind in (x.partition("=") for x in v.split(",")) if p.strip()}
        elif k.startswith("read ") and how == "kind":
            out["read"].append((k[5:].strip(), {x.strip() for x in what.split(",")}, None))
        elif k.startswith("read ") and how == "words":
            try:
                out["read"].append((k[5:].strip(), set(), re.compile(what.strip(), re.I)))
            except re.error:
                print(f"CORE.md header: bad pattern skipped: {k}", flush=True)
    return out


def kind_of(task: str, tickets: dict) -> str:
    means = {tickets.get(k.split("-")[0].upper()) for k in TICKET.findall(task)}
    return next((k for k, rx in KINDS.items() if k in means or re.search(rx, task, re.I)), "general")


def sections(path: str) -> list[tuple[str, str]]:
    """A file's ## sections as (heading, whole text)."""
    _, body = notes._header(notes.read(path) or "")
    return [(s.splitlines()[0].lstrip("# ").strip(), s.strip())
            for s in re.split(r"(?m)^(?=## )", body) if s.startswith("## ")]


def is_card(d: dict) -> bool:
    return d["meta"].get("kind") == "procedure" or "/proc-" in d["path"]


def rank_systems(ps: passages.Passages, task: str) -> list[dict]:
    """Systems by how well their pieces match, in every category alike, plus a bonus when the task names one."""
    typed = set(lookup.words(task))
    names = {b["system"]: {w for n in [b["system"], *b["folders"]] for w in [n.lower(), n.lower().replace("_", "-")]}
             for b in notes.briefings()}
    got = {s: v for s, v in ps.systems(task).items() if s in names}
    score = {s: v[0] for s, v in got.items()}
    why = {s: [f"{len(v[1])} of the closest passages are its own, e.g. {', '.join(v[1][:2])}"] for s, v in got.items()}
    top = max(score.values(), default=1)
    for s, ns in names.items():
        named = ns & typed
        if named:
            score[s] = score.get(s, 0) + 0.75 * top
            why[s] = [f'named: "{sorted(named)[0]}"'] + why.get(s, [])
    return [{"system": s, "score": v, "why": why[s][:5]} for s, v in sorted(score.items(), key=lambda x: -x[1])]


JOB_OF = {"tr": "tr", "recovery": "reboot", "fault": "fault", "code": "build"}


def room(step: int = 0, full: int = passages.ROOM) -> int:
    """Characters of passages for this step of a search. Follow-ups off: the full answer."""
    return full if not FOLLOW else MORE if step > 0 else FIRST


def chunks(step: int = 0) -> int:
    """The passages a search returns, if they are counted (KB_CHUNKS); 0: room() counts, in characters."""
    return 0 if not (passages.ONE and passages.CHUNKS) else passages.MORE_CHUNKS if FOLLOW and step > 0 else passages.CHUNKS


def again(step: int, ids) -> str:
    """The end of a search answer: the follow-up to make now, or that the follow-ups are done. The same for every category."""
    if not FOLLOW:
        return ""
    if step >= FOLLOW:
        return (f"\n\n## Follow-ups done\nAnswer or act from all you have read. {ABSENT} When the person reports something new, or the "
                "question changes, call find again with step=0, and make its follow-ups.")
    return (f"\n\n## Search again now: follow-up {step + 1} of {FOLLOW}, required\nBefore you answer or act, call find with "
            f"step={step + 1} and have={','.join(ids)}. Write the situation anew from what you have just read: go after what "
            "is still missing, unclear or unconfirmed, with the names, error text and ticket keys these passages gave you. "
            "Set sizes anew for where that is likely to be. Do it also when the answer seems to be here: a follow-up is a "
            "small search, and it often shows what the first one did not.")


def job_of(task: str, kind: str) -> str:
    """The job tag to favour: the one the text names most, else the usual one for this kind."""
    n = {j: len(rx.findall(task)) for j, rx in passages.JOB_RX.items() if j not in ("data", "fault", "config")}
    best = max(n, key=n.get)
    return best if n[best] else JOB_OF.get(kind, "")


def start_task(ix: lookup.Index, ps: passages.Passages, task: str, kind: str = "",
               system: str = "", sizes: dict | None = None) -> tuple[str, dict]:
    """The text for the session, and a record for the usage log."""
    found = ix.search(task, 40)
    hits = found["hits"]
    route = routing()
    kind = kind if kind in KIND_NAMES else kind_of(task, route["tickets"])
    systems = rank_systems(ps, task)
    known = {b["system"]: b for b in notes.briefings()}
    asked = system.strip().lower()
    if asked and asked in known:
        systems = [{"system": asked, "score": float("inf"), "why": ["you named it"]}] + \
                  [s for s in systems if s["system"] != asked]
    matched = bool(systems)
    main = systems[0]["system"] if matched else ""
    close = [s["system"] for s in systems[1:3] if s["score"] >= CLOSE * systems[0]["score"]] if matched else []
    docs = {d["path"]: d for d in ix.docs}

    out = [f"# start_task: {task.strip()[:300]}", "", "## What I matched"]
    out.append(f"- Kind of job: **{kind}**" + ("" if kind != "general" else " (not clear from the text)")
               + ". Wrong? Call again with kind=tr, recovery, fault or code.")
    if asked and asked not in known:
        out.append(f"- There is no briefing for system {asked!r}; I matched on the text instead.")
    if matched:
        out.append(f"- System: **{main}** ({known[main]['title']}), because: {', '.join(systems[0]['why'])}."
                   + (f" **Not certain: it could also be {' or '.join(close)}.**" if close else ""))
        rest = [f"{s['system']} ({', '.join(s['why'][:3])})" for s in systems[1:5]]
        if rest:
            out.append(f"- Runners-up: {'; '.join(rest)}. Wrong system? Call again with system=<name>.")
    else:
        out.append("- **No system matched: nothing that fits these words is tagged with a system.** What fits in any category "
                   "is below; if it is thin, say so to the user and do not fill the gap with a guess.")
        out.append("- Try again with names from the system: a host, PV, IOC, error text or ticket key.")
    if gone := ps.unknown(task):
        out.append(f"- In no category of the KB: {', '.join(gone[:10])}.")
    for key in dict.fromkeys(k.upper() for k in TICKET.findall(task) if k.split("-")[0].upper() in route["tickets"]):
        has = list(dict.fromkeys(ps.items[i]["path"] for i in ps.by_exact.get(key.lower(), ())))
        has.sort(key=lambda p: key.lower() not in p.lower())
        out.append(f"- {key}: " + (f"in {', '.join(has[:5])}" + (f" and {len(has) - 5} more" if len(has) > 5 else "") if has else "**not in the KB**")
                   + ". Read its status in Jira now; a status written in the KB may be old.")

    first = [p for p, kinds, rx in route["read"] if p in docs and (kind in kinds or rx and rx.search(f"{task} {main}"))]
    if first:
        out += ["", "## Read before the first step (get_note)"]
        out += [f"- {p}: {docs[p]['description'][:200]}" for p in first]
    used, skipped = {f"briefings/{main}.md", *first}, []
    text = "\n".join(out)

    def add(block: str, name: str, call: str, always: bool = False) -> None:
        nonlocal text
        if always or len(text) + len(block) + 900 < LIMIT:     # 900: room for the "not shown" list
            text += "\n\n" + block
        else:
            skipped.append(f"{name} ({len(block) // 1000 + 1}k characters): {call}")

    # 1. Warnings, always whole.
    for s in [main, *close] if matched else []:
        got = [t for h, t in sections(f"briefings/{s}.md") if re.match(r"gotchas|do not touch", h, re.I)]
        body = "\n\n".join(re.sub(r"(?m)^## .*\n", "", t, count=1).strip() for t in got)
        text += f"\n\n## Warnings for {s} (complete)\n" + (body or "None written down. That is not the same as none.")

    # 2. A procedure card for this job, always whole: a cut step table is worse than none.
    byscore = [docs[h["path"]] for h in hits]
    mine = [] if not matched else [d for d in byscore if d["system"] == main] + [d for d in byscore if d["system"] in close] + \
           [d for d in ix.docs if d["system"] == main and d["path"] not in {h["path"] for h in hits}]
    cards = [d for d in mine if is_card(d)]
    for d in cards[:1]:
        add(f"## Procedure card, whole: {d['path']}\n{d['body'].strip()}", f"procedure card {d['path']}",
            f'get_note("{d["path"]}")')
        used.add(d["path"])

    # 3. The passages closest to the situation, whole, whatever file they are in.
    job = job_of(task, kind)
    whole = min(passages.ROOM, max(8000, LIMIT - len(text) - 2500))      # follow-ups off: what the answer still has room for
    who = [main, *close] if matched else []
    found_p = ps.find(task, who, job, budget=room(0, whole), sizes=sizes, count=chunks(0))
    names = [d["path"] for d in ix.docs if matched and d["system"] == main and d["path"] not in used]

    def rest() -> str:
        ids = [p["id"] for k in found_p.values() for p in k]
        return ("\n\n" + passages.show(found_p, who)
                + (again(0, ids) + "\n\n## Later in the job\nEach time the person reports something new (a step done, an error, a different "
                "system) and before you say the job is finished, call find with step=0, what has happened so far in a few "
                "sentences, and the ids you have, so that you get only what is new. Then make its follow-ups. Set sizes in "
                "each call to what you look for then." if FOLLOW else
                   "\n\n## What to do next\nThese passages fit the situation as it is now. Each time the person reports something "
                   "new (a step done, an error, a different system) and before you say the job is finished, call find with what "
                   f"has happened so far in a few sentences, and have={','.join(ids)} so that you get only what is new. "
                   "Set sizes in each call to what you look for then.")
                + (f"\n\n## Whole files on {main} (get_note)\n" + ", ".join(names) if names else ""))

    passages.fit(found_p, lambda: len(text) + len(rest()), who)
    text += rest()
    return text, {"match": "system" if matched else "none", "kind": kind, "job": job, "system": main, "close": close, "chars": len(text)}
