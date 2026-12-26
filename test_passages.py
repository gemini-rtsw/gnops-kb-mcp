"""python test_passages.py: tags, exact lookup, the other-system list and `have`, on a tiny made-up notes repo."""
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
ids = lambda f, k: [p["path"] for p in f[k]]  # noqa: E731

f = P.find("reboot the detector crate from the console", ["alpha"], "reboot")
assert "notes/alpha/reboot.md" in ids(f, "inside") and "notes/beta/reboot.md" not in ids(f, "inside"), "tag filter"
assert "notes/beta/reboot.md" in ids(f, "outside"), "the look-alike is shown apart, not hidden"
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

# shared pages (core/) have a list of their own, whatever system is named, and are never called another system's
(tmp / "notes/core/moving.md").write_text("---\ntitle: Moving house\ndescription: x\n---\n## Order\nPack the boxes, then book the van.\n")
(tmp / "notes/core/paint.md").write_text("---\ntitle: Paint\ndescription: x\n---\n## Order\nSand the wall, then book the van.\n")
Q = passages.Passages(lookup.Index().docs)
f = Q.find("the detector crate is packed, now book the van and the boxes", ["alpha"])
assert ids(f, "shared") == ["core/moving.md", "core/paint.md"] and "notes/alpha/reboot.md" in ids(f, "inside"), f["shared"]
assert not [p for k in ("inside", "outside") for p in ids(f, k) if p.startswith("core/")], "only in their own list"
f = Q.find("book the van", ["alpha"], pages=0)
assert not f["shared"] and "core/moving.md" in ids(f, "outside"), "ranked with the notes when the caller names them itself"

# records: every source is a file with one shape; sources take turns, apart from the notes, with source and date
import json  # noqa: E402
import records  # noqa: E402
src = tmp / "sources"
src.mkdir()
row = lambda k, t, **x: json.dumps({"key": k, "title": t, "text": "The detector crate stopped.", **x}) + "\n"  # noqa: E731
(src / "faults.jsonl").write_text("".join(row(f"FLT-{i}", f"Crate stopped {i}", systems=["alpha"], created="2020-01-02") for i in range(100, 160)) + "not json\n")
(src / "docs.jsonl").write_text(row("crate.txt", "Crate manual"))
records.DIR = str(src)
before = P.find("the detector crate stopped", ["alpha"])
P = passages.Passages(lookup.Index().docs)
f = P.find("the detector crate stopped", ["alpha"])
assert ids(f, "inside") == ids(before, "inside"), "60 fault records do not move the notes"
assert {p["source"] for p in f["records"][:2]} == {"faults", "docs"}, "a small source gets its turn"
assert ids(P.find("what was FLT-123"), "exact")[0] == "faults/FLT-123", "a ticket key finds its record"
shown = passages.show(f, ["alpha"])
assert "(faults, 2020-01-02, alpha)" in shown and "not reviewed" in shown, shown

f = {"exact": [], "shared": [], "inside": P.items[:1], "outside": P.items[:1] * 300, "records": P.items[-1:] * 300}
passages.fit(f, lambda: len(passages.show(f, [])))
assert len(passages.show(f, [])) <= passages.LIMIT and len(f["outside"]) == 1 < len(f["records"]), "over the limit: other systems go first"
np = passages.np
best, everyone, last = np.arange(500, 0, -1), np.ones(500, bool), np.arange(500) >= 499
assert 499 not in P._ranked([best], everyone) and 499 in P._ranked([best], everyone, last), "499 better ones of other systems do not push it out"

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
assert ids(P.find("reboot the detector crate", ["alpha"]), "inside"), "words and tags alone"
print("all passed; vectors", "on" if model else "off")
