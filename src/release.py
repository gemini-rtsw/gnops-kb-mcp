"""The search data other people should not have to build: a release of the private notes repo, tag kb-data.

Its files: <model>.npz, the vectors, made by the notes repo's pipeline on each merge; and <source>.jsonl.gz, one per
other source (records.py). They are release files, not part of the repo, so replacing one leaves nothing in the git
history. Read with the token that clones the notes (Contents: read). Without a release, a token or a connection the
server goes on with what it has and embeds what is missing itself.
"""

import hashlib
import json
import os
import re
from pathlib import Path

import httpx

import notes

TAG = os.environ.get("KB_RELEASE", "kb-data")          # empty: don't look for one
API = os.environ.get("GITHUB_API", "https://api.github.com")
DIR = notes.DATA / "release"


def fetch() -> bool:
    """Get the files that changed since the last time. True if there were any. Never raises."""
    repo = re.search(r"github\.com[:/]([^/]+/[^/]+?)(\.git)?$", notes.REMOTE)
    if not (TAG and notes.TOKEN and repo):
        return False
    try:
        with httpx.Client(timeout=60, follow_redirects=True, headers={"Authorization": f"Bearer {notes.TOKEN}"}) as web:
            r = web.get(f"{API}/repos/{repo[1]}/releases/tags/{TAG}")
            if r.status_code == 404:
                return False
            r.raise_for_status()
            assets = [a for a in r.json()["assets"] if re.fullmatch(r"[\w-]+\.(npz|jsonl\.gz)|(about|types)\.json", a["name"])]
            DIR.mkdir(parents=True, exist_ok=True)
            state = DIR / "state.json"
            have = json.loads(state.read_text()) if state.exists() else {}
            new = [a for a in assets if have.get(a["name"]) != a["id"] or not (DIR / a["name"]).exists()]
            for a in new:
                tmp, sha = DIR / (a["name"] + ".tmp"), hashlib.sha256()
                with web.stream("GET", a["url"], headers={"Accept": "application/octet-stream"}) as s, open(tmp, "wb") as f:
                    s.raise_for_status()
                    for part in s.iter_bytes(1 << 20):
                        f.write(part)
                        sha.update(part)
                if tmp.stat().st_size != a["size"] or a.get("digest") not in (None, f"sha256:{sha.hexdigest()}"):
                    raise ValueError(f"{a['name']} came incomplete")
                tmp.replace(DIR / a["name"])
                have[a["name"]] = a["id"]
                state.write_text(json.dumps(have))
                print(f"release: got {a['name']}, {a['size'] >> 20} MB", flush=True)
            gone = {p.name for p in DIR.glob("*") if p.name.endswith((".npz", ".jsonl.gz")) or p.name in ("about.json", "types.json")} - {a["name"] for a in assets}
            for name in gone:                            # taken out of the release: taken out here
                (DIR / name).unlink()
            return bool(new or gone)
    except Exception as e:      # noqa: BLE001
        print(f"release not read, going on without it: {type(e).__name__}: {e}", flush=True)
        return False
