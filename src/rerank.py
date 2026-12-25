"""The re-ranker: a small open model reads each candidate passage next to the question and scores the fit.

The first search (words and vectors) is quick and looks at every passage; this is slower, so it reads
only the best few. The model is ms-marco-MiniLM-L6-v2, 8-bit (Apache-2.0, 23 MB). The Dockerfile puts it in
the image, with its checksum pinned. It runs on this server's CPU and nothing is sent out.

Without the model or its packages load() returns None and the search keeps its first order.
"""

import os
import threading
from pathlib import Path

import embed  # noqa: F401  sets numpy's thread limit before numpy loads

DIR = Path(os.environ.get("RERANK_DIR", Path(__file__).parent / "reranker"))
THREADS = min(4, os.cpu_count() or 1)
BATCH = 8


class Reranker:
    def __init__(self):
        import numpy as np
        import onnxruntime
        import tokenizers
        self.np, self.lock = np, threading.Lock()
        opt = onnxruntime.SessionOptions()
        opt.intra_op_num_threads = THREADS
        self.session = onnxruntime.InferenceSession(str(DIR / "model.onnx"), opt, providers=["CPUExecutionProvider"])
        self.tok = tokenizers.Tokenizer.from_file(str(DIR / "tokenizer.json")).compile()
        self.cut = tokenizers.Truncation(max_length=512)      # question and passage together

    def scores(self, question: str, texts: list[str]) -> list[float]:
        """How well each text fits the question; higher is better."""
        np, out = self.np, [0.0] * len(texts)
        enc = self.tok.encode_batch([(question, t) for t in texts], padding=None, truncation=self.cut)
        rows = [(list(e.ids), list(e.type_ids)) for e in enc]
        by_len = sorted(range(len(rows)), key=lambda i: len(rows[i][0]))      # similar lengths together: little padding
        for at in range(0, len(by_len), BATCH):
            part = by_len[at:at + BATCH]
            n = max(len(rows[i][0]) for i in part)
            ids, kind, mask = (np.zeros((len(part), n), dtype="int64") for _ in range(3))
            for r, i in enumerate(part):
                k = len(rows[i][0])
                ids[r, :k], kind[r, :k], mask[r, :k] = rows[i][0], rows[i][1], 1
            with self.lock:
                got = self.session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": kind})[0]
            for r, i in enumerate(part):
                out[i] = float(got[r][0])
        return out


_model: Reranker | None = None


def load() -> Reranker | None:
    """The model, loaded once."""
    global _model
    if _model is None:
        try:
            _model = Reranker()
        except Exception as e:      # noqa: BLE001  a missing package, file or CPU feature: the search works without it
            print(f"no re-ranker, keeping the first order: {type(e).__name__}: {e}", flush=True)
    return _model
