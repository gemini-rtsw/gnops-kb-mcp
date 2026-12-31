"""Multi-vector search ("late interaction", ColBERT): a vector for every word piece of a passage instead of one for all of it.

A passage scores the sum, over the pieces of the question, of the best match each finds in the passage. One vector for a
whole passage blurs its details, so passages about the same thing look alike; this keeps them apart. The price is the
size: about 150 vectors of 96 bytes a passage. They lie in one file that is mapped, not loaded, so the memory they take
is cache that the machine can take back.

To compare a question with all of them takes seconds, so the vectors are sorted into GROUPS of alike ones. A search looks
up the NEAR groups closest to each piece of the question, which gives every passage a rough score, and works out the
exact score only for the BEST of them, and the best of each source.

The model (answerai-colbert-small-v1, Apache-2.0) must be fed as it was trained: a marker after the first token, 1 for a
question and 2 for a passage; the question filled up with [MASK]; punctuation in passages left out.
Files in KB_DATA/multi: <model>.i8, the vectors one after the other; <model>.npz, whose they are, how many each has and
the group of each; <model>.groups.npy, the middle of each group, made once from the first big load. More than one process
may use them (`server.py --index` beside a running server): <model>.lock lets one write at a time, for the seconds it takes.
"""

import fcntl
import hashlib
import json
import os
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np

import progress
import shelf

MODEL = Path(os.environ.get("COLBERT_DIR", Path(__file__).resolve().parent / "colbert"))
CACHE = Path(os.environ.get("MULTI_CACHE", Path(os.environ.get("KB_DATA", "/data")) / "multi"))
THREADS = int(os.environ.get("EMBED_THREADS") or max(1, min(8, (os.cpu_count() or 2) // 2)))
WIDE, MOST, BATCH, SAVE, SLICE = 96, 512, 32, 2048, 3000     # numbers a vector; tokens read; texts at once; texts a save; vectors a slice
MASK = 103
WAIT = 900                                                    # seconds to wait for another process that writes; making the groups takes minutes
GROUPS, NEAR, BEST, EACH = 4096, 24, 6000, 400


class Multi:
    release = True                                      # look there for vectors before making them

    def __init__(self):
        import onnxruntime
        import tokenizers
        onnxruntime.disable_telemetry_events()
        opt = onnxruntime.SessionOptions()
        opt.intra_op_num_threads = THREADS
        opt.enable_cpu_mem_arena = False                # else it keeps the gigabytes a first big load needed
        weights = (MODEL / "model_int8.onnx").read_bytes()
        self.session = onnxruntime.InferenceSession(weights, opt, providers=["CPUExecutionProvider"])
        self.inputs = [i.name for i in self.session.get_inputs()]
        words = (MODEL / "tokenizer.json").read_bytes()
        vocab = json.loads(words)["model"]["vocab"]
        self.marks = np.array([vocab[c] for c in string.punctuation if c in vocab])
        self.tok = tokenizers.Tokenizer.from_file(str(MODEL / "tokenizer.json")).compile()
        self.cut = tokenizers.Truncation(max_length=MOST - 1)
        self.name = "colbert-" + hashlib.sha256(hashlib.sha256(weights).digest() + hashlib.sha256(words).digest()).hexdigest()[:12]
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(THREADS)
        self._open()

    # --- the files
    def _open(self) -> None:
        self.keys: dict[str, int] = {}
        self.count = np.zeros(0, "int64")
        self.rows = np.zeros((0, WIDE), "int8")
        self.code = np.zeros(0, "uint16")
        self.middle = None
        try:
            self.middle = np.load(CACHE / f"{self.name}.groups.npy")
        except Exception:      # noqa: BLE001  not enough passages yet
            pass
        try:
            with np.load(CACHE / f"{self.name}.npz") as z:
                keys, count, code = z["keys"].tolist(), z["count"].astype("int64"), z["code"]
            total = int(count.sum())
            rows = np.memmap(CACHE / f"{self.name}.i8", "int8", "r").reshape(-1, WIDE) if total else self.rows
        except Exception:      # noqa: BLE001  none yet, or cut short: made again
            return
        if len(keys) != len(count) or len(rows) < total or np.any(count < 0) or len(code) not in (0, total):
            print("multi-vector files refused: they don't belong together. Made again.", flush=True)
            return
        self.keys, self.count, self.rows, self.code = {k: i for i, k in enumerate(keys)}, count, np.asarray(rows[:total]), code

    @contextmanager
    def _writing(self):
        """One process at a time. The system frees the lock when its holder ends, however it ends. Whoever gets it reads the
        files again first: another may have added to them."""
        CACHE.mkdir(parents=True, exist_ok=True)
        with open(CACHE / f"{self.name}.lock", "a") as f:
            end = time.monotonic() + WAIT
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > end:
                        raise TimeoutError("another process has been writing the multi-vector files for too long") from None
                    time.sleep(0.1)
            self._open()
            yield

    def _append(self, keys: list[str], vectors: list, codes: list | None = None) -> None:
        """The vectors first, then the list that names them: cut short in between, the list still fits. Inside _writing()."""
        new = [i for i, k in enumerate(keys) if k not in self.keys]
        if not new:
            return
        keys, vectors, codes = [keys[i] for i in new], [vectors[i] for i in new], codes and [codes[i] for i in new]
        where = CACHE / f"{self.name}.i8"
        have = int(self.count.sum())
        if not have:
            where.unlink(missing_ok=True)              # started over in a new file: who still reads the old one keeps it
        with open(where, "r+b" if where.exists() else "w+b") as f:
            f.truncate(have * WIDE)
            f.seek(0, 2)
            for v in vectors:
                f.write(v.tobytes())
        count = np.concatenate([self.count, np.array([len(v) for v in vectors], "int64")])
        code = self.code
        if self.middle is not None and len(code) == have:
            code = np.concatenate([code, *(codes or [self._nearest(np.concatenate(vectors))])])
        self._list(list(self.keys) + keys, count, code)

    def _list(self, names: list[str], count, code) -> None:
        tmp = CACHE / f"{self.name}.{os.getpid()}.tmp.npz"
        np.savez(tmp, keys=np.array(names), count=count, code=code)
        tmp.replace(CACHE / f"{self.name}.npz")
        self._open()

    def use(self, groups) -> None:
        """Take these groups if there are none yet. Two sets don't mix: a vector's group is a number in one of them.
        Inside _writing()."""
        if self.middle is None:
            self.middle = groups
            self._save_groups()
            if len(self.keys):
                self._list(list(self.keys), self.count, self._nearest(self.rows))

    def add(self, keys: list[str], vectors: list, codes: list, groups) -> None:
        """Vectors made elsewhere with this model."""
        with self._writing():
            self.use(groups)
            self._append(keys, vectors, codes if np.array_equal(self.middle, groups) else None)

    def _save_groups(self) -> None:
        tmp = CACHE / f"{self.name}.{os.getpid()}.tmp.npy"
        np.save(tmp, self.middle)
        tmp.replace(CACHE / f"{self.name}.groups.npy")

    def _nearest(self, rows):
        """The group of each vector."""
        turned = self.middle.T
        cuts = range(0, len(rows), SLICE)
        got = self.pool.map(lambda a: np.argmax(rows[a:a + SLICE].astype("float32") @ turned, axis=1).astype("uint16"), cuts)
        return np.concatenate([np.zeros(0, "uint16"), *got])

    def _ungrouped(self) -> bool:
        return len(self.code) != len(self.rows) and len(self.rows) >= 100 * GROUPS

    def _group(self) -> None:
        """Make the groups, once: a few minutes for 40 million vectors."""
        dice = np.random.default_rng(1)
        some = self.rows[np.sort(dice.choice(len(self.rows), min(len(self.rows), 100 * GROUPS), replace=False))]
        self.middle = some[dice.choice(len(some), GROUPS, replace=False)].astype("float32")
        self.middle /= np.maximum(np.linalg.norm(self.middle, axis=1, keepdims=True), 1e-9)
        for _ in range(8):
            code = self._nearest(some).astype("int64")
            order = np.argsort(code, kind="stable")
            at = np.flatnonzero(np.diff(code[order], prepend=-1))
            self.middle[code[order][at]] = np.add.reduceat(some[order].astype("float32"), at, axis=0)
            self.middle /= np.maximum(np.linalg.norm(self.middle, axis=1, keepdims=True), 1e-9)
        self._save_groups()
        self._list(list(self.keys), self.count, self._nearest(self.rows))

    # --- the model
    def _run(self, ids, mask):
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        v = self.session.run(None, {k: feed[k] for k in self.inputs})[0]
        return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)

    def _tokens(self, texts: list[str], marker: int) -> list[list[int]]:
        return [[e.ids[0], marker, *list(e.ids)[1:]] for e in self.tok.encode_batch(texts, padding=None, truncation=self.cut)]

    def query(self, text: str):
        ids = self._tokens([text], 1)[0]
        full = np.full((1, -(-len(ids) // 32) * 32), MASK, "int64")
        full[0, :len(ids)] = ids
        mask = np.zeros_like(full)
        mask[0, :len(ids)] = 1
        return self._run(full, mask)[0].astype("float32")

    def _embed(self, texts: list[str]) -> list:
        enc, out = self._tokens(texts, 2), [None] * len(texts)
        order = sorted(range(len(enc)), key=lambda i: len(enc[i]))      # similar lengths together: little padding
        for at in range(0, len(order), BATCH):
            part = order[at:at + BATCH]
            ids = np.zeros((len(part), max(len(enc[i]) for i in part)), "int64")
            mask = np.zeros_like(ids)
            for r, i in enumerate(part):
                ids[r, :len(enc[i])], mask[r, :len(enc[i])] = enc[i], 1
            v = self._run(ids, mask)
            for r, i in enumerate(part):
                keep = (mask[r] == 1) & ~np.isin(ids[r], self.marks)
                out[i] = np.clip(np.round(v[r][keep] * 127), -127, 127).astype("int8")
        return out

    # --- the search
    def passages(self, texts: list[str], source) -> dict:
        """Makes what is missing and returns what scores() needs for these texts, each of one source."""
        with self.lock:
            want = [hashlib.sha256(t.encode()).hexdigest()[:20] for t in texts]
            if any(k not in self.keys for k in want):
                self._open()                           # another process may have made them
            if self.release:
                shelf.take(self, dict(zip(want, texts)), CACHE)
            made = 0
            while new := list({k: t for k, t in zip(want, texts) if k not in self.keys}.items()):
                part = new[:SAVE]
                vectors = self._embed([t for _, t in part])        # the slow part, without the lock
                with self._writing():
                    self._append([k for k, _ in part], vectors)
                made += len(part)
                progress.say(f"multi-vector: made here, {made} of {made + len(new) - len(part)} passages")
            if self._ungrouped():
                with self._writing():
                    if self._ungrouped():
                        progress.say("multi-vector: sorting into groups, once, a few minutes")
                        self._group()
            place = np.array([self.keys[k] for k in want], "int64")
            got = {"place": place, "rows": self.rows, "count": self.count, "end": np.cumsum(self.count), "middle": None}
            if len(self.code) == len(self.rows) and self.middle is not None:
                order = np.argsort(self.code, kind="stable")
                inside = np.repeat(np.arange(len(self.count), dtype="int32"), self.count)[order]
                got |= {"middle": self.middle, "inside": inside, "first": np.searchsorted(self.code[order], np.arange(GROUPS + 1))}
                of = np.full(len(self.count), -1)
                of[place] = np.unique(source, return_inverse=True)[1]
                got["members"] = [np.flatnonzero(of == c) for c in range(of.max() + 1)]
                live = np.flatnonzero((of >= 0) & (self.count > 0))
                got["usual"] = np.sort(np.random.default_rng(1).choice(live, min(len(live), 1000), replace=False))
            return got

    def _exact(self, q, which, k: dict):
        """The score of these passages, given by their place in the file, in order."""
        out = np.zeros(len(which), "float32")
        count, end, rows = k["count"][which], k["end"][which], k["rows"]
        full = np.flatnonzero(count)                    # a passage of punctuation only has no vector
        size = np.cumsum(count[full])
        cuts = np.unique(np.append(np.searchsorted(size, np.arange(0, size[-1] if len(size) else 0, SLICE)), len(full)))

        def part(a: int, b: int) -> None:
            mine = full[a:b]
            d = np.concatenate([rows[e - c:e] for e, c in zip(end[mine].tolist(), count[mine].tolist())]).astype("float32")
            start = np.cumsum(count[mine]) - count[mine]
            out[mine] = np.maximum.reduceat(q @ d.T, start, axis=1).sum(axis=0) / 127
        list(self.pool.map(part, cuts[:-1].tolist(), cuts[1:].tolist()))
        return np.maximum(out, 0)

    def scores(self, text: str, k: dict):
        """One score per text of passages(). With groups: exact for the best, and for all others the score of a usual passage."""
        q, n = self.query(text), len(k["count"])
        if k["middle"] is None:
            return self._exact(q, np.arange(n), k)[k["place"]]
        near = q @ k["middle"].T
        rough = np.zeros(n, "float32")
        for one in near:
            top = np.argpartition(-one, NEAR)[:NEAR + 1]
            top = top[np.argsort(one[top])]             # the closest group last, so that its value stays
            least, mine = one[top[0]], np.zeros(n, "float32")
            for g in top[1:].tolist():
                mine[k["inside"][k["first"][g]:k["first"][g + 1]]] = one[g] - least
            rough += mine

        def best(among, most: int):
            return among if len(among) <= most else among[np.argpartition(-rough[among], most)[:most]]
        which = np.unique(np.concatenate([best(np.arange(n), BEST), *[best(m, EACH) for m in k["members"]]]))
        out = np.full(n, float(np.median(self._exact(q, k["usual"], k))), "float32")
        out[which] = self._exact(q, which, k)
        return out[k["place"]]


_model: Multi | None = None
_tried = False


def load() -> Multi | None:
    """The model, loaded once. Without it the search goes on with one vector per passage (embed.py)."""
    global _model, _tried
    if _model is None and not _tried:
        _tried = True
        try:
            _model = Multi()
        except Exception as e:      # noqa: BLE001
            print(f"no multi-vector model, one vector per passage instead: {type(e).__name__}: {e}", flush=True)
    return _model
