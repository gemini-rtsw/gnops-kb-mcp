"""The notes repository: a git checkout the server reads, and proposals it writes.

Layout of the notes repo (see seed/ for a starting copy):
  TEAM.md                 team rules: the working agreement every session must follow
  core/*.md               general knowledge that applies across systems (patterns,
                          procedures, how the team works); part of the core
  DISTILL.md              instructions for the distill prompt
  DISTILL_ALL.md          instructions for the distill_all prompt
  briefings/<system>.md   one briefing per system, with a small header:
                            ---
                            title: TED
                            description: telemetry and logs (Grafana, archiver, ted-api)
                            folders: TED, ted-api
                            ---
  notes/<system>/*.md     everything that does not fit in a briefing

The core is what every session reads before it starts: TEAM.md, core/*.md,
every briefing in full, and an index of every note. core_parts() splits it
into parts small enough for one tool result each.

Reads come from the checkout of NOTES_BRANCH, which refresh() keeps in step
with the remote. Proposals never touch that checkout: submit() builds a commit
with git plumbing on a new proposal/... branch, pushes it and opens a pull
request. Nothing reaches the served notes until a person merges it.
"""

import base64
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import httpx

DATA = Path(os.environ.get("KB_DATA", "/data"))
REPO = DATA / "notes"
REMOTE = os.environ.get("NOTES_REMOTE", "")          # empty: local-only repo
BRANCH = os.environ.get("NOTES_BRANCH", "main")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
SEED = Path(__file__).parent / "seed"

MAX_FILES = 20
MAX_BYTES = 64 * 1024
# Claude Code saves a large MCP tool result to a file instead of showing it (a 58k-character
# part was saved, a 12k one was shown, 2026-11-04), and the model may never read the file.
PART_CHARS = int(os.environ.get("CORE_PART_CHARS", "25000"))
# Above this the core carries briefing summaries instead of full briefings (~50k tokens).
MAX_CORE = int(os.environ.get("CORE_MAX_CHARS", "200000"))
# full (default): the core as it always was. small: the core is the notes repo's CORE.md plus one
# line per system, and start_task and find bring the rest. Needs a restart; without a CORE.md the
# server stays on full. Going back is this one setting.
CORE_MODE = os.environ.get("CORE_MODE", "full").strip().lower()


def number(name: str, default: float) -> float:
    """A setting that is a number and a switch in one: off is 0, on or not set is the default, else the number given."""
    text = os.environ.get(name, "").strip().lower()
    return 0 if text == "off" else default if text in ("", "on") else float(text)


PATH_OK = re.compile(r"^(core/[a-z0-9][a-z0-9_-]*\.md|briefings/[a-z0-9][a-z0-9_-]*\.md|notes/[a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_.-]*\.md)$")

# Rejected outright in proposals; the review is the second check.
SECRETS = [
    (re.compile(r"(?i)\b(pass(word|wd)?|pwd|secret)\b\s*[:=]\s*\S{4,}"), "password assignment"),
    (re.compile(r"(?i)\b(token|api[_-]?key)\b\s*[:=]\s*[A-Za-z0-9_\-.]{16,}"), "token assignment"),
    (re.compile(r"\b(ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"), "GitHub token"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), "GitLab token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS key"),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."), "JWT"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
]

# Personal data, rejected the same way. Not an address: git@host (an SSH remote), and
# user@host after ssh, scp, rsync, sftp or kinit, or in a URL. Phone numbers need - . or
# (area code) separators, so space-separated data columns don't match.
PERSONAL = [
    (re.compile(r"(?<![\w.+-])(?!git@)[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"),
     "an email address", "name the person and their role instead"),
    (re.compile(r"(?<![\w.:/-])(\+\d{1,3}[ .-]?)?(\(\d{3}\) ?|\d{3}[.-])\d{3}[.-]\d{4}(?![\w.:/-])"),
     "a phone number", "leave contact details out"),
]
NOT_ADDRESS = re.compile(r"\b(ssh|scp|rsync|sftp|kinit)\b|://")

_lock = threading.Lock()   # one git operation at a time


def _git(*args: str, env: dict | None = None, input: str | None = None) -> str:
    cmd = ["git", "-C", str(REPO), "-c", "user.name=gnops-kb-mcp", "-c", "user.email=gnops-kb-mcp@localhost"]
    if TOKEN and REMOTE.startswith("https://"):
        basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
        cmd += ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
    r = subprocess.run(cmd + list(args), capture_output=True, text=True, input=input,
                       env={**os.environ, "HOME": "/tmp", **(env or {})}, timeout=120)
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[:500]}")
    return r.stdout.strip()


def init() -> None:
    """Clone NOTES_REMOTE, or create a local repo from seed/ when there is none."""
    with _lock:
        if (REPO / ".git").exists():
            return
        REPO.mkdir(parents=True, exist_ok=True)
        if REMOTE:
            tmp = REPO.with_name(REPO.name + ".tmp")          # moved into place when whole: a clone cut short is made again
            shutil.rmtree(tmp, ignore_errors=True)
            _git("clone", "--branch", BRANCH, REMOTE, str(tmp))
            tmp.replace(REPO)
        else:
            _git("init", "-q", "-b", BRANCH)
            shutil.copytree(SEED, REPO, dirs_exist_ok=True)
            _git("add", "-A")
            _git("commit", "-q", "-m", "Seed notes")


def refresh() -> None:
    """Make the checkout match the remote branch (no-op for a local repo)."""
    if not REMOTE:
        return
    with _lock:
        _git("fetch", "-q", "origin", BRANCH)
        _git("reset", "-q", "--hard", f"origin/{BRANCH}")


def head() -> str:
    """The commit being served."""
    return _git("rev-parse", "HEAD").strip()


def read(path: str) -> str | None:
    p = (REPO / path).resolve()
    if REPO.resolve() not in p.parents or not p.is_file():
        return None
    return p.read_text(errors="replace")


VERSION_LEN = 12
STAMP = "[gnops-kb: version "


def version(path: str) -> str:
    """Short git blob id of a file as the server serves it (the checkout = BRANCH after refresh)."""
    return _git("hash-object", str(REPO / path))[:VERSION_LEN]


def stamp(path: str) -> str:
    """The line get_note/get_briefing add after a file, telling the session which version it read."""
    return (f"\n\n{STAMP}{version(path)} of {path}. To change this file, pass this version as "
            f"base in submit_notes. Never copy this line into the file.]")


def _current(ref: str, path: str) -> str | None:
    """Short blob id of path at ref, or None if the file does not exist there."""
    try:
        return _git("rev-parse", "--verify", "-q", f"{ref}:{path}")[:VERSION_LEN]
    except RuntimeError:
        return None


def stale(changes: list[dict]) -> list[str]:
    """Files that changed on BRANCH since the session read them (or that it never read).

    submit_notes replaces whole files, so a draft made from an older copy would silently
    drop everything merged since. Refuse it and make the session re-read and merge.
    """
    with _lock:
        if REMOTE:  # check against the true latest, and let a re-read see it right away
            _git("fetch", "-q", "origin", BRANCH)
            _git("reset", "-q", "--hard", f"origin/{BRANCH}")
        ref = f"origin/{BRANCH}" if REMOTE else BRANCH
        errs = []
        for c in changes:
            path, base = c.get("path", ""), (c.get("base") or "").strip()
            cur = _current(ref, path)
            if cur is None:
                continue  # a new file: nothing to overwrite
            if not base:
                errs.append(f"{path}: already exists; read it first (get_note / get_briefing), merge your "
                            f"changes into it and pass the version it shows as base")
            elif len(base) < 7 or not cur.startswith(base[:VERSION_LEN]):
                errs.append(f"{path}: changed since you read it (you read {base[:VERSION_LEN]}, latest is "
                            f"{cur}); read it again, merge your changes into the latest text and resubmit "
                            f"with the new base")
        return errs


_dates: dict[str, tuple[str, dict[str, str]]] = {}      # blob -> (newest day, {line: day it was written})


def line_dates(path: str) -> tuple[str, dict[str, str]] | None:
    """When each line of a note was last written, from git. None without history (a fresh or shallow copy)."""
    try:
        blob = version(path)
        if blob not in _dates:
            days, day = {}, ""
            if _git("rev-list", "--count", "HEAD").strip() == "1":
                return None                # a copy without history: its one commit says nothing about age
            for ln in _git("blame", "--line-porcelain", "--", path).splitlines():
                if ln.startswith("committer-time "):
                    day = time.strftime("%Y-%m-%d", time.gmtime(int(ln[15:])))
                elif ln.startswith("\t"):
                    days[ln[1:].strip()] = max(day, days.get(ln[1:].strip(), ""))
            _dates[blob] = (max(days.values(), default=""), days)
        return _dates[blob]
    except (RuntimeError, OSError, ValueError):
        return None


def _header(text: str) -> tuple[dict, str]:
    """Split a '---' header of 'key: value' lines from the body."""
    if not text.startswith("---\n"):
        return {}, text
    head, _, body = text[4:].partition("\n---\n")
    meta = {}
    for line in head.splitlines():
        k, _, v = line.partition(":")
        if v:
            meta[k.strip()] = v.strip()
    return meta, body


# The design rule every session sees at connect, before the core is read. Its text
# lives in the notes (the `reminder:` header line of this file), not in this code,
# so the notes stay the one copy and a reviewed edit there reaches every session.
DESIGN_NOTE = "core/design-principles.md"


def design_reminder() -> str:
    """The one-line design reminder from DESIGN_NOTE's header; empty if the note has none."""
    meta, _ = _header(read(DESIGN_NOTE) or "")
    return meta.get("reminder", "")


def briefings() -> list[dict]:
    out = []
    for p in sorted((REPO / "briefings").glob("*.md")):
        meta, _ = _header(p.read_text(errors="replace"))
        out.append({
            "system": p.stem,
            "title": meta.get("title", p.stem),
            "description": meta.get("description", ""),
            "folders": [f.strip() for f in meta.get("folders", "").split(",") if f.strip()],
        })
    return out


def match_folder(cwd: str) -> str | None:
    """The briefing whose folder names appear in cwd, deepest match first."""
    parts = [c.lower() for c in Path(cwd).parts]
    best, depth = None, -1
    for b in briefings():
        for f in b["folders"] + [b["system"]]:
            if f.lower() in parts:
                d = len(parts) - 1 - parts[::-1].index(f.lower())
                if d > depth:
                    best, depth = b["system"], d
    return best


LOOKUP = """\
# How to find things (read this first)

This core is a map, not everything the team knows. Look things up; never guess.

1. Start from this core: the working agreement, general knowledge (core/),
   the system briefings and the index of detailed notes at the end.
2. Not answered here? search_notes with several terms (names, PVs, hosts,
   GNFR/REL keys, error text), then get_note(path) on the hits. Notes for one
   system: list_notes(system). A briefing shown here as a summary:
   get_briefing(system) for the full text.
3. Notes are leads. Before the user acts on a fact (fault status, config,
   versions, live values), check it at the source the note names: Jira, TED
   telemetry and logs, PVs, the repo, the CI build, rpm-repo.
4. Production: you have no access. Ask the user for the exact command and
   host; they run it and paste the output.
5. Not in the KB and not checkable? Say so plainly: "not in the KB". Do not
   fill the gap from general knowledge or a plausible guess, and do not
   present a guess as a finding. When you then find it, offer to distill it.
"""


def _describe(meta: dict, body: str) -> tuple[str, str]:
    """A note's title and one-line description: from its header, else its first heading and paragraph."""
    lines = [ln.strip() for ln in body.splitlines()]
    heading = next((ln.lstrip("# ").strip() for ln in lines if ln.startswith("#")), "")
    paras = [p.split("\n") for p in re.split(r"\n\s*\n", "\n".join(lines))]
    para = next((" ".join(p) for p in paras
                 if p[0] and not p[0].startswith(("#", "|", "```", "-", "*", ">", "<", "["))), "")
    desc = meta.get("description") or (para[:157] + "..." if len(para) > 160 else para)
    return meta.get("title") or heading, desc


def note_index(system: str | None = None) -> list[dict]:
    """Files under notes/ (or notes/<system>/), with title and one-line description."""
    root = REPO / "notes" / system if system else REPO / "notes"
    out = []
    for p in sorted(root.glob("**/*.md")):
        text = p.read_text(errors="replace")
        meta, body = _header(text)
        title, desc = _describe(meta, body)
        rel = p.relative_to(REPO)
        out.append({"path": str(rel), "system": rel.parts[1], "title": title or p.stem,
                    "description": desc, "chars": len(text)})
    return out


def _summary(body: str) -> str:
    """A briefing's text up to the end of its first ## section, plus the headings of the rest."""
    secs = re.split(r"(?m)^(?=## )", body.strip())
    n = 2 if not secs[0].startswith("## ") else 1   # any preamble, then the first section
    heads = [r.splitlines()[0].lstrip("# ") for r in secs[n:]]
    return "".join(secs[:n]).strip() + (f"\n\nMore sections (get_briefing): {', '.join(heads)}" if heads else "")


def small_core() -> list[str]:
    """CORE.md, without its header, and a one-line map of the systems."""
    _, core = _header(read("CORE.md") or "")
    rows = []
    for b in briefings():
        about = b["description"]
        if len(about) > 110:
            about = about[:110].rsplit(" ", 1)[0].rstrip(" ,;-(") + " ..."
        rows.append(f"- {b['system']}: {about}")
    return [core.strip(), "# Systems with a briefing (start_task or get_briefing)\n\n" + "\n".join(rows)]


def small() -> bool:
    """Whether to serve the small core: asked for, and the notes have one."""
    return CORE_MODE == "small" and bool(read("CORE.md"))


def core_sections() -> list[str]:
    """The core, in reading order: lookup rules, working agreement, general knowledge, briefings, index.

    Briefings go in full while the whole core fits CORE_MAX_CHARS, else as summaries.
    """
    if small():
        return small_core()
    secs = [LOOKUP.strip()]
    team = read("TEAM.md")
    if team:
        secs.append(f"# Working agreement (TEAM.md)\n\n{team.strip()}")
    for p in sorted((REPO / "core").glob("*.md")):
        meta, body = _header(p.read_text(errors="replace"))
        about = f"{meta['description']}\n\n" if meta.get("description") else ""
        secs.append(f"# General knowledge: {p.relative_to(REPO)}\n{about}\n{body.strip()}")
    index = note_index()
    groups: dict[str, list[str]] = {}
    for n in index:
        groups.setdefault(n["system"], []).append(
            f"- {n['path']} ({n['chars'] // 1000 + 1}k): {n['title']}" + (f" - {n['description']}" if n["description"] else ""))
    idx = "# Index of detailed notes (get_note(path); list_notes(system))\n" + "".join(
        f"\n## {g} ({len(rows)})\n" + "\n".join(rows) + "\n" for g, rows in sorted(groups.items()))
    full, short = [], []
    for b in briefings():
        _, body = _header(read(f"briefings/{b['system']}.md") or "")
        head = (f"# Briefing: {b['system']} - {b['title']}\n"
                f"{b['description']} (folders: {', '.join(b['folders']) or b['system']})\n\n")
        full.append(head + body.strip())
        short.append(head + "[summary; full text: get_briefing]\n" + _summary(body))
    fixed = sum(len(x) for x in secs) + len(idx)
    secs += full if fixed + sum(len(x) for x in full) <= MAX_CORE else short
    if index:
        secs.append(idx.strip())
    return secs


def core_parts(limit: int = PART_CHARS) -> list[str]:
    """The core packed into parts of at most limit characters, split between sections where possible."""
    chunks = []
    for sec in core_sections():
        while len(sec) > limit:   # an oversize section is split on a line break
            cut = sec.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            chunks.append(sec[:cut])
            sec = sec[cut:].lstrip("\n")
        chunks.append(sec)
    parts, cur = [], ""
    for c in chunks:
        if cur and len(cur) + len(c) + 2 > limit:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n\n{c}" if cur else c
    if cur:
        parts.append(cur)
    return parts or ["(the notes repo is empty)"]


def search(query: str, limit: int) -> list[dict]:
    """Rank files by how many query words they contain, with title and description hits counting most."""
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"[\w.:-]+", query) if len(w) > 1))
    if not words:
        return []
    hits = []
    for p in REPO.glob("**/*.md"):
        if ".git" in p.parts:
            continue
        text = p.read_text(errors="replace")
        meta, body = _header(text)
        title, desc = _describe(meta, body)
        rel = str(p.relative_to(REPO))
        low, head = text.lower(), f"{rel} {title} {desc}".lower()
        found = [w for w in words if w in low]
        if not found:
            continue
        score = (100 * len(found) + 20 * sum(w in head for w in words)
                 + sum(min(low.count(w), 10) for w in found))
        lines = [ln.strip() for ln in body.splitlines() if any(w in ln.lower() for w in words)]
        hits.append({"path": rel, "title": title, "description": desc, "score": score,
                     "matched": f"{len(found)}/{len(words)} words", "lines": lines[:6]})
    hits.sort(key=lambda h: -h["score"])
    return hits[:limit]


def private(text: str) -> list[tuple[int, str]]:
    """What must never be stored: (line, what it looks like and what to do) for secrets and personal data."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        out += [(n, f"a {what}; say where it is stored instead") for rx, what in SECRETS if rx.search(line)]
        for rx, what, fix in PERSONAL:
            m = rx.search(line)
            if m and not (what == "an email address" and NOT_ADDRESS.search(line[:m.start()])):
                out.append((n, f"{what}; {fix} (DISTILL.md, \"What never goes in\")"))
    return out


def check(changes: list[dict]) -> list[str]:
    """Problems that block a proposal: bad paths, oversize files, secrets, personal data."""
    errs = []
    if not 1 <= len(changes) <= MAX_FILES:
        errs.append(f"pass 1-{MAX_FILES} files")
    for c in changes:
        path, content = c.get("path", ""), c.get("content", "")
        if not PATH_OK.match(path):
            errs.append(f"{path}: must be core/<name>.md, briefings/<system>.md or notes/<system>/<name>.md (lowercase)")
        if STAMP in content:
            errs.append(f"{path}: remove the \"{STAMP}...\" line; pass the version as base instead")
        if re.search(r"(?m)^\[scratch pad\] ", content):
            errs.append(f"{path}: remove the \"[scratch pad]\" line; it is a notice for you, not part of the note")
        meta, _ = _header(content)
        if PATH_OK.match(path) and not (meta.get("title") and meta.get("description")):
            errs.append(f"{path}: start with a header block: ---, title: <name>, description: <one line "
                        "saying what this file answers, so a session can find it from the index>, ---")
        if len(content.encode()) > MAX_BYTES:
            errs.append(f"{path}: over {MAX_BYTES // 1024} KB")
        errs += [f"{path}:{n}: looks like {what}" for n, what in private(content)]
    return errs


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "notes"


PROPOSAL_OK = re.compile(r"^proposal/[0-9]{8}-[0-9]{6}-[a-z0-9-]+$")


def submit(title: str, summary: str, author: str, changes: list[dict], proposal: str = "") -> dict:
    """Commit changes on a new proposal branch off BRANCH; push and open a PR if there is a remote.

    With proposal (a branch name an earlier call returned), add the commit on top of that
    branch instead, so one pull request can grow over several calls.
    """
    msg = f"{title}\n\n{summary}\n\nProposed-by: {author}\n"
    with _lock:
        if proposal:
            if not PROPOSAL_OK.match(proposal):
                raise ValueError(f"proposal must be a branch name an earlier submit_notes returned "
                                 f"(proposal/<date>-<time>-<slug>), not {proposal!r}")
            branch = proposal
            if REMOTE:
                try:
                    _git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
                except RuntimeError:
                    raise ValueError(f"no proposal branch {branch} on the notes remote "
                                     "(merged and deleted, or mistyped); start a new proposal")
            try:
                base = _git("rev-parse", "--verify", f"origin/{branch}" if REMOTE else branch)
            except RuntimeError:
                raise ValueError(f"no proposal branch {branch}; start a new proposal")
            pr = _find_pr(branch)
            if TOKEN and REMOTE and not pr:
                raise ValueError(f"{branch} has no open pull request (merged or closed); "
                                 "start a new proposal")
        else:
            branch = f"proposal/{time.strftime('%Y%m%d-%H%M%S')}-{_slug(title)}"
            base = _git("rev-parse", f"origin/{BRANCH}" if REMOTE else BRANCH)
        with tempfile.NamedTemporaryFile(dir="/tmp") as idx:
            env = {"GIT_INDEX_FILE": idx.name}
            _git("read-tree", base, env=env)
            for c in changes:
                blob = _git("hash-object", "-w", "--stdin", input=c["content"])
                _git("update-index", "--add", "--cacheinfo", f"100644,{blob},{c['path']}", env=env)
            tree = _git("write-tree", env=env)
        if tree == _git("rev-parse", f"{base}^{{tree}}"):
            return {"status": "unchanged", "detail": "the notes already contain exactly this"}
        commit = _git("commit-tree", tree, "-p", base, "-m", msg)
        _git("update-ref", f"refs/heads/{branch}", commit)
        if not REMOTE:
            git = "docker exec -e HOME=/tmp gnops-kb-mcp git -C /data/notes"
            return {"status": "proposed", "branch": branch,
                    "review": f"on the server: {git} diff {BRANCH}...{branch}",
                    "merge": f"{git} -c user.name=review -c user.email=review@localhost merge {branch}"}
        _git("push", "-q", "origin", f"{branch}:{branch}")
        if proposal:
            _git("update-ref", f"refs/remotes/origin/{branch}", commit)
            return {"status": "added", "branch": branch, "files": len(changes),
                    "pull_request": pr or f"open one for branch {branch}"}
    return {"status": "proposed", "branch": branch, "pull_request": _open_pr(branch, title, msg)}


def proposal_state(branch: str) -> str:
    """open, merged or closed (without a merge)."""
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(\.git)?$", REMOTE)
    if TOKEN and m:                       # ask GitHub: a squashed merge leaves no trace of the branch in git
        r = httpx.get(f"https://api.github.com/repos/{m[1]}/{m[2]}/pulls", timeout=30, params={"head": f"{m[1]}:{branch}", "state": "all"},
                      headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})
        r.raise_for_status()
        prs = r.json()
        return ("merged" if any(p["merged_at"] for p in prs) else "open" if not prs or any(p["state"] == "open" for p in prs) else "closed")
    with _lock:
        try:
            _git("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        except RuntimeError:
            return "closed"
        try:
            _git("merge-base", "--is-ancestor", f"refs/heads/{branch}", f"origin/{BRANCH}" if REMOTE else BRANCH)
            return "merged"
        except RuntimeError:
            return "open"


def _find_pr(branch: str) -> str:
    """URL of the open pull request for a proposal branch, or "" if there is none or no token."""
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(\.git)?$", REMOTE)
    if not (TOKEN and m):
        return ""
    r = httpx.get(f"https://api.github.com/repos/{m[1]}/{m[2]}/pulls", timeout=30,
                  params={"head": f"{m[1]}:{branch}", "state": "open"},
                  headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r.json()[0]["html_url"] if r.json() else ""


def _open_pr(branch: str, title: str, body: str) -> str:
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(\.git)?$", REMOTE)
    if not (TOKEN and m):
        return f"open one for branch {branch} (no GITHUB_TOKEN set)"
    r = httpx.post(f"https://api.github.com/repos/{m[1]}/{m[2]}/pulls", timeout=30,
                   headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"},
                   json={"title": title, "head": branch, "base": BRANCH, "body": body})
    r.raise_for_status()
    return r.json()["html_url"]
