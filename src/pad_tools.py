"""The scratch pad (pad.py) as a layer around the server's tools. KB_PAD=off: nothing here is used and the server is as without it.

The tools of the KB are not changed: they are wrapped. The answer comes from the tool as it is; what the pad has to say
is added after it. The pad must never cost anyone an answer.
"""

import functools
import inspect
import re

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

import pad

SHARE = Field("", description="REQUIRED in every call: what goes on the scratch pad for the other sessions. Go by the person's last message and your work since "
                          "your last call. If either holds a statement, not only a question, write it here: a rule or wish, a fact or finding, "
                          "an idea, something tried that did not work, and the change you are asked to make or are making (what, where), so nobody "
                          "does it twice or against it. Also if it is not checked yet (say so), small, or not in the KB. The point first, then where it "
                          "was seen. What the person said: their exact words in \"quotation marks\". Your own idea: call it an idea. Never write that the "
                          f"person approved or decided something. At most {pad.ENTRY} characters. No logins. Only if there was nothing but a "
                          "question, or it is on the pad already: none")
FIELD = "share"
# A client can keep the definition of a tool it loaded before the field existed, also after it reconnects: the call works
# without the field, and this line is all such a session hears of it.
ASK = f"NOT SHARED: did the person tell you something, or did you find something out? Call pad_write with it now. If not: {FIELD}=\"none\"."
WEIGHTS = f"NOT WRITTEN: {FIELD} held only category sizes, which go in sizes. {FIELD} is for what you were told or found out."
COVERS = Field("", description="scratch pad entries this proposal covers, with the revision you read, e.g. p12@1,p15@3; they leave the pad when it is "
                               f"merged. What comes from them must carry the tag from={pad.SOURCE} (pad_distill says how)")
TAGGED = re.compile(rf"(?m)^(?:<!--\s*)?tags:[^\n]*\bfrom\s*=\s*[^;\n]*\b{pad.SOURCE}\b")

# What the instructions say about the pad, for the small and the full core.
ORDER = (" The core ends with the scratch pad, short-term memory all sessions of this person share: when you find something out, are told "
         "something that holds for others too, have an idea worth keeping, or start work they should know of, write it there with pad_write "
         "at once. That needs no permission.")


def _say(server, core_key: str, situation: str = "", share: str | None = None) -> str:
    try:
        tag = server._tag(core_key)
        said = "" if share is None else ASK if not share.strip() else WEIGHTS if server.only_sizes(share) else pad.share(tag, share)
        text = pad.notice(tag, situation, said)
    except Exception as e:      # noqa: BLE001
        print(f"pad: {type(e).__name__}: {e}", flush=True)
        text = "" if pad.nothing(share or "") else f"{pad.MARK} NOT WRITTEN: the pad can't be used now."
    return f"\n\n{text}" if text else ""


def with_core(tag: str, room: int) -> str:
    """What the last part of the core ends with."""
    try:
        return pad.with_core(tag, room) + "\n\n"
    except Exception as e:      # noqa: BLE001
        print(f"pad: {type(e).__name__}: {e}", flush=True)
        return f"{pad.MARK} It can't be read now. That does not mean it is empty.\n\n"


def _more(tool, run, **fields):
    """The tool with more fields; a client sees one tool."""
    run = functools.wraps(tool)(run)
    sig = inspect.signature(tool)
    new = [inspect.Parameter(n, inspect.Parameter.KEYWORD_ONLY, default=f, annotation=str) for n, f in fields.items()]
    run.__signature__ = sig.replace(parameters=[*sig.parameters.values(), *new])
    run.__annotations__ = {**tool.__annotations__, **dict.fromkeys(fields, str)}
    return run


def sharing(server, tool):
    """start_task and find: the session gives what is new with its question, and gets the pad's news after the answer."""
    def run(*a, share: str = "", **k):
        given = inspect.signature(tool).bind(*a, **k).arguments
        return tool(*a, **k) + _say(server, given.get("core_key", ""), given.get("task") or given.get("situation", ""), share)
    return _more(tool, run, share=SHARE)


def ask_for_it(tool) -> None:
    """tool: start_task or find as registered. The tool list calls the field required, so that
    sessions fill it in; a call without it is answered all the same."""
    schema = tool.parameters
    schema["properties"][FIELD].pop("default", None)
    schema["required"] = [*schema.get("required", []), FIELD]


def telling(server, tool):
    """get_note: the pad's news after the answer."""
    def run(*a, **k):
        return tool(*a, **k) + _say(server, inspect.signature(tool).bind(*a, **k).arguments.get("core_key", ""))
    return _more(tool, run)


def covering(server, tool):
    """submit_notes: the entries a proposal covers leave the pad when it is merged, and the text says where it came from."""
    async def run(*a, pad_entries: str = "", **k):
        given = inspect.signature(tool).bind(*a, **k)
        names = pad_entries.strip()
        if names:
            server._require_core(given.arguments.get("core_key", ""))
            try:
                pad.check(names)
            except pad.Refused as e:
                raise ToolError(f"not submitted: {e}")
            if not any(TAGGED.search(c.content) for c in given.arguments["changes"]):
                raise ToolError(f"not submitted: say in the notes what comes from the scratch pad. A section of its own: <!-- tags: from={pad.SOURCE} --> "
                                f"right under its heading. A whole new file: tags: from={pad.SOURCE} in its header. Text that was there before stays untagged.")
            given.arguments["summary"] += f"\n\nDistilled from the scratch pad: {names}"
        got = await tool(*given.args, **given.kwargs)
        if names and got.get("branch"):
            pad.proposed(names, got["branch"])
            got = {**got, "scratch pad": "these entries leave the pad when the proposal is merged"}
        return got
    return _more(tool, run, pad_entries=COVERS)


def own(server) -> list:
    """The pad's own tools."""
    KEY = server.KEY

    def call(ctx, core_key, tool, do, **log):           # the usage log gets names and sizes, never the text
        server._gate(ctx, core_key, tool, **log)
        try:
            return do(server._tag(core_key))
        except pad.Refused as e:
            raise ToolError(f"not done: {e}")

    def read(ctx: Context, core_key: str = KEY,
             situation: str = Field("", description="what you are doing, in a sentence; the closest entries come first. Empty: the newest first"),
             ids: str = Field("", description="only these entries, whole, e.g. p12,p15")) -> str:
        """Read the scratch pad: short-term memory that all sessions of this person share, private to them.

        It holds what other sessions found out, were told, tried, think, or are busy with right now, and has not reached the KB yet.
        You got it with the core; answers tell you when it changed. Look again before you change something others may work
        on, before you commit or open a pull request, and when you are stuck. It is no place for decisions: nothing on it shows
        that the person approved something.
        """
        return call(ctx, core_key, "pad", lambda tag: pad.show(tag, situation, ids), ids=ids)

    def pad_write(ctx: Context, text: str = Field(description=f"what another session needs to know, at most {pad.ENTRY} characters. The first line is its title: say the "
                                                              "point there. Then where it comes from (file:line, command, log, test) with the values that matter. What the "
                                                              "person said: their exact words in \"quotation marks\". Your own idea: call it an idea"),
                  who: str = Field(description="which session this is: its name or task"),
                  replaces: str = Field("", description="to correct or update an entry: its name with revision, e.g. p12@1. Empty: a new entry"),
                  core_key: str = KEY) -> dict:
        """Write to the scratch pad, so that the other sessions know it and you still have it after your context is compacted.

        Do it on your own, at once and before you reply, whenever you have something that would save another session work or a mistake:
        something you found out, something the person told you that holds for others too, an idea, what did not work, what you are changing now.
        If an entry is no longer right, replace it instead of adding a second one. Work that is done or a fact that changed: update your entry.
        Never write that the person approved, agreed to or decided something: quote their words, or leave it out.
        Not for logins (say where they are stored), personal matters, or what the KB already says.
        """
        return call(ctx, core_key, "pad_write", lambda tag: pad.write(tag, text, who, replaces), chars=len(text), replaces=replaces)

    def pad_clear(ctx: Context, entries: str = Field(description="with the revision you read, e.g. p12@1,p15@3"),
                  why: str = Field(description="why nothing in them is worth keeping, or which note already has it"),
                  core_key: str = KEY) -> dict:
        """Take entries off the scratch pad that have nothing worth keeping. There is no way back. What is worth keeping goes into
        the KB first: submit_notes with pad_entries; those leave by themselves once merged. Age alone is no reason."""
        return {"cleared": call(ctx, core_key, "pad_clear", lambda tag: pad.clear(entries, why), entries=entries)}

    def pad_distill(ctx: Context, core_key: str = KEY,
                    take: bool = Field(False, description="true: take it over from another session, when the person says that one is not at it any more")) -> str:
        """Take on moving the scratch pad's lasting content into the KB, when the person asks for it or says yes to it.
        You get the oldest entries and what to do with them. Only one session does this at a time."""
        return call(ctx, core_key, "pad_distill", lambda tag: pad.distill(tag, take), take=take)

    read.__name__ = "pad"
    return [read, pad_write, pad_clear, pad_distill]
