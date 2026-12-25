"""Vectors for the passages, so that text on the same subject is found when the words differ.

  build(token_lists) -> Vectors or None;  Vectors.query(tokens) -> similarity to each passage

The dimensions are learned from the notes themselves (LSA): words used in the same passages end up
near each other. No model, no download, nothing leaves the server, and they are rebuilt whenever a
note changes. An open embedding model would replace build() and query() and nothing else.
Without numpy build() returns None and the search runs on words and tags alone.
"""

import math
import os
from collections import Counter

# Leave the host its cores: with all of them, two servers starting together stall each other.
# Read when numpy loads, so it is set here, before anything loads it.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")

DIM = 150
SAMPLE = 4000      # learn the dimensions from at most this many passages; the rest are projected
CHUNK = 2000       # rows held in memory at once


class Vectors:
    def __init__(self, token_lists: list[list[str]]):
        import numpy as np
        self.np = np
        n = len(token_lists)
        df = Counter(w for t in token_lists for w in set(t))
        words = sorted(w for w, c in df.items() if 2 <= c < max(n * 0.3, 3))
        self.vocab = {w: i for i, w in enumerate(words)}
        self.idf = [math.log(n / df[w]) for w in words]
        step = max(1, math.ceil(n / SAMPLE))
        m = self._matrix(token_lists[::step])
        val, vec = np.linalg.eigh(m @ m.T)
        keep = [i for i in range(len(val) - 1, -1, -1) if val[i] > 1e-6][:DIM]
        self.terms = (m.T @ vec[:, keep]) / np.sqrt(val[keep])
        self.docs = np.vstack([self._project(token_lists[i:i + CHUNK]) for i in range(0, n, CHUNK)])

    def _unit(self, m):
        return m / (self.np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)

    def _matrix(self, token_lists: list[list[str]]):
        m = self.np.zeros((len(token_lists), len(self.vocab)), dtype="float32")
        for r, tokens in enumerate(token_lists):
            for w, c in Counter(tokens).items():
                i = self.vocab.get(w)
                if i is not None:
                    m[r, i] = (1 + math.log(c)) * self.idf[i]
        return self._unit(m)

    def _project(self, token_lists: list[list[str]]):
        return self._unit(self._matrix(token_lists) @ self.terms).astype("float32")

    def query(self, tokens: list[str]) -> list[float]:
        return (self.docs @ self._project([tokens])[0]).tolist()


def build(token_lists: list[list[str]]) -> Vectors | None:
    try:
        return Vectors(token_lists) if len(token_lists) > 1 else None
    except ImportError:
        print("numpy is not installed: searching by words and tags only, no vectors", flush=True)
        return None
