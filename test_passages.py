"""python test_passages.py: tags, exact lookup, the categories' rooms, other systems and `have`, on a tiny made-up notes repo."""
import os
import sys
import tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ |= {"KB_DATA": str(tmp), "CORE_MODE": "small"}
sys.path.insert(0, str(Path(__file__).parent / "src"))
import lookup  # noqa: E402
import passages  # noqa: E402


def put(path, title, body, extra=""):
    p = tmp / "notes" / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\ntitle: {title}\ndescription: {title}\n{extra}---\n{body}\n")


for s in ("alpha", "beta", "gamma"):
    put(f"briefings/{s}.md", s, f"## Gotchas\n- {s} is an instrument.")
put("notes/alpha/reboot.md", "Detector crate", "## Reboot\nPress ctrl-x on the console, then wait five minutes.")
put("notes/beta/reboot.md", "Detector crate", "## Reboot\nPress ctrl-x on the console, then wait nine minutes.")
put("notes/gamma/label.md", "Data label", "## After a stop\n<!-- tags: system=alpha; job=reboot -->\nClear the label at 192.0.2.31 first.")
P = passages.Passages(lookup.Index().docs)
ids = lambda f, k: [p["path"] for p in f.get(k, [])]  # noqa: E731
apart = lambda f, k, who: [p["path"] for p in f.get(k, []) if passages.other(p, who)]  # noqa: E731

f = P.find("reboot the detector crate from the console", ["alpha"], "reboot")
assert ids(f, "notes")[0] == "notes/alpha/reboot.md" and apart(f, "notes", ["alpha"]) == ["notes/beta/reboot.md"], "the look-alike is shown, and named as another system's"
assert "ANOTHER SYSTEM, not tagged alpha" in passages.show(f, ["alpha"]).split("wait nine minutes")[0].rsplit("###", 1)[1], "marked in the text"
p = next(p for p in P.items if p["path"] == "notes/gamma/label.md")
assert p["human"] and p["systems"] == {"alpha"} and p["jobs"] == {"reboot"}, "a person's tag wins"
assert ids(P.find("what is 192.0.2.31", ["beta"]), "exact") == ["notes/gamma/label.md"], "exact address"
assert not P.find("what is 192.0.2.32", ["beta"])["exact"], "a near address is not a match"
assert not {x["id"] for k in P.find("reboot the crate", ["alpha"], have={p["id"] for p in P.items}).values() for x in k}, "have"

# CORE.md: without it the server stays on the full core; its header routes, and a bad line is skipped
import notes  # noqa: E402
import start_task  # noqa: E402
assert not notes.small() and notes.core_sections()[0].startswith("# How to find things"), "no CORE.md: full core"
(tmp / "notes/core").mkdir()
(tmp / "notes/core/steps.md").write_text("---\ntitle: Steps\ndescription: Steps for a planned change\n---\nSteps.\n")
(tmp / "notes/CORE.md").write_text("---\ntitle: Core\nread core/steps.md: kind tr\nread core/none.md: words (\ntickets: ABC=tr\n---\n# Short core\n")
assert notes.small() and notes.core_sections()[0] == "# Short core", "the header is not part of the core"
text, rec = start_task.start_task(lookup.Index(), P, "alpha work for ABC-123")
assert rec["kind"] == "tr" and rec["system"] == "alpha" and "- core/steps.md:" in text and "ABC-123: **not in the KB**" in text, text
assert "alpha is an instrument." in text, "warnings are always shown"
# searching in steps: every first answer asks for the follow-ups, the last one closes them
assert "follow-up 1 of 2, required" in text and "step=1 and have=" in text, "start_task asks for the first follow-up"
assert "step=2 and have=a,b" in start_task.again(1, ["a", "b"]) and "Follow-ups done" in start_task.again(2, ["a"])
assert (start_task.room(0), start_task.room(1)) == (start_task.FIRST, start_task.MORE) == (8000, 5500), "the sizes of the steps"
start_task.FOLLOW = 0                                                  # KB_FOLLOW=off: one full answer, nothing asked for
off, _ = start_task.start_task(lookup.Index(), P, "alpha work for ABC-123")
assert "follow-up" not in off and "## What to do next" in off and not start_task.again(0, ["a"]) and start_task.room(1) == passages.ROOM
start_task.FOLLOW = 2
os.environ |= {"KB_X": "off", "KB_Y": "on", "KB_Z": "3"}
assert [notes.number(n, 7) for n in ("KB_X", "KB_Y", "KB_Z", "KB_NONE")] == [0, 7, 3, 7], "a number and a switch in one"

# pages for every system (core/) are notes like the others: no list of their own, no system tag, so never another system's
(tmp / "notes/core/moving.md").write_text("---\ntitle: Moving house\ndescription: x\n---\n## Order\nPack the boxes, then book the van.\n")
(tmp / "notes/core/paint.md").write_text("---\ntitle: Paint\ndescription: x\n---\n## Order\nSand the wall, then book the van.\n")
Q = passages.Passages(lookup.Index().docs)
f = Q.find("the detector crate is packed, now book the van and the boxes", ["alpha"])
assert set(f) == {"exact", "notes"} and {"core/moving.md", "core/paint.md", "notes/alpha/reboot.md"} <= set(ids(f, "notes")), f
assert not [p for p in apart(f, "notes", ["alpha"]) if p.startswith("core/")], "a page for every system is nobody else's"

# every category is a file with one shape, and all of them, the notes too, share one room by the caller's weights
import json  # noqa: E402
import records  # noqa: E402
src = tmp / "sources"
src.mkdir()
row = lambda k, t, **x: json.dumps({"key": k, "title": t, "text": "The detector crate stopped.", **x}) + "\n"  # noqa: E731
(src / "faults.jsonl").write_text("".join(row(f"FLT-{i}", f"Crate stopped {i}", systems=["alpha"], created="2020-01-02") for i in range(100, 160))
                                  + row("FLT-900", "Crate stopped at beta", systems=["beta"])
                                  + row("FLT-901", "Quokka relay burnt", systems=["gamma"]) + "not json\n")
(src / "docs.jsonl").write_text(row("crate.txt", "Crate manual") + row("ABC-777", "Wombat upgrade"))
records.DIR = str(src)
before = P.find("the detector crate stopped", ["alpha"])
P = passages.Passages(lookup.Index().docs)
f = P.find("the detector crate stopped", ["alpha"])
assert ids(f, "notes")[:1] == ids(before, "notes")[:1], "61 fault records do not push the notes out"
assert set(f) == {"exact", "notes", "faults", "docs"}, "every category has a room of its own, however small it is"
chars = lambda f: sum(len(p["text"]) + len(p["where"]) for v in f.values() for p in v)  # noqa: E731
w = passages.weights("faults=4, docs=0, notes=0")
g = P.find("the detector crate stopped", ["alpha"], sizes=w)
assert w == {"faults": 4, "docs": 0, "notes": 0} and set(g) == {"exact", "faults"}, "the caller sizes every category, the notes like the rest"
assert chars(f) <= passages.ROOM and chars(g) <= passages.ROOM and len(P.find("crate", sizes={"faults": 0, "docs": 0, "notes": 0})) == 4, "one total; all zero is even"
small = P.find("the detector crate stopped", ["alpha"], budget=3000, sizes={"notes": 0, "docs": 0})
assert 2000 < chars(small) <= 3000, "what the others don't use goes to the one that can"
# room by match: the category that matches the situation best gets room from those that match it badly; off: the weights as given
part = lambda f, c: sum(len(p["text"]) + len(p["where"]) for p in f.get(c, []))  # noqa: E731
even = {"faults": 1, "docs": 1, "notes": 1}
on = P.find("the detector crate stopped", budget=3000, sizes=even)
passages.MATCH = 0
off = P.find("the detector crate stopped", budget=3000, sizes=even)
passages.MATCH = 8
assert part(on, "faults") > part(off, "faults") and part(on, "notes") <= part(off, "notes"), "room by match"
assert "faults" not in P.find("the detector crate stopped", sizes={"faults": 0}), "0 still leaves a category out"
assert ids(P.find("what was FLT-123"), "exact")[0] == "faults/FLT-123", "a ticket key finds its record"
p = next(p for p in P.items if p["path"] == "faults/FLT-100")
assert p["systems"] == {"alpha"} and "fault" not in p["jobs"] and next(p for p in P.items if p["path"] == "docs/crate.txt")["systems"] == set(), "tagged like a note"
assert set(apart(f, "faults", ["alpha"])) <= {"faults/FLT-900", "faults/FLT-901"} and "faults/FLT-900" in apart(P.find("crate stopped at beta", ["alpha"]), "faults", ["alpha"]), "the system tag counts in every category"
# start_task looks in every category: a system is matched, and a ticket is found, where only a record has it
text, rec = start_task.start_task(lookup.Index(), P, "the quokka relay burnt, see ABC-777 and ABC-778")
assert rec["system"] == "gamma" and "faults/FLT-901" in text and "No match" not in text, text
assert "ABC-777: in docs/ABC-777" in text and "ABC-778: **not in the KB**" in text and "In no category of the KB: " in text, text
text, rec = start_task.start_task(lookup.Index(), P, "wombat upgrade")
assert rec["match"] == "none" and "docs/ABC-777" in text, "no system fits: what fits is still shown"
shown = passages.show(f, ["alpha"])
assert "(faults/FLT-100; 2020-01-02; alpha | " in shown and "(notes/alpha/reboot.md; " in shown and "## faults: closest in meaning" in shown, shown

big = lambda path, who, n: [{**P.items[0], "path": path, "systems": {who}}] * n  # noqa: E731
f = {"exact": [], "notes": big("a", "alpha", 2) + big("b", "beta", 300), "faults": big("c", "alpha", 300)}
passages.fit(f, lambda: len(passages.show(f, ["alpha"])), ["alpha"])
assert len(passages.show(f, ["alpha"])) <= passages.LIMIT and len([p for p in f["notes"] if p["path"] == "a"]) == 2, "over the limit: another system's go first"
np = passages.np
best, everyone, last = np.arange(500, 0, -1), np.ones(500, bool), np.arange(500) >= 499
assert 499 not in P._ranked([best], everyone) and 499 in P._ranked([best], everyone, last), "499 better ones of other systems do not push it out"

# a record that is already one piece is not cut again, however long; the same text without the mark is
long = "\n\n".join(f"Step {i}: turn the zebrafish valve a quarter and read the gauge before you go on." for i in range(30))
cutdir = Path(tempfile.mkdtemp())
for name, extra in (("whole", {"cut": True}), ("plain", {})):
    (cutdir / f"{name}.jsonl").write_text(json.dumps({"key": "V-1", "title": "Valve", "text": long, **extra}) + "\n")
assert len(passages._record_items(cutdir / "whole.jsonl")) == 1 < len(passages._record_items(cutdir / "plain.jsonl"))

# history: older text stays, is labelled, and the current text comes first; a record is marked from the note that corrects it
def doc(path, body, status=""):
    return {**next(d for d in lookup.Index().docs if d["path"].startswith("notes/alpha/")), "path": path, "title": path, "body": body, "meta": {"tags": "", "status": status}}


docs = lookup.Index().docs + [
    doc("notes/alpha/feed-old.md", "## Feed\n<!-- status: older; now=notes/alpha/feed.md; since=2026-12-02; why=the feed moved -->\nThe zebra feed runs on hostone.\n\nThe zebra log is kept a week."),
    doc("notes/alpha/feed.md", "## Where it runs\nThe feed is a service on hosttwo.\n<!-- corrects: FLT-101; why=it was the fuse -->"),
    doc("notes/alpha/guess.md", "The quagga valve sticks.\n\n<!-- status: uncertain; why=seen once -->\nThe quagga valve sticks when cold.")]
P = passages.Passages(docs)
f = P.find("zebra feed hostone", ["alpha"])
got = ids(f, "notes")
assert got.index("notes/alpha/feed.md") < got.index("notes/alpha/feed-old.md"), got
shown = passages.show(f, ["alpha"])
assert "OLDER, kept for the history" in shown and "Why: the feed moved" in shown and "status:" not in shown, shown
assert "it was the fuse" in passages.show(P.find("FLT-101"), []), "the correcting note marks the ticket"
marks = [p["mark"] and p["mark"]["status"] for p in P.items if p["path"] == "notes/alpha/guess.md"]
assert marks == [None, "uncertain"], marks
# saving: what an edit takes out is looked for in other files, marked text is not brought up again
left = P.left_behind("notes/alpha/x.md", "x", "The quagga valve sticks when opened. It is a matter of the season.", "The quagga valve was replaced and works.", {"notes/alpha/x.md"})
assert "notes/alpha/guess.md" in [p["path"] for p in left] and not any(p["mark"] for p in left), left
P = passages.Passages(lookup.Index().docs)

# vectors: a passage is found through words it does not hold, each text is embedded once; without the model words still work
import embed  # noqa: E402
if model := embed.load():
    P.add_vectors()
    n = len(model.keys)
    P.add_vectors()
    assert len(model.keys) == n and model._read(embed.CACHE)[1].shape[0] == n, "kept, not embedded again"
    v = model.passages(["Press ctrl-x to reboot the crate.", "The mirror cover motor has a new belt."]) @ model.query("how do I restart the electronics")
    assert v[0] > v[1], v
P.vec = None
assert ids(P.find("reboot the detector crate", ["alpha"]), "notes"), "words and tags alone"
print("all passed; vectors", "on" if model else "off")
