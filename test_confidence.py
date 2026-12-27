"""Reports follow the words: cut the text again and they are still on it, correct it and they are gone. No network, no model."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
import confidence as C  # noqa: E402

A, B = "The pump controller needs a full power cycle after its network cable was changed.", "Fill the tank to the upper line before the first run of the night shift begins."
rep = [{"path": "docs/x", "quote": A, "said": "wrong", "by": "one"}, {"path": "docs/x", "quote": B, "said": "worked", "by": "one"}]
item = lambda t, path="docs/x": {"path": path, "text": t}  # noqa: E731

assert C.place(rep, [item(A + "\n" + B)]) == [[0], [0]]
assert C.place(rep, [item(A), item(B), item(A, "docs/y")]) == [[0], [1]], "cut again; the same words in another file are not touched"
assert C.place(rep, [item("The pump controller recovers by itself, no action is needed."), item(B)]) == [[], [1]], "corrected: its report is gone"
f = C.factors(rep, [item(A), item(B), item("something else entirely, never reported on")])
assert f[0] < 1 < f[1] and f[2] == 1
many = C.factors([{**rep[1], "by": str(n)} for n in range(50)], [item(B)])
assert abs(many[0] - (1 + C.UP * C.ENOUGH)) < 1e-6, "fifty count as much as ENOUGH"
assert C.factors([rep[1]] * 50, [item(B)])[0] == f[1], "one session counts once"
print("ok")
