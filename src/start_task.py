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

LIMIT = 24000        # Claude Code shows about 25k characters of a tool result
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


def rank_systems(ix: lookup.Index, task: str, hits: list[dict]) -> list[dict]:
    """Systems by how well their notes match, plus a bonus when the task names one."""
    typed = set(lookup.words(task))
    names = {b["system"]: {w for n in [b["system"], *b["folders"]] for w in [n.lower(), n.lower().replace("_", "-")]}
             for b in notes.briefings()}
    score, why = {}, {}
    seen: dict[str, int] = {}
    for h in hits:
        parts = h["path"][:-3].split("/")
        s = parts[1] if parts[0] in ("briefings", "notes") else None
        if s not in names:
            continue
        seen[s] = seen.get(s, 0) + 1
        score[s] = score.get(s, 0) + h["score"] / 2 ** (seen[s] - 1)   # later hits count half as much each
        why.setdefault(s, []).extend(w for w in h["matched"][:4] if w not in why.get(s, []))
    top = max(score.values(), default=1)
    for s, ns in names.items():
        named = ns & typed
        if named:
            score[s] = score.get(s, 0) + 0.75 * top
            why[s] = [f'named: "{sorted(named)[0]}"'] + why.get(s, [])
    return [{"system": s, "score": v, "why": why[s][:5]} for s, v in sorted(score.items(), key=lambda x: -x[1])]


JOB_OF = {"tr": "tr", "recovery": "reboot", "fault": "fault", "code": "build"}


def job_of(task: str, kind: str) -> str:
    """The job tag to favour: the one the text names most, else the usual one for this kind."""
    n = {j: len(rx.findall(task)) for j, rx in passages.JOB_RX.items() if j not in ("data", "fault", "config")}
    best = max(n, key=n.get)
    return best if n[best] else JOB_OF.get(kind, "")


def start_task(ix: lookup.Index, ps: passages.Passages, task: str, kind: str = "",
               system: str = "") -> tuple[str, dict]:
    """The text for the session, and a record for the usage log."""
    found = ix.search(task, 40)
    hits = found["hits"]
    route = routing()
    kind = kind if kind in KIND_NAMES else kind_of(task, route["tickets"])
    systems = rank_systems(ix, task, hits)
    known = {b["system"]: b for b in notes.briefings()}
    asked = system.strip().lower()
    if asked and asked in known:
        systems = [{"system": asked, "score": float("inf"), "why": ["you named it"]}] + \
                  [s for s in systems if s["system"] != asked]
    matched = bool(systems) and (found["match"] != "none" or systems[0]["why"][0].startswith(("named", "you")))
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
        near = [f"{h['path']} ({', '.join(h['matched'][:3])})" for h in hits[:3]]
        out.append("- **No match: the KB has nothing that clearly fits this.** Say so to the user; do not fill the gap "
                   "with a guess." + (f" Nearest, probably unrelated: {'; '.join(near)}." if near else ""))
        out.append("- Try again with names from the system: a host, PV, IOC, error text or ticket key.")
    if matched and found["match"] == "weak":
        out.append("- The match is weak: check it is the right subject before relying on it.")
    if found["unknown_words"]:
        out.append(f"- Not in any note: {', '.join(found['unknown_words'][:10])}.")
    for key in dict.fromkeys(k.upper() for k in TICKET.findall(task) if k.split("-")[0].upper() in route["tickets"]):
        rx = re.compile(rf"\b{key}\b", re.I)
        has = [d for d in ix.docs if rx.search(d["body"]) or rx.search(d["title"] + d["description"] + d["path"])]
        has.sort(key=lambda d: (not rx.search(d["path"] + d["title"]), -len(rx.findall(d["body"]))))
        out.append(f"- {key}: " + (f"in {', '.join(d['path'] for d in has[:5])}"
                   + (f" and {len(has) - 5} more" if len(has) > 5 else "") if has else "**not in the KB**")
                   + ". Read its status in Jira now; a status written in a note may be old.")

    first = [p for p, kinds, rx in route["read"] if p in docs and (kind in kinds or rx and rx.search(f"{task} {main}"))]
    if first:
        out += ["", "## Read before the first step (get_note)"]
        out += [f"- {p}: {docs[p]['description'][:200]}" for p in first]
    if not matched:
        return "\n".join(out), {"match": "none", "kind": kind, "system": "", "close": []}

    used, skipped = {f"briefings/{main}.md", *first}, []
    text = "\n".join(out)

    def add(block: str, name: str, call: str, always: bool = False) -> None:
        nonlocal text
        if always or len(text) + len(block) + 900 < LIMIT:     # 900: room for the "not shown" list
            text += "\n\n" + block
        else:
            skipped.append(f"{name} ({len(block) // 1000 + 1}k characters): {call}")

    # 1. Warnings, always whole.
    for s in [main, *close]:
        got = [t for h, t in sections(f"briefings/{s}.md") if re.match(r"gotchas|do not touch", h, re.I)]
        body = "\n\n".join(re.sub(r"(?m)^## .*\n", "", t, count=1).strip() for t in got)
        text += f"\n\n## Warnings for {s} (complete)\n" + (body or "None written down. That is not the same as none.")

    # 2. A procedure card for this job, always whole: a cut step table is worse than none.
    byscore = [docs[h["path"]] for h in hits]
    mine = [d for d in byscore if d["system"] == main] + [d for d in byscore if d["system"] in close] + \
           [d for d in ix.docs if d["system"] == main and d["path"] not in {h["path"] for h in hits}]
    cards = [d for d in mine if is_card(d)]
    for d in cards[:1]:
        add(f"## Procedure card, whole: {d['path']}\n{d['body'].strip()}", f"procedure card {d['path']}",
            f'get_note("{d["path"]}")')
        used.add(d["path"])

    # 3. The passages closest to the situation, whole, whatever file they are in.
    job = job_of(task, kind)
    pages = 0 if first else passages.PAGES                 # CORE.md's header named the shared pages: leave the room to the notes
    room = LIMIT - len(text) - 2500 - (passages.SHARED_BUDGET if pages else 0)
    found_p = ps.find(task, [main, *close], job, budget=min(11000, max(5000, room)), pages=pages)
    names = [d["path"] for d in ix.docs if d["system"] == main and d["path"] not in used]

    def rest() -> str:
        ids = [p["id"] for k in found_p.values() for p in k]
        return ("\n\n" + passages.show(found_p, [main, *close])
                + "\n\n## What to do next\nThese passages fit the situation as it is now. Each time the person reports something "
                "new (a step done, an error, a different system) and before you say the job is finished, call find with what "
                f"has happened so far in a few sentences, and have={','.join(ids)} so that you get only what is new."
                + f"\n\n## Whole files on {main} (get_note)\n" + ", ".join(names))

    for k in ("outside", "records"):                       # over the limit: the weakest from other systems go first, then other sources
        while len(text) + len(rest()) > LIMIT and len(found_p[k]) > 1:
            found_p[k].pop()
    text += rest()
    return text, {"match": found["match"], "kind": kind, "job": job, "system": main, "close": close, "chars": len(text)}
