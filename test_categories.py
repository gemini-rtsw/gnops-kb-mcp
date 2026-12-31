"""python test_categories.py: the category list, the tags file, and what a passage gets that nobody has read. No model."""
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ |= {"KB_DATA": str(tmp), "CORE_MODE": "small", "KB_ONE_RANKING": "on", "KB_BUCKETS_BY": "category", "KB_CATEGORIES": "north"}
sys.path.insert(0, str(Path(__file__).parent / "src"))
import categories  # noqa: E402
import lookup  # noqa: E402
import numpy as np  # noqa: E402
import passages  # noqa: E402
import records  # noqa: E402
import release  # noqa: E402

(tmp / "notes/briefings").mkdir(parents=True)
(tmp / "notes/notes/alpha").mkdir(parents=True)
(tmp / "notes/briefings/alpha.md").write_text("---\ntitle: alpha\ndescription: alpha\n---\n## Gotchas\n- alpha is an instrument.\n")
(tmp / "notes/notes/alpha/pump.md").write_text(
    "---\ntitle: Pump\ndescription: Pump\n---\n## Swap\nTake the pump out and put the spare in.\n\n## By hand\n<!-- tags: type=recovery -->\nStart the pump again with the red button.\n")
rel, own = tmp / "release", tmp / "sources"
rel.mkdir()
own.mkdir()


def source(where, name, *keys, text="The pump of {} stopped."):
    (where / name).write_text("".join(json.dumps({"key": k, "title": k, "text": text.format(k), "cut": True}) + "\n" for k in keys))


def make():
    return passages.Passages(lookup.Index().docs)


def of(ps, key):
    return next(p for p in ps.items if p["path"].endswith(key) or key in p["where"])


source(rel, "tickets.jsonl", "T1", "T2")
source(rel, "docs.jsonl", "D1", "D2", "D3")
source(own, "docs.local.jsonl", "L1")
assert make().categories is None, "no list: said in the log, and buckets go by source"
assert records.names() == ["docs", "tickets"] and {p["source"] for p in make().items if "L1" in p["path"]} == {"docs"}, "a local file adds to the release's"
source(own, "docs.jsonl", "H1")
assert {p["path"] for p in make().items if p["source"] == "docs"} == {"docs/H1", "docs/L1"}, "one of the same name takes its place"
(own / "docs.jsonl").unlink()

(rel / "categories-north.toml").write_text(
    '[records]\ntickets = "changes"\n' + "".join(f'[categories.{c}]\nname = "{c}"\nbelongs = "x"\nnot_here = "y"\n' for c in ("changes", "recovery", "design")))
before = records.stamp()
ids = {k: of(make(), k)["id"] for k in ("T1", "D1", "D2", "D3", "L1")}
with gzip.open(rel / "tags-north.tsv.gz", "wt") as f:
    f.write(f"{ids['T1']}\tdesign:3,changes:2\n{ids['D1']}\trecovery:3,gone:2\n{ids['D2']}\t\n{ids['L1']}\tdesign:2,changes:1\nnot a line\n")
assert records.stamp() != before, "new tags: a new index"
P = make()
assert of(P, "T1")["fits"] == {"changes": 3, "design": 3} and next(iter(of(P, "T1")["fits"])) == "changes", "a record's source decides, what was read comes after"
assert of(P, "T2")["fits"] == {"changes": 3}
assert of(P, "D1")["fits"] == {"recovery": 3}, "a category that is not in the list is left out"
assert of(P, "D2")["fits"] == {}, "read, and none fits"
assert of(P, "By hand")["fits"] == {"recovery": 3}, "a person's tag in the note goes first"
assert {P.items[i]["where"] for i in P.unread} >= {"D3: D3", "Pump > Swap"} and of(P, "D3")["fits"] == {}

vec = np.tile([0.0, 0.0, 1.0], (len(P.items), 1))        # as add_vectors() would: D3 lies beside L1, the swap beside D1
for k, v in {"D1": [1, 0, 0], "L1": [0, 1, 0], "D3": [0.1, 0.995, 0], "Swap": [0.995, 0.1, 0]}.items():
    vec[P.items.index(of(P, k))] = v
P.categories.near(P.items, P.unread, vec)
assert of(P, "D3")["fits"] == {"design": 3} and of(P, "Swap")["fits"] == {"recovery": 3}, "text nobody has read goes by what it is close to"
assert "3 categories" in P.categories.about() and "by nearness" in P.categories.about()

P.scores = lambda text: [np.array([9.0 if p["source"] == "docs" else 1.0 for p in P.items])]
passages.CHUNKS, passages.BUCKETS = 4, 3
shown = [next(iter(p["fits"]), "") for v in P.find("pump", budget=100, count=4).values() for p in v]
assert {"changes", "recovery", "design"} <= set(shown), "every category has its place, though the documents match best"

# saving: each section added or changed needs one category of the list; what is left alone is not asked about
now = (tmp / "notes/notes/alpha/pump.md").read_text()
ask = lambda new, old=now: P.untagged("notes/alpha/pump.md", old, new, {"alpha"})  # noqa: E731
assert ask(now) == [], "nothing changed"
more = now + "\n## Oil\n{}Use the thin oil.\n"
assert len(ask(more.format(""))) == 1 and "Oil" in ask(more.format(""))[0] and "no type" in ask(more.format(""))[0]
assert ask(more.format("<!-- tags: type=design; system=alpha; job=install -->\n")) == []
assert "not one category" in ask(more.format("<!-- tags: type=oil -->\n"))[0] and "not one category" in ask(more.format("<!-- tags: type=design,recovery -->\n"))[0]
assert "job=oiling is not known" in ask(more.format("<!-- tags: type=design; job=oiling -->\n"))[0]
assert "system=omega is not known" in ask(more.format("<!-- tags: type=design; system=omega -->\n"))[0]
assert len(ask(now.replace("put the spare in", "fit the spare"))) == 1, "a changed text lost what was read of it"
assert ask(now.replace("description: Pump\n", "description: Pump\ntags: type=design\n") + "\n## Oil\nThin.\n") == [], "a tag in the header holds for the whole file"
assert ask(now, "") and "By hand" not in " ".join(ask(now, "")), "a new file: every section without a tag"
assert "- recovery: recovery. x Not here: y" in P.categories.guide()
import correction  # noqa: E402
swap = of(P, "Swap")
fixed = correction.in_note(now, "notes/alpha/pump.md", "put the spare in", "Take the pump out and fit the new one.", "no spare left")
assert fixed.index("## Swap") < fixed.index("fit the new one") < fixed.index("status: older") < fixed.index("put the spare in"), "under its heading"
table = correction.in_note("---\ntitle: x\n---\n## Hosts\n<!-- tags: type=design -->\n| a | b |\n|---|---|\n| one | two |\n", "p", "| one | two |", "One is three.", "moved")
assert table.index("## Hosts") < table.index("type=design") < table.index("One is three") < table.index("| a | b |")
assert "## Swap\n<!-- tags: type=recovery -->\n" in correction.tagged(fixed, swap, "recovery", P, given=False), "a corrected section keeps its kind"
assert correction.tagged(fixed, of(P, "By hand"), "design", P, given=True) == fixed, "a section that has its tag keeps it"
page = correction.page(None, "alpha", "D1", of(P, "D1")["where"], "stopped", "It ran.", "wrong pump")
page = correction.tagged(page, of(P, "D1"), "recovery", P, given=False)
assert f"## {of(P, 'D1')['where']}\n<!-- tags: type=recovery -->\n<!-- corrects: D1;" in page

(own / "categories-north.toml").write_text('[records]\ntickets = "nowhere"\n[categories.changes]\nname = "x"\n')
assert make().categories is None, "a list that contradicts itself is not used"
(own / "categories-north.toml").unlink()
for name, ours in {"tags-gn.tsv.gz": 1, "categories-gn.toml": 1, "about.json": 1, "a.npz": 1, "colbert-1.000001.list": 0, "x.toml": 0}.items():
    assert bool(release.OURS.fullmatch(name)) == bool(ours), name
print("ok")
