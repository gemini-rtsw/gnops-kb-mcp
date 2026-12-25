"""Checks that hold for any notes repo: KB_DATA=<dir with notes/> python check_start_task.py

For every system and kind of job: start_task shows every warning line of the briefing, names every
note of the system, and fits in one tool result. Exits 1 if any fails.
"""
import re
import sys

sys.path.insert(0, "src")
import lookup  # noqa: E402
import notes  # noqa: E402
import passages  # noqa: E402
import start_task as st  # noqa: E402

ix = lookup.Index()
ps = passages.Passages(ix.docs)
bad, sizes = [], []
for b in notes.briefings():
    s = b["system"]
    for kind in ("tr", "recovery", "fault", "code"):
        text, rec = st.start_task(ix, ps, f"{s} work", kind, s)
        sizes.append((len(text), s, kind))
        if rec["system"] != s:
            bad.append(f"{s}/{kind}: matched {rec['system']}")
        for h, t in st.sections(f"briefings/{s}.md"):
            if re.match("gotchas|do not touch", h, re.I):
                bad += [f"{s}/{kind}: warning line missing: {ln[:80]}" for ln in t.splitlines()[1:]
                        if ln.strip() and ln.strip() not in text]
        bad += [f"{s}/{kind}: note not named: {d['path']}" for d in ix.docs
                if d["path"].startswith(f"notes/{s}/") and d["path"] not in text]
        if len(text) > 25000:
            bad.append(f"{s}/{kind}: {len(text)} characters, over one tool result")
print(f"{len(sizes)} calls; largest {sorted(sizes)[-3:]}; average {sum(x[0] for x in sizes) // len(sizes)}")
print("\n".join(bad[:40]) or "all checks pass")
sys.exit(bool(bad))
