# gnops-kb-mcp

[MCP](https://modelcontextprotocol.io) server that gives every Claude session
the Gemini RTSW team's shared notes, and lets sessions propose updates to them.
Shipped as a container and installed by RPM (gemini-rtsw-ci type C).

The notes are markdown in a git repo (`NOTES_REMOTE`). The server reads the
merged branch; sessions can only propose changes, as pull requests that a
person reviews and merges. See `src/seed/` for the layout and the distill
instructions a new notes repo starts with.

## Getting started

Runs locally in Docker (Mac or Linux), so it works from anywhere.

1. **Tokens** (GitHub, Settings, Developer settings):
   - a classic token with `read:packages`, then `docker login ghcr.io -u <github user>` (paste the token as the password);
   - a fine-grained token: owner `gemini-rtsw`, repository `gnops-kb-notes` only,
     Contents and Pull requests read/write. The installer asks for it.
2. **Install** (re-run to upgrade; settings stay in `~/.gnops-kb`):
   ```
   curl -fsSL https://raw.githubusercontent.com/gemini-rtsw/gnops-kb-mcp/main/install.sh | bash
   ```
3. **Check:** `claude mcp get gnops-kb` shows Connected. Start a new Claude Code
   session; it reads the core (`get_core`) before its first reply.
4. **Use:** it is automatic. `/mcp__gnops-kb__brief <system>` loads one briefing;
   "distill this conversation to the notes" proposes a note as a PR for review.
   Notes are leads, not live truth: check the source before acting.

Remove: `docker rm -f gnops-kb-mcp; rm -rf ~/.gnops-kb; claude mcp remove gnops-kb -s user`.
Overrides: the comments at the top of install.sh.

## What it provides

| MCP | What it does |
|---|---|
| server instructions | a mandatory order to read the core first, then the list of systems; sent to every session at connect, rebuilt after each refresh. Kept well under the ~4k characters Claude Code shows |
| `get_core(part)` | the core every session reads before it starts: `TEAM.md`, `core/*.md` (general cross-system knowledge), every briefing in full, and an index of every note; built once after each refresh, not per call, and split into parts of `CORE_PART_CHARS` (25k chars; Claude Code saves larger tool results to a file the model may skip). Each part names the core version and ends with a key fragment; later parts come from the version the session started on, so a merge mid-read does not break its key. The other tools require the joined key (`core_key`); keys of a replaced version stay valid for `CORE_KEY_HOURS` (24) |
| `list_briefings`, `get_briefing` | per-system briefings (`briefings/<system>.md`); the core carries them in full while the core fits `CORE_MAX_CHARS` (200k chars), else as summaries |
| `list_notes`, `search_notes`, `get_note` | the detailed notes (`notes/<system>/*.md`): one system's list with descriptions, ranked word search (title and description hits first), one file |
| `submit_notes` | propose new or updated files: a branch plus a pull request; passwords and tokens are rejected, and core/ and notes/ files need a `title:`/`description:` header (the description is what the index shows). At most 20 files per call; for a larger set, pass the returned branch as `proposal` in further calls to add to the same pull request |
| prompt `brief` | `/mcp__gnops-kb__brief ted` loads a briefing into the session |
| prompt `distill` | `/mcp__gnops-kb__distill` distills the current session and submits it |
| prompt `distill_all` | `/mcp__gnops-kb__distill_all` distills your past local sessions |

The notes checkout follows the remote every `REFRESH_SECONDS`; the core and the
instructions are rebuilt then, so a merged note reaches new sessions within one
refresh.

Plain HTTP: `GET /start?cwd=<dir>` returns the order to read the core and names
the folder's system (for the optional hook below), `GET /usage` (recent tool
calls: core parts read, searches, notes opened, refused calls; every call is also appended to
`$KB_DATA/usage.jsonl`), `GET /health`.

## Install on a shared server (RPM)

```
sudo dnf install gnops-kb-mcp
sudo vi /etc/sysconfig/gnops-kb-mcp      # NOTES_REMOTE, GITHUB_TOKEN, port
sudo systemctl enable --now gnops-kb-mcp
```

The unit runs `ghcr.io/gemini-rtsw/gnops-kb-mcp:<version>-git<hash>` with
`--read-only`; the notes checkout lives in `/var/lib/gnops-kb-mcp`.

## Connect (each person, once)

```
claude mcp add --scope user --transport http gnops-kb http://<host>:8002/mcp
```

Optional, to repeat the order to read the core when a session starts, resumes
or compacts: add to `~/.claude/settings.json`

```json
"hooks": {
  "SessionStart": [{
    "matcher": "startup|resume|clear|compact",
    "hooks": [{"type": "command",
               "command": "curl -sfG -m 3 --data-urlencode \"cwd=$PWD\" http://<host>:8002/start || true"}]
  }]
}
```

## Develop

```
docker build -t gnops-kb-mcp:dev .
mkdir -p /tmp/kb && chmod 777 /tmp/kb
docker run --rm --network host -v /tmp/kb:/data gnops-kb-mcp:dev   # local-only notes repo
python test_client.py http://localhost:8002/mcp            # --submit: also a real test proposal (test servers only)
./gemini-rtsw-ci/build_rpm.sh --profile lightweight --el 9
```
