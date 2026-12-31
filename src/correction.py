"""A person says that something in the KB is wrong: the session asks "Can I save the correction?", and only a yes saves it.

Part of the small core; KB_ASK=off turns it off. find and start_task then end with ASK, and save_correction takes the person's yes in their own
words. What it makes is a proposal like any other, reviewed before anyone sees it. The old text stays, marked, under the current one.
A passage that lives outside the notes (a ticket, a manual) is corrected from a page of the notes, notes/<system>/corrections.md.
"""

import os
import re
import time

import passages

ON = os.environ.get("KB_ASK", "on").strip().lower() != "off"
ASK = ("\n\n---\nIf the person tells you that something in these passages is wrong or out of date, work with what they say, and end that same "
       "reply with the question: \"Can I save the correction?\" Say in one line what you would save. Call save_correction only after their "
       "yes to that question. No answer or a no: don't save, and don't ask about it again. Nothing corrected: don't mention saving.")
NO = re.compile(r"\s*(no|nope|nah|don'?t|do not|not now|later|skip|never)\b", re.I)


def _one(text: str) -> str:
    return " ".join(text.replace("-->", "").replace("<!--", "").replace(";", ",").split())


def in_note(text: str, path: str, wrong: str, right: str, why: str) -> str | None:
    """The note with the current fact in place and the old paragraph kept under it, marked. None if the words are not in it."""
    want = " ".join(wrong.split()).lower()
    head = re.match(r"---\n.*?\n---\n", text, re.S)
    start, day = head.end() if head else 0, time.strftime("%Y-%m-%d")
    mark = f"<!-- status: older; now={path}; since={day}; why={_one(why)} -->"
    for m in re.finditer(r"(?:(?!\n\s*\n).)+", text[start:], re.S):
        para = m[0].strip("\n")
        if want not in " ".join(para.split()).lower() or not want:
            continue
        lines, lo, hi = para.split("\n"), 0, None
        if len(lines) > 1 and re.match(r"\s*(#|\||[-*] |\d+\. )", lines[-1]):      # a list or table: only the item that is wrong
            first = [i for i, ln in enumerate(lines) if re.match(r"\s*(#|\||[-*] |\d+\. )", ln)] or [0]
            for a, b in zip(first, first[1:] + [len(lines)]):
                if want in " ".join(" ".join(lines[a:b]).split()).lower():
                    lo, hi = a, b
        lead = 0                                 # a heading and its tag line stay on top, also without an empty line under them
        while lead < len(lines) - 1 and (lines[lead].startswith("#") or passages.TAGLINE.match(lines[lead])):
            lead += 1
        lo = max(lo, lead) if hi is None or hi > lead else lo
        old = "\n".join(lines[lo:hi])
        before, after = "\n".join(lines[:lo]), "\n".join(lines[hi:]) if hi is not None else ""
        if old.lstrip().startswith("|"):         # a row can't carry a mark: the table stays whole, the correction goes above it
            new = f"Correction ({day}): {right.strip()} The row with \"{_one(wrong)[:120]}\" is out of date: {_one(why)}\n\n" + "\n".join(lines[lead:])
            new = "\n".join(lines[:lead]) + "\n\n" * bool(lead) + new
        else:
            bullet = re.match(r"\s*(?:[-*]|\d+\.) ", old)
            now = right.strip() if not bullet or re.match(r"\s*(?:[-*]|\d+\.) ", right) else bullet[0] + right.strip()
            new = "\n\n".join(x for x in (before + ("\n" if before and bullet else "\n\n" if before else "") + now, f"{mark}\n{old}", after) if x)
        at = start + m.start() + (len(m[0]) - len(m[0].lstrip("\n")))
        return text[:at] + new + text[at + len(para):]
    return None


def page(text: str | None, system: str, key: str, title: str, wrong: str, right: str, why: str) -> str:
    """notes/<system>/corrections.md with one more correction of a record that nobody can edit."""
    text = text or (f"---\ntitle: Corrections of tickets and documents ({system})\ndescription: What turned out to be wrong in fault reports, tickets, "
                    f"manuals and logs about {system}, and what holds instead\n---\n\n# Corrections of tickets and documents ({system})\n")
    return (text.rstrip("\n") + f"\n\n## {_one(title)}\n<!-- corrects: {key}; text={_one(wrong)}; why={_one(why)} -->\n"
            f"{right.strip()}\n\n{key} says otherwise ({time.strftime('%Y-%m-%d')}): {_one(why)}\n")


def tagged(text: str, p: dict, kind: str, ps: "passages.Passages", given: bool) -> str:
    """The corrected section with its category, so that the new text needs no guess. A section whose other passages are of another
    kind stays as it is, unless the session chose the category: the tag would count for all of them."""
    if not kind:
        return text
    note = p["source"] == passages.NOTES
    if note and not given and {next(iter(q["fits"]), "") for q in ps.items if (q["path"], q["where"]) == (p["path"], p["where"])} != {kind}:
        return text
    name = p["where"].split(" > ")[-1] if note else _one(p["where"])
    heads = list(re.finditer(rf"(?m)^##+ {re.escape(name)}[ \t]*\n", text))
    if not heads or note and len(heads) > 1:
        return text
    at = heads[-1].end()                                # on the page of corrections the newest is the last
    rest = text[at:]
    end = re.search(r"(?m)^#{1,4} ", rest)
    if passages.TAGLINE.search(rest[:end.start() if end else None]):
        return text                                     # has its tags already
    return f"{text[:at]}<!-- tags: type={kind} -->\n{rest}"


def piece(ps: "passages.Passages", pid: str) -> dict | None:
    return next((p for p in ps.items if p["id"] == pid.strip("[] ")), None)
