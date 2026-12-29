"""The scratch pad: its caps hold, nothing gets lost, answers of the KB stay the same, no login gets in. No network, no model."""
import asyncio
import multiprocessing as mp
import os
import random
import re
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

DATA = os.environ.get("PAD_TEST_DATA") or tempfile.mkdtemp()
os.environ.update(KB_DATA=DATA, NOTES_REMOTE="", KB_SOURCES="/none", EMBED_DIR="/none", CORE_MODE="small", KB_FOLLOW="off", KB_PAD="on", PAD_TEST_DATA=DATA, KB_RELEASE="")
sys.path.insert(0, str(Path(__file__).parent / "src"))
import notes  # noqa: E402
import pad  # noqa: E402


def refused(f, *a, **k):
    try:
        f(*a, **k)
    except pad.Refused as e:
        return str(e)
    raise SystemExit(f"let through: {a} {k}")


def writer(n):
    for i in range(20):
        pad.write(f"tag{n:03}", f"Writer {n} says thing {i}", f"session {n}")


def racer(q):
    try:
        q.put(pad.write("racer1", f"changed by {os.getpid()}", "racer", replaces="p1@1")["entry"])
    except pad.Refused:
        q.put("refused")


def endless():
    while True:
        pad.write("killed", "x" * 1400, "killed")


def entries():
    with pad._db() as con:
        return pad._all(con)


def fresh():
    pad.FILE.unlink(missing_ok=True)


def main():
    # many writers at once: nothing lost, no id twice
    fresh()
    ps = [mp.Process(target=writer, args=(n,)) for n in range(8)]
    [p.start() for p in ps], [p.join() for p in ps]
    got = entries()
    assert len(got) == len({e["id"] for e in got}) == len({e["seq"] for e in got}) == 160
    assert pad.FILE.stat().st_mode & 0o777 == 0o600, "private to its owner"
    # one entry changed by many at once: one wins, the others are told
    q = mp.Queue()
    ps = [mp.Process(target=racer, args=(q,)) for _ in range(8)]
    [p.start() for p in ps], [p.join() for p in ps]
    assert sorted(q.get(timeout=5) for _ in ps) == ["p1@2"] + ["refused"] * 7
    # killed while writing: whole entries only, and it goes on
    for _ in range(5):
        p = mp.Process(target=endless)
        p.start()
        time.sleep(random.uniform(0.05, 0.3))
        os.kill(p.pid, signal.SIGKILL)
        p.join()
    assert all(len(e["text"]) == 1400 for e in entries() if e["who"] == "killed")
    pad.write("after1", "still works", "after")

    # caps, with 200 entries of all lengths and 100 calls while others write
    fresh()
    rnd = random.Random(1)
    words = "pump valve relay crate boot search index vector server note ticket branch merge cable lamp".split()
    for i in range(200):
        pad.write("other1", f"Fact {i} about the {rnd.choice(words)}\n" + " ".join(rnd.choices(words, k=rnd.randint(1, 200)))[:1300], "another session")
    tag = pad.new_tag()
    first = pad.with_core(tag)
    assert len(first) <= pad.WHOLE and "more not shown" in first and "pad_distill" in first
    total, last = len(first), 0
    for i in range(100):
        pad.write("other1", f"News {i}: the {rnd.choice(words)} moved " + "far " * 60, "another session")
        n = pad.notice(tag, "the pump does not start")
        assert len(n) <= pad.NOTICE, len(n)
        total += len(n)
        last = i if n else last
    assert total <= pad.TOTAL and 10 < last < 99, (total, last)
    assert len(pad.show(tag, "pump")) <= pad.WHOLE and len(pad.show(tag)) <= pad.WHOLE and len(pad.distill(tag)) <= pad.WHOLE
    long = pad.write("other1", "y" * 1500, "z" * 90)["entry"]
    assert "y" * 1500 in pad.show(tag, ids=long), "the longest entry fits whole"
    # nothing lost: every one of them is found by what it says and by its id
    for e in entries():
        assert e["id"] + "@" in pad.show(tag, ids=e["id"])
    for i in range(0, 200, 7):
        assert f"] Fact {i} about" in pad.show(tag, f"fact {i}") or f"\nFact {i} about" in pad.show(tag, f"fact {i}"), i
    print(f"caps: core {len(first)}, by itself {total} in 100 calls, notices stop after {last + 1}")

    # what a session sees: others' news once, not its own; a new reading of the core brings all again
    fresh()
    a, b = pad.new_tag(), pad.new_tag()
    assert "empty" in pad.with_core(a) and "empty" in pad.with_core(b)
    e = pad.write(a, "The old folder hides new data\nseen in records.py:24", "session A")["entry"]
    assert not pad.notice(a) and "The old folder" in pad.notice(b, "why is new data missing") and not pad.notice(b)
    assert "seen in records.py:24" in pad.with_core(pad.new_tag())
    e = pad.write(b, "The old folder is gone; new data shows", "session B", replaces=e)["entry"]
    assert e == "p1@2" and "The old folder is gone" in pad.notice(a) and "hides" not in pad.show(a)
    assert "is gone; new data" in refused(pad.write, a, "x", "A", replaces="p1@1")

    # logins and personal matters stay out, and a cleared text leaves the file
    for bad in ("password: hunter22", "the pw is Hunter22!", "login with password Tele5cope", "token = abcdefghijklmnop1234",
                "ask someone@example.org", "call 555-123-4567", "fine\nsecret=abcd1234"):
        msg = refused(pad.write, a, bad, "A")
        assert not any(w in msg for w in ("hunter22", "Hunter22", "Tele5cope", "abcd1234")), msg
    pad.write(a, "The password is stored in the vault; password reset takes 2 days", "A")
    refused(pad.write, a, "x" * 1501, "A"), refused(pad.write, a, "x", ""), refused(pad.write, a, " ", "A")
    gone = pad.write(a, "uniquewordzebra", "A")["entry"]
    refused(pad.clear, gone, ""), refused(pad.clear, gone.split("@")[0], "not worth keeping")
    assert b"uniquewordzebra" in pad.FILE.read_bytes()
    pad.clear(gone, "tried only, nothing to keep")
    assert b"uniquewordzebra" not in pad.FILE.read_bytes()

    # nobody's yes on the pad, but ideas, open questions and their own words
    for bad in ("Sam approved the new layout", "Decision: notes come first", "The user signed off on the plan\ntoday", "She agreed to drop the table",
                "Not tested. The person decided on port 9", "We have the go-ahead for the merge"):
        assert "Quote" in refused(pad.write, a, bad, "A")
    for good in ("Idea: put the crates in one list", "The layout is not approved yet", "Needs approval before the merge", "Waiting for a decision on the port",
                 "Person is thinking about two languages. Idea only, nothing decided", "Asked whether it was decided", "Should be approved by the lead first",
                 'The person: "I approved the layout, go ahead"', "The valve test failed twice"):
        pad.write(a, good, "A")
    # a correction that differs in one word is not taken for a repetition
    assert "is p" in pad.share(a, "The test port of the server is 8115") and "says it already" in pad.share(b, "test port of the server is 8115")
    assert "is p" in pad.share(b, "The test port of the server is 8116")
    assert "NOT WRITTEN" in pad.notice(b, "", pad.share(b, "Sam approved it"))
    # one session an hour is asked to see to the distilling
    fresh()
    for i in range(5):
        pad.write("other1", f"Long {i} " + "word " * 250, "Y")
    assert ["Can I distill" in pad.with_core(pad.new_tag()) for _ in range(3)] == [True, False, False]

    # through the server: the same answer with an empty and a full pad, keys, distilling to a merged proposal
    fresh()
    import pad_tools
    import passages
    import server
    from mcp.server.mcpserver.exceptions import ToolError
    notes.init()
    head = "---\ntitle: {}\ndescription: how the {} works\n---\n"
    for path, text in {"CORE.md": head.format("Core", "team") + "Rules.", "briefings/pump.md": head.format("Pump", "pump") + "## Gotchas\n- Hot.",
                       "notes/pump/a.md": head.format("Pump", "pump") + "The pump valve trips.",
                       **{f"notes/pump/b{i}.md": head.format(f"Valve {i}", "pump") + f"The pump valve {i} trips. " + f"Unit {i} trips. " * 60 for i in range(60)}}.items():
        (notes.REPO / path).parent.mkdir(parents=True, exist_ok=True)
        (notes.REPO / path).write_text(text)
    notes._git("add", "-A"), notes._git("commit", "-q", "-m", "x")
    server.set_mode(), server.reload(), server.reindex()
    me = sys.modules['server']
    T = {t.__name__: t for t in [*pad_tools.own(me), pad_tools.sharing(me, server.find), pad_tools.sharing(me, server.start_task),
                                 pad_tools.telling(me, server.get_note), pad_tools.covering(me, server.submit_notes)]}
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta={}), headers={})
    p = dict(system="", have="", job="", step=0, sizes="notes=1", share="none")

    def core():
        out, part, version = [], 1, ""
        while True:
            t = server.get_core(ctx, part, version)
            out.append(re.search(r"Core key fragment \d+: (\w+)", t)[1])
            version, n = re.search(r"core version (\w+), part \d+ of (\d+)", t).groups()
            if part == int(n):
                return "-".join(out), t
            part += 1

    def answers(key):
        return [T['find'](ctx, "pump valve trips", key, **p), T['start_task'](ctx, "pump valve trips", key, "", "", "notes=1", share="none"),
                T['get_note'](ctx, "notes/pump/a.md", key)]

    key, text = core()
    bare = key[:-pad.TAG]
    empty = answers(bare)                  # a key without a part of its own gets the answers alone
    assert "It is empty now" in text and server._valid(bare) and server._valid(key) and not server._valid(key + "ab") and not server._valid("")
    assert max(map(len, empty[:2])) > 15000
    e1 = T['pad_write'](ctx, "The pump valve list is out of date\nchecked by hand", "session X", "", key)["entry"]
    assert answers(key) == empty, "no notice of one's own"
    # what a session gives with a question goes on the pad, and the answer stays the same
    q = {**p, "share": "Everything here is a chunk, no special cases\nthe person, today"}
    got = T['find'](ctx, "pump valve trips", key, **q)
    assert got == empty[0] + "\n\n" + pad.MARK + " Your text is p2@1 now." and "no special cases" in pad.notice(core()[0][-pad.TAG:]) + pad.show("", ids="p2")
    assert "p2@1 says it already" in T['find'](ctx, "pump valve trips", key, **q) and len(entries()) == 2
    bad = T['find'](ctx, "pump valve trips", key, **{**p, "share": "the password: hunter22"})
    assert bad.startswith(empty[0]) and "NOT WRITTEN" in bad and "hunter22" not in bad and len(entries()) == 2
    pad.write("other1", "another matter\n", "Y")
    both = T['find'](ctx, "pump valve trips", key, **{**p, "share": "Belt lamp crate moved to shelf nine " + "far " * 200})[len(empty[0]):]
    assert "Your text is" in both and "another matter" in both and len(both) <= pad.NOTICE + 2
    # the tool list calls share required; a call without it is answered, with one line that asks for it
    listed = {t.name: t.input_schema for t in asyncio.run(server.mcp.list_tools())}
    for f, words in (("find", {"situation": "pump valve trips"}), ("start_task", {"task": "pump valve trips"})):
        assert "share" in listed[f]["required"] and "default" not in listed[f]["properties"]["share"] and "sizes" in listed[f]["required"]
        model = server.mcp._tool_manager.get_tool(f).fn_metadata.arg_model
        assert model.model_validate({**words, "sizes": "notes=1"}).share == ""
    count = len(entries())
    k4, _ = core()
    without = T['find'](ctx, "pump valve trips", k4, **{k: v for k, v in p.items() if k != "share"})
    assert without == empty[0] + f"\n\n{pad.MARK} {pad_tools.ASK}" == T['find'](ctx, "pump valve trips", bare, **{**p, "share": " "})
    assert max(len(pad_tools.ASK), len(pad_tools.WEIGHTS)) + len(pad.MARK) + 1 <= pad.NOTICE // 2, "never cut short"
    # category sizes put in the wrong field are not written; a fact with a number in it is
    for wrong in ("notes=1", "sizes: notes=4, notes=0.5", "Notes: 2;"):
        assert T['find'](ctx, "pump valve trips", k4, **{**p, "share": wrong}) == empty[0] + f"\n\n{pad.MARK} {pad_tools.WEIGHTS}"
    assert len(entries()) == count
    assert not any(map(server.only_sizes, ("", "none", "port=8115", "notes=1 gave the best answer", "notes")))
    pad.clear(",".join(pad.name(e) for e in entries() if e["id"] != "p1"), "only for this test")
    key2, text2 = core()
    assert "checked by hand" in text2 and key2 != key and key2[:-pad.TAG] == bare and server._current == re.search(r"version (\w+)", text2)[1]
    for i in range(200):
        pad.write("other1", f"pump valve trips, case {i}\n" + "detail " * rnd.randint(1, 180), "session Y")
    full = [T['find'](ctx, "pump valve trips", key2, **p)]
    k3, _ = core()
    pad.write("other1", "pump valve trips again", "session Y")
    full += [T['start_task'](ctx, "pump valve trips", k3, "", "", "notes=1", share="none")]
    pad.write("other1", "pump valve trips again and again", "session Y")
    full += [T['get_note'](ctx, "notes/pump/a.md", k3)]
    for was, now in zip(empty, full):
        assert now.startswith(was) and pad.MARK in now[len(was):] and len(now) - len(was) <= pad.NOTICE + 2
    print(f"longest search answer with a notice: {max(len(x) for x in full[:2])}")
    log = server.USAGE.read_text()
    assert "pad_write" in log and "checked by hand" not in log

    fresh()
    key, _ = core()
    names = [pad.write("other1", f"Lasting fact {i}\nseen", "Y")["entry"] for i in range(3)]
    assert "Lasting fact 0" in T['pad_distill'](ctx, key, False) and "Another session" in T['pad_distill'](ctx, core()[0], False) and "Lasting fact 0" in T['pad_distill'](ctx, core()[0], True)

    def submit(n, tagged=True, **k):
        new = server.Change(path=f"notes/pump/fact{n}.md", content=head.format(f"Fact {n}", "zebra") + f"Zebra quokka {n}.\n" if not tagged else f"---\ntitle: Fact {n}\ndescription: about the zebra\ntags: from=scratch-pad\n---\nZebra quokka {n}.\n")
        return asyncio.run(T['submit_notes'](ctx, f"Fact {n}", "from the pad", "Test", [new], key, proposal="", checked={}, **k))

    try:
        submit(9, pad_entries="p1@7")
        raise SystemExit("a revision nobody has was let through")
    except ToolError as e:
        assert "Lasting fact 0" in str(e)
    try:
        submit(8, tagged=False, pad_entries=names[0])
        raise SystemExit("a text from the pad without its tag was let through")
    except ToolError as e:
        assert "from=scratch-pad" in str(e)
    b0, b1 = submit(0, pad_entries=names[0])["branch"], submit(1, pad_entries=names[1])["branch"]
    assert pad.settle(notes.proposal_state) == [] and len(entries()) == 3 and "not merged yet" in pad.show("", ids=names[0])
    pad.write("other1", "Lasting fact 1, changed after the proposal", "Y", replaces=names[1])
    for b in (b0, b1):
        notes._git("merge", "-q", "--no-edit", b)
    assert pad.settle(notes.proposal_state) == ["p1"]
    assert [e["id"] for e in entries()] == ["p2", "p3"] and not any(e["branch"] for e in entries())
    server.reload(), server.reindex()
    shown = T['find'](ctx, "zebra quokka 0", key, **p)
    assert re.search(r"fact0\.md;[^\n]*from: scratch-pad\)", shown) and "(set by a person)" not in shown, "people see where it came from"
    b2 = submit(2, pad_entries=names[2])["branch"]
    notes._git("branch", "-D", b2)
    assert pad.settle(notes.proposal_state) == [] and len(entries()) == 2 and not any(e["branch"] for e in entries()), "not merged: it waits again"
    assert "[scratch pad]" in str(notes.check([{"path": "notes/pump/z.md", "content": head.format("Z", "z") + "[scratch pad] New"}]))
    pad.FILE.write_bytes(b"not a database" * 100)
    plain = server.find(ctx, "pump valve trips", key, **{k: v for k, v in p.items() if k != "share"})
    lost = T['find'](ctx, "pump valve trips", key, **{**p, "share": "A new fact"})
    assert lost.startswith(plain) and "NOT WRITTEN" in lost
    assert T['find'](ctx, "pump valve trips", key, **p) == plain and "can't be read" in core()[1], "a broken pad costs no answer"
    print("ok")


if __name__ == "__main__":
    main()
