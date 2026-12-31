"""The search data other people should not have to build: a release of the private notes repo, tag kb-data.

Its files: <model>.npz, the vectors, made by the notes repo's pipeline on each merge; and <source>.jsonl.gz, one per
other source (records.py). The multi-vector files are read by shelf.py, and only by a server that uses them. All are
release files, not part of the repo, so replacing one leaves nothing in the git history. Read with the token that clones
the notes (Contents: read). Without a release, a token or a connection the server goes on with what it has and embeds
what is missing itself.
"""

import hashlib
import json
import os
import re
from pathlib import Path

import httpx

import notes
import progress

TAG = os.environ.get("KB_RELEASE", "kb-data")          # empty: don't look for one
API = os.environ.get("GITHUB_API", "https://api.github.com")
DIR = notes.DATA / "release"
STRICT = False                          # the installer (server.py --index): stop when something can't be loaded, instead of going on without it
# What fetch() takes; the multi-vector files are shelf.py's
OURS = re.compile(r"[\w-]+\.(npz|jsonl\.gz)|(about|types)\.json|categories-[\w-]+\.toml|tags-[\w-]+\.tsv\.gz")


def url() -> str:
    """The repo's releases, or empty if there is no repo or token to ask with."""
    repo = re.search(r"github\.com[:/]([^/]+/[^/]+?)(\.git)?$", notes.REMOTE)
    return f"{API}/repos/{repo[1]}/releases" if TAG and notes.TOKEN and repo else ""


def connect() -> httpx.Client:
    return httpx.Client(timeout=60, follow_redirects=True, headers={"Authorization": f"Bearer {notes.TOKEN}"})


def assets(web: httpx.Client, whole: bool = True) -> list[dict]:
    """The release's files; none without a release. whole: leave out those whose upload was cut short."""
    if not url():
        return []
    r = web.get(f"{url()}/tags/{TAG}")
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return [a for a in r.json()["assets"] if not whole or a.get("state", "uploaded") == "uploaded"]


def get(web: httpx.Client, a: dict, to: Path, sha256: str = "") -> None:
    """Load one file, or raise. `to` appears only when all of it came."""
    tmp, sha, more = to.with_name(to.name + ".tmp"), hashlib.sha256(), progress.meter(a["name"], a["size"])
    try:
        with web.stream("GET", a["url"], headers={"Accept": "application/octet-stream"}) as s, open(tmp, "wb") as f:
            s.raise_for_status()
            for part in s.iter_bytes(1 << 20):
                f.write(part)
                sha.update(part)
                more(len(part))
        if tmp.stat().st_size != a["size"] or a.get("digest") not in (None, f"sha256:{sha.hexdigest()}") or sha256 not in ("", sha.hexdigest()):
            raise ValueError(f"{a['name']} came incomplete")
        tmp.replace(to)
    finally:
        tmp.unlink(missing_ok=True)


def fetch() -> bool:
    """Get the files that changed since the last time. True if there were any. Raises only if STRICT."""
    if not url():
        return False
    try:
        with connect() as web:
            r = web.get(f"{url()}/tags/{TAG}")
            if r.status_code == 404:
                return False
            r.raise_for_status()
            files = [a for a in r.json()["assets"] if OURS.fullmatch(a["name"])]
            DIR.mkdir(parents=True, exist_ok=True)
            state = DIR / "state.json"
            have = json.loads(state.read_text()) if state.exists() else {}
            new = [a for a in files if have.get(a["name"]) != a["id"] or not (DIR / a["name"]).exists()]
            for n, a in enumerate(new, 1):
                progress.say(f"release: file {n} of {len(new)}, {a['name']}, {max(1, a['size'] >> 20)} MB")
                get(web, a, DIR / a["name"])
                have[a["name"]] = a["id"]
                state.write_text(json.dumps(have))
            gone = {p.name for p in DIR.glob("*") if OURS.fullmatch(p.name)} - {a["name"] for a in files}
            for name in gone:                            # taken out of the release: taken out here
                (DIR / name).unlink()
            return bool(new or gone)
    except Exception as e:      # noqa: BLE001
        if STRICT:
            raise
        print(f"release not read, going on without it: {type(e).__name__}: {e}", flush=True)
        return False
