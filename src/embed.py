"""Vectors for the passages, so that text on the same subject is found when the words differ.

A small open model (granite-embedding-small-english-r2, Apache-2.0) turns each passage into 384 numbers on
this server's CPU; nothing is sent out. Each text is embedded once: the vectors are kept under KB_DATA by the
hash of the text, so after a change only the new passages cost time. Most come ready-made with the notes repo's
release (release.py).

Without the model, load() returns None and the search runs on words and tags alone.
"""

import hashlib
import os
import threading
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")     # leave the host its cores; read when numpy loads
os.environ["ORT_DISABLE_TELEMETRY"] = "1"               # onnxruntime reports its use to Microsoft otherwise
import numpy as np  # noqa: E402

DIR = Path(os.environ.get("EMBED_DIR", Path(__file__).parent / "embedder"))
CACHE = Path(os.environ.get("EMBED_CACHE", Path(os.environ.get("KB_DATA", "/data")) / "vectors"))
RELEASE = Path(os.environ.get("KB_DATA", "/data")) / "release"
THREADS = int(os.environ.get("EMBED_THREADS") or max(1, min(8, (os.cpu_count() or 2) // 2)))
MOST, BATCH, SAVE = 512, 16, 4000       # tokens read of a text; texts at once; texts between two saves


def _key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:20]


class Embedder:
    def __init__(self):
        import onnxruntime
        import tokenizers
        onnxruntime.disable_telemetry_events()
        opt = onnxruntime.SessionOptions()
        opt.intra_op_num_threads = THREADS
        self.session = onnxruntime.InferenceSession(str(DIR / "model.onnx"), opt, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tok = tokenizers.Tokenizer.from_file(str(DIR / "tokenizer.json")).compile()
        self.cut = tokenizers.Truncation(max_length=MOST)
        self.name = hashlib.sha256((DIR / "model.onnx").read_bytes()).hexdigest()[:12]
        self.lock = threading.Lock()
        self.keys, self.kept = self._read(CACHE)
        self.refill()

    def _run(self, texts: list[str]):
        enc = [list(e.ids) for e in self.tok.encode_batch(texts, padding=None, truncation=self.cut)]
        out = None
        order = sorted(range(len(enc)), key=lambda i: len(enc[i]))      # similar lengths together: little padding
        for at in range(0, len(order), BATCH):
            part = order[at:at + BATCH]
            n = max(len(enc[i]) for i in part)
            ids, mask = np.zeros((len(part), n), "int64"), np.zeros((len(part), n), "int64")
            for r, i in enumerate(part):
                ids[r, :len(enc[i])], mask[r, :len(enc[i])] = enc[i], 1
            feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            v = self.session.run(["last_hidden_state"], {k: x for k, x in feed.items() if k in self.inputs})[0][:, 0]
            v = v / np.linalg.norm(v, axis=1, keepdims=True)
            out = np.zeros((len(enc), v.shape[1]), "float32") if out is None else out
            out[part] = v
        return out

    def query(self, text: str):
        return self._run([text])[0]

    # kept between restarts: one row per text, found by the hash of the text
    def _read(self, where: Path):
        try:
            with np.load(where / f"{self.name}.npz") as z:
                return {k: i for i, k in enumerate(z["keys"].tolist())}, z["vectors"]
        except Exception:      # noqa: BLE001  none yet, or cut short: embed again
            return {}, None

    def refill(self) -> None:
        """Take in the vectors of the release that are not here yet."""
        with self.lock:
            keys, rows = self._read(RELEASE)
            new = [k for k in keys if k not in self.keys]
            if new:
                rows = rows[[keys[k] for k in new]]
                self.kept = rows if self.kept is None else np.vstack([self.kept, rows])
                for k in new:
                    self.keys[k] = len(self.keys)

    def export(self, texts: list[str], where: Path) -> str:
        """The vectors of these texts and no others, as a file for the release."""
        keys = list(dict.fromkeys(_key(t) for t in texts))
        tmp = where / f"{self.name}.tmp.npz"
        np.savez(tmp, keys=np.array(keys), vectors=self.kept[[self.keys[k] for k in keys]])
        return tmp.replace(where / f"{self.name}.npz").name

    def _write(self, keys: list[str], rows) -> None:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = CACHE / f"{self.name}.{os.getpid()}.tmp.npz"
        np.savez(tmp, keys=np.array(keys), vectors=rows)
        tmp.replace(CACHE / f"{self.name}.npz")

    def passages(self, texts: list[str]):
        """One row per text; only texts not seen before are embedded."""
        with self.lock:
            want = [_key(t) for t in texts]
            new = [i for i, k in enumerate(want) if k not in self.keys]
            new = list({want[i]: i for i in new}.values())
            for at in range(0, len(new), SAVE):
                part = new[at:at + SAVE]
                got = self._run([texts[i] for i in part]).astype("float16")
                self.kept = got if self.kept is None else np.vstack([self.kept, got])
                for i in part:
                    self.keys[want[i]] = len(self.keys)
                self._write(list(self.keys), self.kept)
                print(f"embedded {at + len(part)} of {len(new)} new passages", flush=True)
            return self.kept[[self.keys[k] for k in want]].astype("float32")


_model: Embedder | None = None


def load() -> Embedder | None:
    """The model, loaded once."""
    global _model
    if _model is None:
        try:
            _model = Embedder()
        except Exception as e:      # noqa: BLE001  a missing file, package or CPU feature: the search works without it
            print(f"no embedding model, searching by words and tags only: {type(e).__name__}: {e}", flush=True)
    return _model
