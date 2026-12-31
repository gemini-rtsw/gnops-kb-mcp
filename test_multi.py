"""Checks src/multi.py and the one ranking without the model: python test_multi.py"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["KB_DATA"] = tempfile.mkdtemp()
os.environ["KB_ONE_RANKING"] = "on"
os.environ["KB_FIRST"] = "16000"
sys.path.insert(0, str(Path(__file__).parent / "src"))
import numpy as np  # noqa: E402

import multi  # noqa: E402
import passages  # noqa: E402
import records  # noqa: E402

multi.GROUPS, multi.NEAR, multi.BEST, multi.EACH = 16, 6, 60, 10
dice = np.random.default_rng(0)
topic = dice.normal(size=(20, multi.WIDE))


class Fake(multi.Multi):
    """Vectors around 20 topics instead of the model's; the text says which topic and how many."""
    def __init__(self):
        self.name, self.lock, self.pool, self.made = "fake", multi.threading.Lock(), multi.ThreadPoolExecutor(2), 0
        self._open()

    def _vec(self, text, n):
        r = np.random.default_rng(int(multi.hashlib.sha256(text.encode()).hexdigest()[:8], 16))
        v = topic[int(text.split()[0])] + r.normal(size=(n, multi.WIDE)) * 0.7
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def query(self, text):
        return self._vec(text, 8).astype("float32")

    def _embed(self, texts):
        self.made += len(texts)
        return [np.round(self._vec(t, int(t.split()[1])) * 127).astype("int8") for t in texts]


def exact(m, q, texts):
    e = np.cumsum(m.count)
    v = [m.rows[e[m.keys[k]] - m.count[m.keys[k]]:e[m.keys[k]]].astype("float32") / 127 for k in
         [multi.hashlib.sha256(t.encode()).hexdigest()[:20] for t in texts]]
    return np.array([(q @ x.T).max(1).sum() if len(x) else 0 for x in v])


texts = [f"{i % 20} {0 if i == 7 else 5 + i % 9} text {i}" for i in range(400)]
source = np.array(["a" if i % 10 else "b" for i in range(400)])
m = Fake()
k = m.passages(texts[:300], source[:300])
assert m.made == 300 and k["middle"] is not None, "groups are made once there are enough vectors"
k = m.passages(texts, source)
assert m.made == 400 and len(m.code) == len(m.rows) == m.count.sum(), "only new passages are made, and grouped"
for ask in ("3 question", "11 question"):
    want, got = exact(m, m.query(ask), texts), m.scores(ask, k)
    best = np.argsort(-want)[:10]
    assert np.allclose(got[best], want[best], atol=1e-3), "the best passages have their exact score"
    assert set(np.argsort(-got)[:10]) == set(best), "and nothing else gets before them"
assert m.scores("3 question", k)[7] < want.max(), "a passage without vectors does no harm"
again = Fake()
again.passages(texts, source)
assert again.made == 0, "kept over a restart"
(multi.CACHE / "fake.i8").write_bytes(b"")
broken = Fake()
broken.passages(texts, source)
assert broken.made == 400, "files that don't belong together are made again"

# two processes: neither loses what the other wrote, a reader keeps its file, a dead writer holds nobody up
multi.CACHE, multi.SAVE = multi.CACHE.parent / "two", 20


def beside(work) -> int:
    if not (pid := os.fork()):
        try:
            work()
        except BaseException as e:  # noqa: BLE001
            print("the other process:", repr(e), flush=True)
            os._exit(1)
        os._exit(0)
    return pid


def fill(a, b):
    time.sleep(max(0, start - time.time()))
    Fake().passages(texts[a:b], source[a:b])


start = time.time() + 1
kids = [beside(lambda a=a: fill(a, a + 200)) for a in (0, 100, 200)]
assert not any([os.waitpid(p, 0)[1] for p in kids]), "all of them end well"
m = Fake()
k = m.passages(texts, source)
assert m.made == 0 and len(m.keys) == 400 and len(m.rows) == m.count.sum() == (multi.CACHE / "fake.i8").stat().st_size // multi.WIDE
want = exact(m, m.query("3 question"), texts)
best = np.argsort(-want)[:10]
assert np.allclose(m.scores("3 question", k)[best], want[best], atol=1e-3), "every vector lies where the list says"
assert exact(m, topic[4:5].astype("float32"), [texts[4]])[0] > 0.5 * np.linalg.norm(topic[4]), "and is the passage's own"
(multi.CACHE / "fake.npz").write_bytes(b"")
Fake().passages(texts[:40], source[:40])
assert np.allclose(exact(m, m.query("3 question"), texts), want), "started over beside a reader: the reader still has all"


def die():
    with Fake()._writing():
        os.kill(os.getpid(), 9)


os.waitpid(beside(die), 0)
assert len(Fake().passages(texts[:60], source[:60])["place"]) == 60, "a dead writer's lock is free"
multi.WAIT = 0.3
with m._writing():
    pid = beside(lambda: Fake().passages(texts[300:310], source[300:310]))
    assert os.waitpid(pid, 0)[1], "gives up after WAIT"

# one ranking: the minimum per bucket, the return size, and a smaller answer
doc = [{"path": f"s{n}/{i}.md", "text": f"chiller pump number {i} stopped " + "word " * 90} for n in range(3) for i in range(40)]
P = passages.Passages.__new__(passages.Passages)
P.items = [{"id": str(i), "path": d["path"], "where": d["path"], "text": d["text"], "source": d["path"][:2], "systems": set(), "jobs": set(),
            "exact": [], "mark": None} for i, d in enumerate(doc)]
P.trust, P.vec, P.many, P.names, P.by_exact = None, None, None, set(), {}
P.source = np.array([p["source"] for p in P.items])
P.scores = lambda text: [np.where(P.source == "s0", 9.0, 1.0) + np.arange(len(P.items)) * 1e-4]
for size in (16000, 5500):
    got = {c: v for c, v in P.find("chiller pump", budget=size).items() if v}
    used = sum(len(p["text"]) + len(p["where"]) for v in got.values() for p in v)
    assert len(got) == (3 if size == 16000 else 2), "every bucket shows its best; a smaller answer has fewer buckets"
    assert len(got["s0"]) > 5 * len(got.get("s1", [])) and size * 0.9 < used <= size, "the rest goes to the best, up to the return size"
got = P.find("chiller pump", budget=16000, sizes={"s0": 1, "s1": 0, "s2": 1})
assert not got.get("s1") and got["s2"], "a source of size 0 is left out"
# buckets by type: sources that hold the same kind of text share one, however many they are
for p, t in zip(P.items, ["faults"] * 40 + ["manuals"] * 80):
    p["type"] = t
passages.BUCKETS_BY, passages.BUCKETS = "type", 2
first = P.find("chiller pump", budget=16000)
assert sum(len(first.get(s, [])) for s in ("s1", "s2")) == 1, "one minimum for the type, not one per source"
crowd = P.scores                                          # a type with nothing among the best 60 still gets its minimum
P.items += [dict(P.items[i], id=f"more{i}", path=f"s0/more{i}.md") for i in range(40)]
P.source = np.array([p["source"] for p in P.items])
seen = P.find("chiller pump", budget=16000)
assert any(p["type"] == "manuals" for v in seen.values() for p in v), "a type is not lost because another one fills the best 60"
del P.items[120:]
P.source, P.scores = np.array([p["source"] for p in P.items]), crowd
P.names = {"ted", "ag"}
P.items[119]["systems"], P.items[0]["systems"] = {"ted"}, {"ag"}
passages.SYSTEM_BUCKETS = 1
P.scores = lambda text: [np.where(P.source == "s0", 9.0, 1.0) + np.arange(len(P.items)) * 1e-4 + np.where(np.arange(len(P.items)) == 0, 3, 0)]
assert any("ag" in p["systems"] for v in P.find("chiller pump", budget=16000).values() for p in v)
# how a bucket is filled: its best passage even if long, only with a good match, and a passage counts in each of its buckets
passages.SYSTEM_BUCKETS, passages.BOOST = 0, 0
types = lambda r: {p["type"] for v in r.values() for p in v}
long = next(p for p in P.items if p["type"] == "manuals")
was = long["text"]
long["text"] = was + " x" * passages.BUCKET_MIN
place = P.items.index(long)
P.scores = lambda text: [np.where(P.source == "s0", 9.0, 5.0) + np.where(np.arange(len(P.items)) == place, 1, 0)]
taken = lambda: long["id"] in {p["id"] for v in P.find("chiller pump", budget=16000).values() for p in v}
assert not taken(), "longer than the bucket's room: skipped"
passages.BUCKET_BEST = True
assert taken(), "the best passage of a bucket is taken whole"
passages.BUCKET_BEST, long["text"] = False, was
passages.BUCKET_GOOD = 0.9
assert types(P.find("chiller pump", budget=16000)) == {"faults"}, "no room for a type without a good match"
passages.BUCKET_GOOD = 0.5
assert "manuals" in types(P.find("chiller pump", budget=16000))
passages.BUCKET_GOOD = 0
# by number of passages: whole ones, none left out for being long, and a cap in characters as the safety net
passages.BUCKETS_BY, passages.BUCKETS, passages.CHUNKS, passages.BUCKET_CHUNKS = "type", 2, 10, 2
long["text"] = was + " x" * 3000
ask = lambda **k: [p for v in P.find("chiller pump", budget=100, count=10, **k).values() for p in v]
assert len(ask()) == 10 and long["id"] in {p["id"] for p in ask()}, "ten passages, the long one among them"
assert sum(p["type"] == "manuals" for p in ask()) == 2, "each bucket is sure of its number"
twin = next(p for p in P.items if p["type"] == "manuals" and p is not long)
kept, twin["text"] = twin["text"], long["text"]
both_shown = lambda: sum(p["text"] == long["text"] for p in ask())
passages.BUCKET_CHUNKS = 5
assert both_shown() == 2
passages.REPEATS = "once"
assert both_shown() == 1 and len(ask()) == 10, "a copied text is shown once, and its place goes to another passage"
reminder = "Reminder for the night crew: read the {} page before you slew, park the dome shutter at the end, and write the time lost in the log"
long["text"], twin["text"] = reminder.format("12 May 2026"), reminder.format("3 June 2027")
shown_twice = lambda: sum(p["text"].startswith("Reminder for") for p in ask())
assert shown_twice() == 2, "not the same words"
passages.REPEATS = "dates"
assert shown_twice() == 1, "only the date differs"
twin["text"] = reminder.format("fault") + " book"
passages.REPEATS = "0.8"
assert shown_twice() == 1, "nearly the same words"
passages.REPEATS = "0.99"
assert shown_twice() == 2, "strict: they differ"
passages.REPEATS, passages.BUCKET_CHUNKS, twin["text"], long["text"] = "on", 2, kept, was + " x" * 3000
# a passage in several buckets: it counts less in its second one, and it is shown once
passages.BUCKETS_BY, passages.FITS = "fits", [1, 0.5]
for p in P.items:
    p["fits"] = [p["type"], "faults" if p["type"] == "manuals" else "manuals"]
ids = [p["id"] for p in ask()]
assert len(ids) == len(set(ids)) == 10, "in two buckets, shown once"
passages.GRADES = [1, 0.7, 0.4]
for p in P.items:
    p["fits"] = {p["type"]: 3, "nights": 1} if p["type"] == "faults" else {}
got = ask()
assert len(got) == 10 and len({p["id"] for p in got}) == 10, "none is allowed: no bucket, and still found"
passages.GRADES = [1, 1, 1]
for p in P.items:
    del p["fits"]
passages.BUCKETS_BY, passages.FITS = "type", [1]
passages.BUCKET_SHAPE = [1, 4]
assert sum(p["type"] == "manuals" for p in ask()) == 8, "graded: the second bucket is sure of four times as many"
passages.BUCKET_SHAPE = [4, 1]
assert sum(p["type"] == "manuals" for p in ask()) == 2, "the best gets more, the other still its own"
passages.BUCKET_SHAPE = []
share = lambda **k: sum(p["type"] == "manuals" for p in ask(**k))
passages.BUCKET_POOL = 0.4
plain = share(sizes={"gdocs": 4, "faults": 0.1})
passages.BUCKET_BOOST = 20
assert share(sizes={"gdocs": 4, "faults": 0.1}) >= plain and len(ask()) == 10, "what is asked for gets a larger bucket"
passages.BUCKETS_BY = "type/asked"
assert len(ask(systems=["gnirs"])) == 10
passages.BUCKETS_BY, passages.BUCKET_BOOST, passages.BUCKET_POOL = "type", 0, 0
passages.CAP = 8000
assert 0 < len(ask()) < 10 and sum(len(p["text"]) + len(p["where"]) for p in ask()) <= 8000, "the cap holds, with whole passages"
assert all(p["text"] in {q["text"] for q in P.items} for p in ask())
passages.CAP = 45000
found, passages.ONE = P.find("chiller pump", budget=100, count=10), True
passages.fit(found, lambda: 40000)
assert sum(len(v) for v in found.values()) == 10, "the answer as a whole drops nothing either, below the cap"
passages.CHUNKS, long["text"] = 0, was
home = Path(records.DIR)
home.mkdir(parents=True, exist_ok=True)
(home / "types.json").write_text('{"gdocs": "Documents", "gdocs/x1": "procedures"}')
assert records.types() == {"gdocs": "documents", "gdocs/x1": "procedures"} and "types.json" in records.stamp()
print("ok")
