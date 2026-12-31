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

# a load that takes long: a note merged meanwhile is found, still marked as partial, and what the load ends with is whole and has it too
import threading  # noqa: E402
import time  # noqa: E402
until = lambda ok: any(ok() or time.sleep(0.05) for _ in range(400))  # noqa: E731
going, go_on, merged = threading.Event(), threading.Event(), []


def merge() -> None:                                                  # what notes.refresh() brings from GitHub
    if going.is_set() and not merged:
        (notes.REPO / "briefings/dome.md").write_text("---\ntitle: dome\ndescription: dome\n---\n# Dome\n\n## Gotchas\n- The quokka gate opens to 20 percent at most.\n")
        merged.append(1)


server._passages, server._indexed, server.REFRESH_SECONDS, server.pad.ON = None, "", 0.1, False
notes.refresh, notes.head = merge, lambda: f"commit{len(merged)}"
passages.Passages.add_vectors = lambda self: (going.set(), go_on.wait(20), real(self))
threading.Thread(target=server.refresher, daemon=True).start()
found = lambda: "quokka" in str(server._passages and server._passages.find("quokka gate").get("notes"))  # noqa: E731
assert going.wait(20) and until(found), "a note merged during the load is found before the load ends"
assert server._gap and "I can't tell yet" in server._gap, "and the answer still says that it is partial"
go_on.set()
assert until(lambda: not server._gap and server._indexed.startswith("commit1") and found()), "after the load: whole, with the new note"
server.reindex_words()
assert not server._gap and server._passages.find("zebra pump trips").get("faults"), "a partial search never replaces a whole one"
server.REFRESH_SECONDS = 3600

# the installer's load: 0 only when everything is there; a dropped connection is an error, not "go on without"
import release  # noqa: E402
notes.init = lambda: None
vec, passages.Passages.add_vectors = [None], lambda self: setattr(self, "vec", vec[0])
assert server.index_only() == 1, "no vectors: not complete"
vec[0] = [1]
assert server.index_only() == 0 and release.STRICT
release.url = lambda: "http://localhost:1/none"
assert server.index_only() == 1, "the release can't be read"
release.STRICT = False
assert release.fetch() is False, "a running server goes on with what it has"
for text, code in (("git clone failed: Cloning into '/data/notes.tmp'...\nfatal: could not read Username for 'https://github.com': No such device or address", 3),
                   ("git clone failed: fatal: Authentication failed for x", 3), ("git clone failed: remote: Repository not found.", 3),
                   ("git clone failed: Could not resolve host: github.com", 1), ("git clone failed: Remote branch x not found in upstream origin", 1)):
    def init(text=text):
        raise RuntimeError(text)
    notes.init = init
    assert server.index_only() == code, text
release.STRICT = False

# /health names what is in use now, not what is meant to be
assert server._meaning() == "none, words only"
server._passages.vec = [1]
assert server._meaning() == "one vector"
server._passages.many = {}
assert server._meaning() == "multi-vector"

# "there is none": the rule is in the instructions, early enough not to be cut, and where a search ends
assert server.tasks.ABSENT in server.build_instructions()[:4000]
assert server.tasks.ABSENT in server.tasks.again(server.tasks.FOLLOW, []) and server.tasks.ABSENT not in server.tasks.again(0, [])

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
