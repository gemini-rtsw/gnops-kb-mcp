"""Categories: what kind of text each passage is, for the buckets of a search (KB_BUCKETS_BY=category).

Two files, from the notes repo's release or put by hand beside the sources (KB_SOURCES), which goes first. Each site can have its own:
KB_CATEGORIES names the pair to use.
  categories-<name>.toml   the list, made and changed by the team:
      [records]                      sources whose entries are all one kind of record: that category is their main one
      tickets = "changes"
      [categories.changes]           one table per category; the texts are for the people and models that sort by them
      name = "Changes and plans"
      belongs = "What was asked for, planned or decided."
      not_here = "How the job is done (work)."
  tags-<name>.tsv[.gz]     what a model read, one line per passage: its id, a tab, its categories, the best first, each with a fit
      (3 what it is about, 2 a good part of it, 1 touches it):   0a1b2c3d<tab>changes:3,work:1
A passage gets its categories from, in this order: a person's tag in the note (type=<category>), the source it came from
([records]), its line in the tags file, and for text nobody has read yet, the NEAR tagged passages closest to it in meaning.
"""

import gzip
import os
import re
import tomllib
from collections import Counter
from pathlib import Path

import numpy as np

import records

NAME = os.environ.get("KB_CATEGORIES", "").strip().lower() or "gn"
NEAR = 9                # Measured 2026-12-30 against a model's reading: 81 % the same for documents, 55 % for notes
LINE = re.compile(r"[0-9a-f]{8}\t(?:[\w-]+:[123](?:,[\w-]+:[123])*)?")


def _file(*names: str) -> Path | None:
    for d in (Path(records.DIR), Path(os.environ.get("KB_DATA", "/data")) / "release"):
        for n in names:
            if (d / n).exists():
                return d / n
    return None


def files() -> list[Path]:
    return [p for p in (_file(f"categories-{NAME}.toml"), _file(f"tags-{NAME}.tsv.gz", f"tags-{NAME}.tsv")) if p]


class Categories:
    def __init__(self):
        """Raises if the list cannot be used; load() says so and goes on without."""
        listed = _file(f"categories-{NAME}.toml")
        if listed is None:
            raise FileNotFoundError(f"no categories-{NAME}.toml")
        data = tomllib.loads(listed.read_text(encoding="utf-8"))
        self.names = {str(k).lower(): v for k, v in data["categories"].items()}
        self.records = {str(s).lower(): str(c).lower() for s, c in data.get("records", {}).items()}
        if wrong := set(self.records.values()) - set(self.names):
            raise ValueError(f"[records] names categories that are not in the list: {', '.join(sorted(wrong))}")
        self.tags, self.bad = {}, 0
        if tags := _file(f"tags-{NAME}.tsv.gz", f"tags-{NAME}.tsv"):
            with (gzip.open if tags.suffix == ".gz" else open)(tags, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if not LINE.fullmatch(line):
                        self.bad += 1
                        continue
                    fits = [x.split(":") for x in line[9:].split(",") if x]
                    self.tags[line[:8]] = {c: int(n) for c, n in fits if c in self.names}
        if self.bad:
            print(f"categories: {self.bad} lines of {tags.name} are not in the right form, skipped", flush=True)
        self.said = Counter()

    def put(self, items: list[dict]) -> list[int]:
        """Gives each passage its categories ("fits"). Returns those nobody has read, which have none until near() is asked."""
        left = []
        self.said = Counter()
        for i, p in enumerate(items):
            read = self.tags.get(p["id"])
            if p["type"] in self.names:                            # set by a person in the note
                p["fits"], how = {p["type"]: 3}, "by a person"
            elif main := self.records.get(p["source"]):
                p["fits"] = dict([(main, 3), *((c, n) for c, n in (read or {}).items() if c != main)][:3])
                how = "by source"
            elif read is not None:
                p["fits"], how = read, "read"
            else:
                p["fits"], how = {}, "by nearness"
                left.append(i)
            self.said[how] += 1
        return left

    def near(self, items: list[dict], left: list[int], vec) -> None:
        """The main category of the NEAR closest passages that were read, the closer ones counting more."""
        known = [i for i, p in enumerate(items) if p["id"] in self.tags and p["source"] not in self.records]
        if vec is None or not left or not known:
            return
        rows = np.asarray(vec)[known].astype("float32")
        main = [next(iter(self.tags[items[i]["id"]]), "") for i in known]
        for at in range(0, len(left), 512):
            part = left[at:at + 512]
            alike = np.asarray(vec)[part].astype("float32") @ rows.T
            k = min(NEAR, len(known))
            best = np.argpartition(-alike, k - 1, axis=1)[:, :k]
            for r, i in enumerate(part):
                votes = Counter()
                for j in sorted(best[r].tolist(), key=lambda j: (-alike[r, j], j)):
                    votes[main[j]] += max(float(alike[r, j]), 0.0) ** 8
                c = votes.most_common(1)[0][0]
                items[i]["fits"] = {c: 3} if c else {}

    def guide(self) -> str:
        """The list as a session that saves something needs it."""
        return "\n".join(f"- {k}: {c.get('name', k)}. {c.get('belongs', '')} Not here: {c.get('not_here', 'nothing')}" for k, c in self.names.items())

    def about(self) -> str:
        return f"{NAME}: {len(self.names)} categories; passages " + ", ".join(f"{n} {how}" for how, n in self.said.most_common())


def load() -> Categories | None:
    try:
        return Categories()
    except Exception as e:      # noqa: BLE001  a search without them is better than none
        print(f"categories not used, buckets go by source: {type(e).__name__}: {e}", flush=True)
        return None


if __name__ == "__main__":          # KB_SOURCES=<dir with the files> KB_CATEGORIES=<name>: are they right? For the notes repo's pipeline
    c = Categories()
    print(f"{NAME}: {len(c.names)} categories, {len(c.tags)} passages read")
    raise SystemExit(bool(c.bad))
