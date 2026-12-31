"""The multi-vector files in the release, against a stand-in for GitHub and for the model: python test_shelf.py (no network)."""
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

files: dict[int, dict] = {}                 # id -> {"name", "body", "state"}
seen: list[tuple] = []
fail: dict = {}                             # what goes wrong: {"get": name}, {"post": times}
count = [0]


class Hub(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append(("GET", self.path))
        if self.path.endswith("/releases/tags/kb-data"):
            rows = [{"name": f["name"], "id": i, "size": len(f["body"]), "state": f["state"], "url": f"http://localhost:{port}/asset/{i}",
                     "digest": "sha256:" + hashlib.sha256(f["body"]).hexdigest()} for i, f in files.items()]
            return self.answer(200, {"assets": rows, "upload_url": f"http://localhost:{port}/upload{{?name,label}}"})
        f = files.get(int(self.path.rpartition("/")[2]))
        if f is None:
            return self.answer(404, {})
        self.answer(200, f["body"][:-1] if fail.get("get") == f["name"] else f["body"])

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        name = parse_qs(urlparse(self.path).query)["name"][0]
        seen.append(("POST", name))
        if any(f["name"] == name for f in files.values()):
            return self.answer(422, {})
        count[0] += 1
        if fail.get("post"):
            fail["post"] -= 1
            files[count[0]] = {"name": name, "body": body[:3], "state": "starter"}
            return self.answer(502, {})
        files[count[0]] = {"name": name, "body": body, "state": "uploaded"}
        self.answer(201, {"id": count[0], "size": len(body), "url": f"http://localhost:{port}/asset/{count[0]}"})

    def do_PATCH(self):
        name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["name"]
        seen.append(("PATCH", name))
        assert not any(f["name"] == name for f in files.values())
        files[int(self.path.rpartition("/")[2])]["name"] = name
        self.answer(200, {})

    def do_DELETE(self):
        i = int(self.path.rpartition("/")[2])
        seen.append(("DELETE", files.get(i, {}).get("name")))
        self.answer(204 if files.pop(i, None) else 404, b"")

    def answer(self, code, body):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        assert self.headers.get("Authorization") == "Bearer t0ken"
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


web = http.server.ThreadingHTTPServer(("localhost", 0), Hub)
port = web.server_address[1]
threading.Thread(target=web.serve_forever, daemon=True).start()
data = Path(tempfile.mkdtemp())
os.environ.update(KB_DATA=str(data), NOTES_REMOTE="https://github.com/org/notes.git", GITHUB_TOKEN="t0ken", GITHUB_API=f"http://localhost:{port}")
sys.path.insert(0, str(Path(__file__).parent / "src"))
import numpy as np  # noqa: E402

import build_multi  # noqa: E402
import multi  # noqa: E402
import publish  # noqa: E402
import release  # noqa: E402
import shelf  # noqa: E402

multi.GROUPS, multi.NEAR = 16, 6
shelf.PART, shelf.TAIL, shelf.LOAD = 60_000, 55_000, 1e12           # of about 900 bytes a passage
publish.time.sleep = shelf.time.sleep = lambda s: None


class Fake(multi.Multi):
    weights = ""

    def __init__(self, where: str, release: bool = True):
        multi.CACHE = data / where
        self.name, self.lock, self.pool, self.made, self.release = "colbert-fake", threading.Lock(), multi.ThreadPoolExecutor(2), 0, release
        self._open()

    def _embed(self, texts):
        self.made += len(texts)
        out = []
        for t in texts:
            r = np.random.default_rng(int(hashlib.sha256((self.weights + t).encode()).hexdigest()[:8], 16))
            v = r.normal(size=(int(t.split()[0]), multi.WIDE))
            out.append(np.round(v / np.linalg.norm(v, axis=1, keepdims=True) * 127).astype("int8"))
        return out


def keyed(texts):
    return {hashlib.sha256(t.encode()).hexdigest()[:20]: t for t in texts}


def run(model, texts, first=False, before_send=lambda: None):
    with release.connect() as w:
        made = build_multi.build(model, keyed(texts), w, release.assets(w), first)
        if made:
            before_send()
            build_multi.send(made, model.name, w)
    return made


def names(end):
    return sorted(f["name"] for f in files.values() if f["name"].endswith(end))


def right(model, texts):
    """Every text has its own vectors, and they stand in the right groups."""
    e, truth = np.cumsum(model.count), Fake("nowhere")._embed(texts)
    for k, v in zip(keyed(texts), truth):
        i = model.keys[k]
        assert np.array_equal(model.rows[e[i] - model.count[i]:e[i]], v)
    assert np.array_equal(model.code, model._nearest(model.rows))


texts = [f"{5 + i % 9} text {i}" for i in range(400)]
source = np.zeros(1000, "int8")
own = Fake("own", release=False)
own.passages(texts, source[:len(texts)])
assert run(Fake("runner", release=False), texts) is None and not files, "nothing there: the pipeline doesn't start to embed it all"

# the first build, from a server's own files; an upload that breaks off is tried again
fail["post"] = 2
first = Fake("own", release=False)
run(first, texts, first=True)
assert first.made == 0 and names(".list") == ["colbert-fake.000001.list"] and len(names(".part")) == 6, names(".part")
assert all(f["state"] == "uploaded" for f in files.values())
assert [n for m, n in seen if m == "POST"][-1].endswith(".list"), "the list goes last"

# a server without anything takes it all and makes nothing; one that has it all doesn't even ask
new = Fake("new")
k = new.passages(texts, source[:len(texts)])
assert new.made <= shelf.SAMPLE * 6 and len(new.keys) == 400 and k["middle"] is not None and np.array_equal(new.middle, own.middle)
right(new, texts)
seen.clear()
Fake("new").passages(texts, source[:len(texts)])
assert not seen and not list((data / "new").glob("*tmp*"))
assert release.fetch() is False and not list(release.DIR.glob("colbert*")), "a server without multi-vector leaves them alone"

# a merge: only the small last part and what is new go up; the big ones stay
seen.clear()
big = {f["name"] for f in files.values() if f["name"].endswith(".part") and len(f["body"]) >= shelf.TAIL}
assert len(big) == 5
more = texts[2:] + [f"6 added {i}" for i in range(5)]
runner = Fake("runner", release=False)
run(runner, more)
assert runner.made <= 5 + shelf.SAMPLE and len([1 for m, _ in seen if m == "POST"]) == 2
gets = [p for m, p in seen if m == "GET" and "/asset/" in p]
assert len(gets) == 2, "loads the list and the small part, no other"
assert names(".list") == ["colbert-fake.000001.list", "colbert-fake.000002.list"] and big < set(names(".part")), "the state before stays readable"
new = Fake("new")
new.passages(more, source[:len(more)])
assert new.made <= 5
right(new, more)
seen.clear()
assert run(Fake("runner2", release=False), more) is None and not [1 for m, _ in seen if m != "GET"], "nothing new: nothing is sent"

# unused passages drop out once a quarter of a part is gone
few = more[150:]
run(Fake("runner3", release=False), few)
now = shelf.newest(release.assets(release.connect()), "colbert-fake")
release.get(release.connect(), now, data / "list")
left = shelf.read_list(data / "list")
held = {k for p in left["parts"] for k in p["keys"]}
assert held >= set(keyed(few)) and len(held) < len(more) - 100 and now["name"].startswith("colbert-fake.000003")
assert len(names(".list")) == 2 and "colbert-fake.000001.list" not in names(".list")
fresh = Fake("fresh")
fresh.passages(few, source[:len(few)])
right(fresh, few)
run(Fake("runner4", release=False), few + ["7 one more"])
kept = {p["name"] for p in left["parts"]}
assert len(set(names(".part")) - kept) == 1, "parts of neither the last list nor the one before are gone"

# another run published in between: this one stops and changes nothing
before = None


def other():
    global before
    run_files = build_multi.NEW
    build_multi.NEW = data / "other"
    run(Fake("runner5", release=False), few + ["8 theirs"])
    build_multi.NEW, before = run_files, dict(files)


try:
    run(Fake("runner6", release=False), few + ["9 mine"], before_send=other)
    raise AssertionError("must stop")
except SystemExit as e:
    assert "someone else" in str(e) and files == before

# a bad part is refused: cut short, or made with another model
part = max((f for f in files.values() if f["name"] in names(".part")), key=lambda f: len(f["body"]))
fail["get"] = part["name"]
short = Fake("short")
short.passages(few, source[:len(few)])
assert short.made > 24 and len(short.keys) == len(few), "embeds what it could not load"
right(short, few)
# the installer's load stops there instead, keeps what came, and the next try loads only the rest
last = left["parts"][-1]["name"] if left["parts"][-1]["name"] in names(".part") else sorted(names(".part"))[-1]
fail["get"], release.STRICT = last, True
strict = Fake("strict")
try:
    strict.passages(few, source[:len(few)])
    raise AssertionError("must stop")
except ValueError as e:
    assert last in str(e) and strict.made <= shelf.SAMPLE * len(names(".part"))
had = len(Fake("strict").keys)
assert 0 < had < len(few), had
fail.clear()
seen.clear()
again = Fake("strict")
again.passages(few, source[:len(few)])
right(again, few)
loaded = [files[int(p.rpartition("/")[2])]["name"] for m, p in seen if "/asset/" in p]
assert last in loaded and len(loaded) < 1 + len(names(".part")), loaded
release.STRICT = False
fail.clear()
Fake.weights = "another model"
wrong = Fake("wrong")
wrong.passages(few, source[:len(few)])
assert wrong.made >= len(few) and np.array_equal(wrong.rows[:wrong.count[0]], wrong._embed([few[0]])[0] if list(wrong.keys)[0] == next(iter(keyed(few))) else wrong.rows[:wrong.count[0]])
try:
    run(Fake("runner7", release=False), few + ["9 new model"])
    raise AssertionError("must stop")
except SystemExit as e:
    assert "Nothing was published" in str(e)
Fake.weights = ""

# a server with groups of its own: the vectors fit in, sorted into its own groups
odd = Fake("odd", release=False)
odd.passages([f"9 other {i}" for i in range(300)], np.zeros(300, "int8"))
odd = Fake("odd")
odd.passages(few, source[:len(few)])
assert not np.array_equal(odd.middle, own.middle)
right(odd, few)
# and one that has a few vectors but no groups yet takes the release's
small = Fake("small", release=False)
small.passages(few[:3], source[:3])
small = Fake("small")
small.passages(few, source[:len(few)])
assert np.array_equal(small.middle, own.middle)
right(small, few)

# two servers on the same files at once
kids = []
for a in (0, 60):
    if not (pid := os.fork()):
        try:
            os.environ["x"] = str(Fake("both").passages(few[a:a + 180], source[:180])["place"].max())
        except BaseException as e:  # noqa: BLE001
            print("the other process:", repr(e), flush=True)
            os._exit(1)
        os._exit(0)
    kids.append(pid)
assert not any([os.waitpid(p, 0)[1] for p in kids])
both = Fake("both")
assert len(both.keys) == len(set(both.keys)) == 240
right(both, few[:240])

# the other files: the old one stays until the new one is complete, and a run cut short in between is put right
for n, body in ((1, b"old"), (2, b"new")):
    (data / "abc.npz").write_bytes(body)
    publish.main([data / "abc.npz"])
    assert [f["body"] for f in files.values() if f["name"] == "abc.npz"] == [body]
at = next(i for i, f in files.items() if f["name"] == "abc.npz")
files[at]["name"] = "abc.npz.new"
publish.main([])
assert files[at]["name"] == "abc.npz" and not names(".new")
web.shutdown()
print("all passed")
