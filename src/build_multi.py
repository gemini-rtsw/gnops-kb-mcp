"""Bring the multi-vector files of the kb-data release (shelf.py) up to date. Run by the notes repo's pipeline.

  KB_DATA=<dir> COLBERT_DIR=<model> GITHUB_TOKEN=... NOTES_REMOTE=... python src/build_multi.py [--first] [--publish]
The passages come from KB_DATA/texts.json, which build_vectors.py leaves; without it they are cut from the notes and sources
in KB_DATA. Embeds those the release lacks and leaves out those no longer used. Loads only the parts it makes again.
Without --publish the new files are made in KB_DATA/multi-new and stay there.
--first: the release has none yet. Takes the vectors from MULTI_CACHE, a server's own files, and embeds what they lack: hours
for all of them, so this is done once on a workstation. The pipeline without it leaves such a release alone.
"""

import hashlib
import json
import sys
import time

import numpy as np

import multi
import notes
import publish
import release
import shelf

MOST = 40_000                 # passages embedded in one run; the servers and the next runs make the rest
NEW = notes.DATA / "multi-new"


def texts() -> dict[str, str]:
    f = notes.DATA / "texts.json"
    if f.exists():
        got = json.loads(f.read_text())
    else:
        import lookup
        import passages
        got = passages.Passages(lookup.Index().docs).texts()
    return {hashlib.sha256(t.encode()).hexdigest()[:20]: t for t in got}


def build(model, want: dict[str, str], web, assets: list[dict], first: bool = False) -> dict | None:
    """Make the new parts and the list. None if there is nothing to do."""
    NEW.mkdir(parents=True, exist_ok=True)
    for f in NEW.iterdir():
        f.unlink()
    old = shelf.newest(assets, model.name)
    if not old and not first:
        print("no multi-vector files for this model in the release: the first ones are made with --first", flush=True)
        return None
    if old and first:
        raise SystemExit("the release has multi-vector files already: leave out --first")
    has = {"groups": model.middle, "parts": []}
    if old:
        release.get(web, old, NEW / "old.tmp")
        has = shelf.read_list(NEW / "old.tmp")
        (NEW / "old.tmp").unlink()
    if has["groups"] is None:
        raise SystemExit("MULTI_CACHE has no groups: --first needs the files of a server that has all passages")
    known = {k for p in has["parts"] for k in p["keys"]}
    lacks = [k for k in want if k not in known]
    if len(lacks) > MOST and not first:
        print(f"{len(lacks)} new passages: {MOST} now, the rest in the next runs", flush=True)
        lacks = lacks[:MOST]
    unused = {p["name"]: 1 - sum(k in want for k in p["keys"]) / len(p["keys"]) for p in has["parts"]}
    if not lacks and max(unused.values(), default=0) <= shelf.GONE:
        print("multi-vector: nothing to do", flush=True)
        return None
    again = [p for p in has["parts"] if p["size"] < shelf.TAIL or unused[p["name"]] > shelf.GONE]
    out = shelf.Writer(NEW, model.name)
    for p in again:
        shelf.get_part(web, assets, p, NEW / "old.tmp")
        rows, code, end = shelf.open_part(NEW / "old.tmp", p)
        live = [(k, int(e - c), int(e)) for k, e, c in zip(p["keys"], end, p["count"]) if k in want]
        if live and (why := shelf.differs(model, [want[k] for k, _, _ in live], [rows[a:b] for _, a, b in live])):
            raise SystemExit(f"{p['name']}: {why}. Nothing was published.")
        for k, a, b in live:
            out.add(k, rows[a:b], code[a:b])
        (NEW / "old.tmp").unlink()
    if lacks:
        with model._writing():
            model.use(has["groups"])
        if not np.array_equal(model.middle, has["groups"]):
            raise SystemExit("MULTI_CACHE has other groups than the release: name an empty folder")
        model.passages([want[k] for k in lacks], np.zeros(len(lacks), "int8"))
        end = np.cumsum(model.count)
        for k in lacks:
            i = model.keys[k]
            a, b = int(end[i] - model.count[i]), int(end[i])
            out.add(k, model.rows[a:b], model.code[a:b])
    out.close()
    parts = [p for p in has["parts"] if p not in again] + out.parts
    n = shelf.number(old["name"], model.name) + 1 if old else 1
    name = f"{model.name}.{n:06d}.list"
    shelf.write_list(NEW / name, has["groups"], [{"name": p["name"], "size": p["size"], "sha256": p["sha256"], "passages": len(p["keys"])} for p in parts],
                     [k for p in parts for k in p["keys"]], np.concatenate([p["count"] for p in parts]))
    print(f"{name}: {sum(len(p['keys']) for p in parts)} passages in {len(parts)} parts, {len(lacks)} new; "
          f"to send: {sum(f.stat().st_size for f in NEW.iterdir()) >> 20} MB", flush=True)
    return {"list": name, "before": old, "keep": {p["name"] for p in [*parts, *has["parts"]]}}


def send(made: dict, model: str, web) -> None:
    """The parts, then the list, then out with what neither this list nor the one before needs."""
    to = publish.begin(web)

    def check() -> list[dict]:
        now = release.assets(web)
        if (shelf.newest(now, model) or {}).get("id") != (made["before"] or {}).get("id"):
            raise SystemExit("someone else published multi-vector files meanwhile: this run's are not used. The next run starts from theirs.")
        return now
    have = {a["name"] for a in check()}
    for f in sorted(NEW.glob("*.part")):
        if f.name not in have:
            publish.upload(web, to, f, f.name)
    check()
    publish.upload(web, to, NEW / made["list"], made["list"])
    stay = made["keep"] | {made["list"], (made["before"] or {}).get("name")}
    for a in release.assets(web, whole=False):
        if a["name"].startswith(model + ".") and a["name"] not in stay:
            publish.delete(web, a)


def main() -> None:
    start = time.time()
    model = multi.load()
    if model is None:
        raise SystemExit("no multi-vector model: set COLBERT_DIR")
    model.release = False                                # here the release is read part by part, not for a search
    with release.connect() as web:
        made = build(model, texts(), web, release.assets(web), "--first" in sys.argv)
        if made and "--publish" in sys.argv:
            send(made, model.name, web)
    print(f"multi-vector: {time.time() - start:.0f} s", flush=True)


if __name__ == "__main__":
    main()
