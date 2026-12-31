"""The multi-vector files (multi.py) in the kb-data release: read by the servers, written by build_multi.py.

They are 100 times the size of the notes, so nobody moves them all for one new note. They lie in parts of up to 1 GB
that are never changed, only replaced by a part of another name:
  <model>.<hash>.part    the vectors one after the other, 96 bytes each, then the group of each, 2 bytes
  <model>.<number>.list  which parts belong together, with size and checksum; whose the vectors are; the groups
The list goes up last and the highest number counts. So a run that is cut short changes nothing, and parts of two states
never mix. The list before the last stays with its parts, for a server that is just reading it.
A merge replaces only the last, small part. A big part is made again when a quarter of its passages are gone.

A server takes the parts that hold passages it lacks, and of those only what it lacks. It checks size and checksum, and
embeds a few of the passages again, before it uses one. Servers without multi-vector never touch these files.
"""

import hashlib
import json
import os
import random
import re
import time
from pathlib import Path

import numpy as np

import progress
import release

WIDE = 96
PART, TAIL, GONE = 1_000_000_000, 64_000_000, 0.25     # bytes of a full part; below TAIL the next run joins it; share of unused passages
AT_ONCE, SAMPLE, ALIKE = 10_000, 24, 0.9               # passages a save; passages embedded again to check a part; how alike they must be
EMBED, LOAD = 40, 20_000_000                           # passages embedded and bytes loaded in a second, roughly: which is quicker


def number(name: str, model: str) -> int:
    """The number of a list of this model, 0 for any other file."""
    m = re.fullmatch(re.escape(model) + r"\.(\d+)\.list", name)
    return int(m[1]) if m else 0


def newest(assets: list[dict], model: str) -> dict | None:
    return max((a for a in assets if number(a["name"], model)), key=lambda a: number(a["name"], model), default=None)


def write_list(path: Path, groups, parts: list[dict], keys: list[str], count) -> None:
    with open(path, "wb") as f:
        np.savez(f, groups=groups, parts=json.dumps(parts), keys=np.frombuffer(bytes.fromhex("".join(keys)), "uint8"), count=np.asarray(count, "uint16"))


def read_list(path: Path) -> dict:
    """{"groups", "parts": [{"name", "size", "sha256", "keys", "count"}]}"""
    with np.load(path) as z:
        groups, parts, count = z["groups"], json.loads(str(z["parts"])), z["count"].astype("int64")
        text = z["keys"].tobytes().hex()
    keys = [text[i:i + 20] for i in range(0, len(text), 20)]
    if len(keys) != len(count) or len(keys) != sum(p["passages"] for p in parts):
        raise ValueError(f"{path.name} doesn't fit itself")
    at = 0
    for p in parts:
        p["keys"], p["count"] = keys[at:at + p["passages"]], count[at:at + p["passages"]]
        at += p["passages"]
        if p["size"] != int(p["count"].sum()) * (WIDE + 2):
            raise ValueError(f"{path.name} doesn't fit {p['name']}")
    return {"groups": groups, "parts": parts}


def open_part(path: Path, part: dict):
    """Its vectors and their groups, and where each passage ends."""
    n = int(part["count"].sum())
    if not n:
        return np.zeros((0, WIDE), "int8"), np.zeros(0, "uint16"), np.cumsum(part["count"])
    rows = np.memmap(path, "int8", "r", 0, (n, WIDE))
    return np.asarray(rows), np.asarray(np.memmap(path, "<u2", "r", n * WIDE, (n,))), np.cumsum(part["count"])


def get_part(web, assets: list[dict], part: dict, to: Path) -> None:
    """Load a part, or raise. Tried three times: it may be a gigabyte."""
    a = next((a for a in assets if a["name"] == part["name"]), None)
    if a is None or a["size"] != part["size"]:
        raise ValueError(f"{part['name']} is not in the release as the list says")
    for again in (5, 20, 0):
        try:
            return release.get(web, a, to, part["sha256"])
        except Exception:      # noqa: BLE001
            if not again:
                raise
            time.sleep(again)


def take(model, text_of: dict[str, str], where: Path) -> None:
    """Put the vectors of these passages that the release has into the model's own files. What is not there afterwards is
    embedded. Raises only if release.STRICT: the next try goes on with the part that failed."""
    lacks = {k for k in text_of if k not in model.keys}
    if not lacks:
        return
    tmp = where / f"from-release.{os.getpid()}.tmp"
    try:
        with release.connect() as web:
            assets = release.assets(web)
            if not (a := newest(assets, model.name)):
                return
            where.mkdir(parents=True, exist_ok=True)
            release.get(web, a, tmp)
            has = read_list(tmp)
            of = [(p, [i for i, k in enumerate(p["keys"]) if k in lacks]) for p in has["parts"]]
            of = [(p, mine) for p, mine in of if len(mine) / EMBED > p["size"] / LOAD]
            for n, (p, mine) in enumerate(of, 1):
                progress.say(f"multi-vector: part {n} of {len(of)}, {p['size'] >> 20} MB, {len(mine)} passages")
                get_part(web, assets, p, tmp)
                rows, code, end = open_part(tmp, p)
                cut = [(int(end[i] - p["count"][i]), int(end[i])) for i in mine]
                if why := differs(model, [text_of[p["keys"][i]] for i in mine], [rows[a:b] for a, b in cut]):
                    print(f"multi-vector: {p['name']} refused, {why}. Its passages are embedded here.", flush=True)
                    continue
                for at in range(0, len(mine), AT_ONCE):
                    some = cut[at:at + AT_ONCE]
                    progress.say(f"  part {n} of {len(of)}: putting in passage {at + 1} of {len(mine)}")
                    model.add([p["keys"][i] for i in mine[at:at + AT_ONCE]], [rows[a:b] for a, b in some], [code[a:b] for a, b in some], has["groups"])
    except Exception as e:      # noqa: BLE001
        if release.STRICT:
            raise
        print(f"multi-vector: release not read to its end, the rest is embedded here: {type(e).__name__}: {e}", flush=True)
    finally:
        tmp.unlink(missing_ok=True)


def differs(model, texts: list[str], vectors: list) -> str:
    """Embed a few again. Why these vectors are not this model's, or nothing."""
    some = random.sample(range(len(texts)), min(SAMPLE, len(texts)))
    bad = sum(not alike(a, vectors[i]) for a, i in zip(model._embed([texts[i] for i in some]), some))
    return f"{bad} of {len(some)} passages tried have other vectors with this model" if bad else ""


def alike(a, b) -> bool:
    return len(a) == len(b) and (not len(a) or float(np.mean(np.sum(a.astype("float32") * b.astype("float32"), axis=1))) / 127 ** 2 >= ALIKE)


class Writer:
    """Puts passages into parts, in the folder given."""
    def __init__(self, where: Path, model: str):
        self.where, self.model, self.parts, self.file = where, model, [], None
        where.mkdir(parents=True, exist_ok=True)

    def add(self, key: str, rows, code) -> None:
        if self.file is None:
            self.file, self.keys, self.count, self.codes, self.size = open(self.where / "part.tmp", "wb"), [], [], [], 0
        self.file.write(rows.tobytes())
        self.keys.append(key)
        self.count.append(len(rows))
        self.codes.append(np.array(code, "<u2"))
        self.size += len(rows) * (WIDE + 2)
        if self.size >= PART:
            self.close()

    def close(self) -> None:
        if self.file is None:
            return
        self.file.write(np.concatenate(self.codes).tobytes())
        self.file.close()
        self.file, tmp = None, self.where / "part.tmp"
        with open(tmp, "rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        name = f"{self.model}.{sha[:12]}.part"
        tmp.replace(self.where / name)
        self.parts.append({"name": name, "size": self.size, "sha256": sha, "keys": self.keys, "count": np.array(self.count, "int64")})
