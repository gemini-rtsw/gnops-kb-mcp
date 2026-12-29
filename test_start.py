"""Right after a start on a new version the other sources are not in yet: every answer has to say so, and stop saying it once they are."""
import json
import os
import sys
import tempfile
from pathlib import Path

data = Path(tempfile.mkdtemp())
os.environ.update(KB_DATA=str(data), NOTES_REMOTE="", KB_SOURCES=str(data / "sources"), EMBED_DIR="/none", CORE_MODE="small")
sys.path.insert(0, str(Path(__file__).parent / "src"))
import notes  # noqa: E402
import passages  # noqa: E402
import server  # noqa: E402

notes.init()
(notes.REPO / "CORE.md").write_text("---\ntitle: core\n---\nShort core.\n")
(data / "sources").mkdir()
(data / "sources/faults.jsonl").write_text(json.dumps({"key": "ABC-1", "title": "pump trips", "text": "The zebra pump trips at night."}) + "\n")
server.set_mode()

seen, real = [], passages.Passages.add_vectors
passages.Passages.add_vectors = lambda self: (seen.append((server._gap, server._passages.find("zebra pump trips").get("faults"))), real(self))
server.reindex()
assert "NOT EVERYTHING WAS SEARCHED" in seen[0][0] and "faults" in seen[0][0] and not seen[0][1], "first the notes alone, and it says so"
assert server._gap == "" and server._passages.find("zebra pump trips").get("faults"), "then all of it"

seen.clear()
server._passages, server._indexed = None, ""                          # the next start: the index was kept
server.reindex()
assert "by words only" in seen[0][0] and seen[0][1] and server._gap == ""

# sizes: the session chooses in every call; the server has no split of its own
assert server._sizes("faults=4, notes=1, nosuch=3") == {"faults": 4, "notes": 1}
for none in ("", "nosuch=3", "more faults please"):
    try:
        server._sizes(none)
        raise SystemExit(f"a call without sizes was let through: {none!r}")
    except ValueError as e:
        assert "faults, notes" in str(e), e
import inspect  # noqa: E402
for tool in (server.start_task, server.find):
    assert inspect.signature(tool).parameters["sizes"].default.is_required(), "sizes can't be left out"
print("ok")
