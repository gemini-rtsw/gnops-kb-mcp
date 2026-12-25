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

# vectors: a passage is found through words it does not hold; without numpy the search still works
import embed  # noqa: E402
sim = None
if P.vec:
    toks = [["crate", "reset"], ["crate", "reset", "console"], ["reset", "console"], ["mirror", "cover"], ["mirror", "cover", "motor"], ["cover", "motor"]]
    embed.DIM = 2                              # two subjects, two dimensions
    sim = embed.Vectors(toks).query(["crate"])
    assert sim[2] > max(sim[3:]), "crate is nearer to reset, console than to mirror, cover"


# re-ranker: its order wins, and when it is missing or fails the first order stands
class Fake:
    def scores(self, q, texts):
        return [float("nine" in t) for t in texts]


class Broken:
    def scores(self, q, texts):
        raise RuntimeError("no")


real, P.reranker = P.reranker, None
first = [p["path"] for p in P.find("press ctrl-x on the alpha console")["inside"]]
P.reranker = Fake()
assert ids(P.find("press ctrl-x on the alpha console"), "inside")[0] == "notes/beta/reboot.md", "the re-ranker's order"
assert "notes/beta/reboot.md" in ids(P.find("press ctrl-x on the console", ["alpha"]), "outside"), "it cannot cross the tags"
P.reranker = Broken()
assert ids(P.find("press ctrl-x on the alpha console"), "inside") == first, "a failure keeps the first order"
if real:
    got = real.scores("how do I restart the crate", ["Press ctrl-x to reboot the crate.", "The mirror cover motor has a new belt."])
    assert got[0] > got[1], got
P.reranker = None
P.vec = None
assert ids(P.find("reboot the detector crate", ["alpha"]), "inside"), "words and tags alone"
print("all passed; vectors", "on" if sim else "off", "| re-ranker", "on" if real else "off")
