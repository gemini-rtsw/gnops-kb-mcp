"""Put files into the kb-data release. Run by the notes repo's pipeline, one run at a time (its "concurrency" setting).

  GITHUB_TOKEN=... NOTES_REMOTE=https://github.com/<owner>/<notes repo>.git python src/publish.py <file> ...
A file goes up under another name first and takes the old one's place when it is complete. Cut short, the release still
has the old file, or the new one under its other name, which the next run puts right (mend).
"""

import sys
import time
from pathlib import Path

import release

NEW = ".new"


def begin(web) -> dict:
    """The release; made if there is none."""
    r = web.get(f"{release.url()}/tags/{release.TAG}")
    if r.status_code == 404:
        r = web.post(release.url(), json={
            "tag_name": release.TAG, "name": "KB search data", "make_latest": "false",
            "body": "Made by the KB data workflow; the KB server downloads it. Not a version of the notes."})
    r.raise_for_status()
    return r.json()


def delete(web, asset: dict) -> None:
    r = web.delete(asset["url"])
    if r.status_code != 404:
        r.raise_for_status()


def upload(web, to: dict, path: Path, name: str) -> dict:
    """Up to three tries. What an earlier try left under the name goes first: GitHub refuses a second file of a name."""
    for again in (5, 30, 0):
        try:
            for a in release.assets(web, whole=False):
                if a["name"] == name:
                    delete(web, a)
            with open(path, "rb") as f:
                r = web.post(to["upload_url"].partition("{")[0], params={"name": name}, content=f, timeout=600,
                             headers={"Content-Type": "application/octet-stream", "Content-Length": str(path.stat().st_size)})
            r.raise_for_status()
            if r.json()["size"] != path.stat().st_size:
                raise ValueError(f"{name} arrived incomplete")
            print(f"published {name}, {path.stat().st_size >> 20} MB", flush=True)
            return r.json()
        except Exception as e:      # noqa: BLE001
            if not again:
                raise
            print(f"{name}: {type(e).__name__}: {e}. Trying again.", flush=True)
            time.sleep(again)


def swap(web, asset: dict, name: str) -> None:
    for a in release.assets(web, whole=False):
        if a["name"] == name:
            delete(web, a)
    web.patch(asset["url"], json={"name": name}).raise_for_status()


def mend(web) -> None:
    """A run was cut short between taking the old file out and giving the new one its name."""
    have = release.assets(web)
    for a in have:
        if a["name"].endswith(NEW):
            name = a["name"].removesuffix(NEW)
            if any(b["name"] == name for b in have):
                delete(web, a)
            else:
                swap(web, a, name)


def main(files: list[Path]) -> None:
    with release.connect() as web:
        to = begin(web)
        mend(web)
        for f in files:
            swap(web, upload(web, to, f, f.name + NEW), f.name)


if __name__ == "__main__":
    main([Path(f) for f in sys.argv[1:]])
