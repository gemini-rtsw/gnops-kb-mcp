"""The release download, against a stand-in for GitHub: python test_release.py (needs httpx and numpy, no network)."""
import gzip
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

files: dict[str, tuple[int, bytes]] = {}
seen: list[str] = []


class Hub(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append(self.path)
        if self.headers.get("Authorization") != "Bearer t0ken":
            return self.answer(404, b"")
        if self.path == "/repos/org/notes/releases/tags/kb-data":
            if not files:
                return self.answer(404, b"")
            rows = [{"name": n, "id": i, "size": len(b), "digest": "sha256:" + hashlib.sha256(b).hexdigest(),
                     "url": f"http://localhost:{port}/asset/{n}"} for n, (i, b) in files.items()]
            return self.answer(200, json.dumps({"assets": rows}).encode())
        name = self.path.rpartition("/")[2]
        self.answer(200, b"cut short" if name in broken else files[name][1])

    def answer(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


broken: set[str] = set()
web = http.server.ThreadingHTTPServer(("localhost", 0), Hub)
port = web.server_address[1]
threading.Thread(target=web.serve_forever, daemon=True).start()
data = Path(tempfile.mkdtemp())
os.environ.update(KB_DATA=str(data), NOTES_REMOTE="https://github.com/org/notes.git", GITHUB_TOKEN="t0ken", GITHUB_API=f"http://localhost:{port}")
sys.path.insert(0, str(Path(__file__).parent / "src"))
import records  # noqa: E402
import release  # noqa: E402

row = json.dumps({"key": "FLT-1", "title": "Crate stopped", "text": "It stopped.", "systems": ["alpha"]})
assert release.fetch() is False, "no release yet"
files["faults.jsonl.gz"] = (1, gzip.compress(row.encode()))
files["../bad.npz"] = (2, b"x")
assert release.fetch() is True and [r["key"] for r in records.load()] == ["FLT-1"]
assert not (data / "bad.npz").exists(), "only plain file names"
before = len(seen)
assert release.fetch() is False and len(seen) == before + 1, "nothing new: one question, no download"
stamp = records.stamp()
files["faults.jsonl.gz"] = (3, gzip.compress((row + "\n" + row.replace("FLT-1", "FLT-2")).encode()))
broken.add("faults.jsonl.gz")
assert release.fetch() is False and len(list(records.load())) == 1, "a broken download keeps the file we had"
broken.clear()
assert release.fetch() is True and len(list(records.load())) == 2 and records.stamp() != stamp
(data / "sources").mkdir()
(data / "sources" / "faults.jsonl").write_text(row.replace("FLT-1", "MINE-1"))
assert [r["key"] for r in records.load()] == ["MINE-1"], "a file put here by hand goes first"
files["tickets.jsonl.gz"] = files.pop("faults.jsonl.gz")
release.fetch()
assert not (data / "release" / "faults.jsonl.gz").exists(), "taken out of the release: gone here"
web.shutdown()
web.server_close()
assert release.fetch() is False, "no connection: carry on"
print("all passed")
