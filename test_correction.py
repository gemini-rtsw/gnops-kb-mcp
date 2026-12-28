"""A correction keeps the old text, marked, beside the current one, and marks no more than what was wrong. No network, no model."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.update(KB_DATA=tempfile.mkdtemp(), NOTES_REMOTE="", KB_SOURCES="/none", EMBED_DIR="/none")
sys.path.insert(0, str(Path(__file__).parent / "src"))
import confidence  # noqa: E402
import correction as C  # noqa: E402
import passages  # noqa: E402

HEAD = "---\ntitle: Pump\ndescription: how the pump works\n---\n"
NOTE = HEAD + "\n# Pump\n\nThe limit is 40 units.\nIt runs all night.\n\n## Restart\n\n- Stop the feed first.\n- Wait 5 minutes\n  before the start.\n- Tell the crew.\n\n| part | where |\n|---|---|\n| belt | shelf 2 |\n"


def runs(text):
    return [(t.strip(), bool(m)) for t, m in passages._marked(text[len(HEAD):])]


new = C.in_note(NOTE, "notes/pump/a.md", "The limit is 40 units.", "The limit is 60 units.", "the maker's sheet says so")
assert "The limit is 60 units.\n\n<!-- status: older" in new and [t for t, m in runs(new) if m] == ["The limit is 40 units.\nIt runs all night."]
new = C.in_note(NOTE, "notes/pump/a.md", "wait 5 minutes before the start", "Wait 9 minutes before the start.", "seen; twice")
assert [t for t, m in runs(new) if m] == ["- Wait 5 minutes\n  before the start."], "only that bullet"
assert "- Stop the feed first.\n- Wait 9 minutes before the start.\n" in new and "- Tell the crew." in new and "seen, twice" in new
new = C.in_note(NOTE, "notes/pump/a.md", "| belt | shelf 2 |", "The belt is on shelf 7.", "moved")
assert "The belt is on shelf 7." in new and "| part | where |\n|---|---|\n| belt | shelf 2 |" in new
assert C.in_note(NOTE, "notes/pump/a.md", "not in there", "x", "y") is None
page = C.page(None, "pump", "ABC-1", "ABC-1: pump trips", "the cable was bad", "The driver was bad.", "found later")
m = passages.CORRECTS.search(page)
assert m[1] == "ABC-1" and passages._fields(m[2])["text"] == "the cable was bad"
assert confidence.holding("the cable was bad", ["We think the cable was bad.", "Nothing to see."]) == [0]
assert all(C.NO.match(x) for x in ("no", "No thanks", "don't save it", "later")) and not any(C.NO.match(x) for x in ("yes", "Yes, save it", "sure", "go ahead", "Not a problem, save it"))
print("ok")
