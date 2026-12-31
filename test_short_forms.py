"""python test_short_forms.py: acronyms collected from the documents, and a question searched with both forms. No model."""
import os
import sys
import tempfile
from pathlib import Path

os.environ |= {"KB_DATA": tempfile.mkdtemp(), "CORE_MODE": "small", "KB_ONE_RANKING": "on"}
sys.path.insert(0, str(Path(__file__).parent / "src"))
import numpy as np  # noqa: E402
import passages  # noqa: E402
from short_forms import ShortForms  # noqa: E402

DOCS = {"a": "The half wave plate (HWP) turns.", "b": "HWP | half wave plate |\nWFS | wavefront sensor |", "c": "Half-wave plates (HWPs) are clean.",
        "d": "A real time computer (RTC) runs.", "e": "The cold plate (HWP) is no such thing; (see) the note.", "f": "It moves."}
items = [{"path": k, "text": t} for k, t in DOCS.items()]
F = ShortForms(items)
assert F.of == {"half wave plate": "HWP"}, "two documents have to define it, and by its first letters"
assert F.shorten("Do the Half-Wave plates turn?") == "Do the HWPs turn?" and F.shorten("a real time computer") == "a real time computer"
two = ShortForms([{"path": str(i), "text": f"the main power unit ({s})"} for i, s in enumerate(["MPU", "MPU", "MPU", "MpU", "MpU"])])
assert two.of == {"main power unit": "MPU"}, "the most common short form"
assert ShortForms([]).shorten("anything") == "anything"


# the search: the passage that says only HWP is found by somebody who writes the name out; without the setting it is not
P = passages.Passages.__new__(passages.Passages)
P.items = [dict(passages._piece("docs", f"docs/{k}", k, t, "", "", set(), None)) for k, t in DOCS.items()]
P.source, P.names, P.trust, P.vec, P.many, P.by_exact = np.array(["docs"] * len(P.items)), set(), None, None, True, {}
P._bm25 = lambda words: np.zeros(len(P.items), "float32")
asked = []


class Model:
    def scores(self, text, k):
        asked.append(text)
        return np.array([1, 1, 1, 1, 2, 9 if "HWP" in text else 1], "float32") if "plate" in text or "HWP" in text else np.ones(6, "float32")


passages.multi.load = lambda: Model()
passages.BOOST = 0
first = lambda: next(p["path"] for v in P.find("where is the half wave plate", budget=16000).values() for p in v)  # noqa: E731
assert first() == "docs/e" and len(asked) == 1, "off: as written only"
P.forms = F
asked.clear()
P.find("does it move", budget=16000)
assert len(asked) == 1, "nothing to shorten: one search"
asked.clear()
got = [p["path"] for v in P.find("where is the half wave plate", budget=16000).values() for p in v]
assert asked == ["where is the half wave plate", "where is the HWP"] and {"docs/e", "docs/f"} <= set(got[:2]), "each passage keeps the better score"
print("ok")
