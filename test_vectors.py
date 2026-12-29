"""Vectors that don't fit the model must not get into the search: python test_vectors.py (needs numpy; a stand-in for the model)."""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

data = Path(tempfile.mkdtemp())
os.environ.update(KB_DATA=str(data), EMBED_DIR=str(data / "model"))
sys.path.insert(0, str(Path(__file__).parent / "src"))
import numpy as np  # noqa: E402

import embed  # noqa: E402

texts = [f"passage {n}" for n in range(300)]
runs: list[int] = []


class Model(embed.Embedder):
    """Same files and name for every `weights`: what a change of the weights file alone looks like."""

    def __init__(self, weights: str, stamp: str = ""):
        self.weights, self.name, self.stamp = weights, "standin", stamp or f"stamp-{weights}"
        self._open()

    def _run(self, some):
        runs.append(len(some))
        v = np.stack([np.random.default_rng(int(hashlib.sha256((self.weights + t).encode()).hexdigest()[:8], 16)).normal(size=384) for t in some])
        return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype("float32")


def clean() -> None:
    for d in (embed.CACHE, embed.RELEASE):
        d.mkdir(parents=True, exist_ok=True)
        for f in d.iterdir():
            f.unlink()
    runs.clear()


def put(where: Path, weights: str, stamp: str | None = None, change=lambda v: v) -> None:
    v = change(Model.__new__(Model).__class__._run(type("W", (), {"weights": weights})(), texts).astype("float16"))
    np.savez(where / "standin.npz", keys=np.array([embed._key(t) for t in texts]), vectors=v, **({"model": stamp} if stamp else {}))
    runs.clear()


def right(m: Model) -> bool:
    return bool(np.allclose(m.passages(texts), Model._run(m, texts), atol=0.01))


# good files, with and without a stamp: used, and only the sample is embedded
for stamp in ("stamp-A", None):
    clean()
    put(embed.RELEASE, "A", stamp)
    m = Model("A")
    m.passages(texts)
    assert runs == [embed.SAMPLE] and not m.refused, (stamp, runs)

# wrong files: refused, and every vector in use is the right one
turned = lambda v: np.roll(v, 1, axis=0)  # noqa: E731
wrong = {"another model, stamped": ("B", "stamp-B", lambda v: v), "another model, no stamp": ("B", None, lambda v: v),
         "another model under our stamp": ("B", "stamp-A", lambda v: v), "rows out of order": ("A", "stamp-A", turned),
         "not numbers": ("A", "stamp-A", lambda v: v * np.nan), "rows missing": ("A", "stamp-A", lambda v: v[:-5])}
for what, (weights, stamp, change) in wrong.items():
    clean()
    put(embed.RELEASE, weights, stamp, change)
    m = Model("A")
    assert right(m) and "release" in m.refused, what
    m.refill()
    assert right(m), f"{what}: still right when the bad file is read again"
    assert right(Model("A")), f"{what}: nothing bad was kept on disk"

    clean()                                   # the same file as our own store, a good one in the release
    put(embed.CACHE, weights, stamp, change)
    put(embed.RELEASE, "A", "stamp-A")
    m = Model("A")
    assert right(m) and "vectors" in m.refused and "release" not in m.refused, what
    assert max(runs[:-1]) <= embed.SAMPLE, f"{what}: the release fills in, nothing is embedded anew"

    clean()                                   # the pipeline: stops, and load() doesn't swallow it
    put(embed.RELEASE, weights, stamp, change)
    before = (embed.RELEASE / "standin.npz").read_bytes()
    embed.STRICT = True
    try:
        Model("A").passages(texts)
        raise AssertionError(f"{what}: the pipeline went on")
    except embed.WrongVectors as e:
        assert not isinstance(e, Exception) and "Nothing was published" in str(e)
    embed.STRICT = False
    assert (embed.RELEASE / "standin.npz").read_bytes() == before

# a good store stays when the release turns bad later
clean()
put(embed.RELEASE, "A", "stamp-A", lambda v: v)
m = Model("A")
m.passages(texts)
texts += ["a new passage"]
put(embed.RELEASE, "B")
m.refill()
runs.clear()
assert right(m) and runs[0] <= embed.SAMPLE and runs[1] == 1, "only the new passage is embedded"

# what we write carries the stamp
clean()
m = Model("A")
m.passages(texts)
m.export(texts, embed.RELEASE)
for d in (embed.CACHE, embed.RELEASE):
    with np.load(d / "standin.npz") as z:
        assert str(z["model"]) == "stamp-A"
print("all passed")
