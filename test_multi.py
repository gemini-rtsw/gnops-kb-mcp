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
print("ok")
