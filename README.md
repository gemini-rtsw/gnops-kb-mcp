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
2. **Install** (re-run to upgrade; settings stay in `~/.gnops-kb`). The first time it loads about 5 GB before the server starts:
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

### The small core (`CORE_MODE=small`: what every new install gets)

With `full` every session reads the whole core first, about 45k tokens. With
`CORE_MODE=small` it reads a short one, `CORE.md` in the notes repo plus one
line per system, and asks for the rest:

| MCP | What it does |
|---|---|
| `start_task(task)` | first call for a task: names the system it matched and the runners-up, gives that system's warnings in full, a procedure card if there is one (`kind: procedure` in the note's header), what to read before the first step, and the passages closest to the task. Says "No match" when the KB has nothing |
| `find(situation, system, job, have, step, sizes)` | replaces `search_notes`; for use all through a job. Returns whole passages: exact matches first (ticket, address, PV, `file:line`), then the closest in meaning from each category (notes, fault reports, tickets, documents ...; rare words and vectors, merged). Every category is loaded, ranked, sized and shown the same way. A passage of another system than the ones named is marked as such and gets at most a third of its category's room. `have` lists passage ids the session already holds; `sizes` splits the one room between the categories, the notes included, e.g. `notes=4,faults=2,jira=1`. `sizes` is required in `find` and `start_task`: the session chooses in every call and the server has no split of its own; a call without it is refused with the list of categories |
| `save_correction(passage, wrong, right, why, their_yes)` | when the person says something in the KB is wrong, the session asks "Can I save the correction?", and only their yes gets here. Proposes the current fact for review, with the old text kept under it, marked. `KB_ASK=off` turns the ask and the tool off |

- **Turn on:** set `CORE_MODE=small` and restart. **Turn off:** `full`, restart.
  On a shared server the setting is in `/etc/sysconfig/gnops-kb-mcp`, then run the
  setup; with the installer, `CORE_MODE=small` in front of `bash` (kept across re-runs).
- Without a `CORE.md` in the notes the server says so in its log and stays on full.
- `CORE.md`'s header says what to read first for which job (`routing()` in `src/start_task.py`).
- **How it searches:** rare words and vectors each rank all passages; the two orders
  are merged. There is no re-ranker: neither open one tried (MiniLM, GTE) improved on this.
- **Vectors** (`src/embed.py`): a 195 MB open model that is part of the image
  (granite-embedding-small-english-r2, Apache-2.0), run on the server's CPU.
  Nothing is sent out. Each text is embedded once and kept in `$KB_DATA/vectors`.
  Outside the image, put the three files the Dockerfile names in `EMBED_DIR`;
  without them the search uses words and tags alone. `EMBED_THREADS` limits the
  cores it uses (default: half, at most 8).
- **Other sources** (`src/records.py`): fault reports, tickets, documents. One file per
  source, `<name>.jsonl.gz`, one record per line with `key`, `title`, `text`, and
  optionally `systems` and `created`. A new source needs no code. They are searched
  together with the notes but listed apart, with source and date. All of them share one
  fixed room, so more data never makes an answer longer. `"cut": true` marks a record that is
  one ready-made piece of a document (cut by a model, say); others are cut at headings and
  paragraphs. A file put by hand and called `<name>.local.jsonl` is added to the release's `<name>`: for documents
  that must not leave the machine. `about.json` beside the files tells sessions what each source holds.
- **Categories** (`src/categories.py`, `KB_BUCKETS_BY=category`): buckets by what a passage is about instead of where
  it came from. A site's team keeps its own list, a text file: each category with its name, what belongs in it and what does not,
  and which sources are all of one category. A second file holds what a model read, passage by passage; it is made beside
  the server, which itself uses no model for it. Both come with the notes repo's release. A passage nobody has read
  yet, such as a new note, takes the main category of the nine read passages closest to it in meaning; the tag of a
  note goes before all of it. **The session that saves chooses it**, section by section, because it knows the whole job:
  `<!-- tags: type=<category>; system=ted; touches=ag; job=reboot -->`. `submit_notes` refuses a new or changed section without a
  category and answers with the list; `get_note("DISTILL.md")` ends with it; `save_correction` gives the corrected section the
  category its passage had, or the one the session names. `/health` says how many passages got theirs which way.
- **History:** text that is no longer true stays, marked `<!-- status: older; now=...; why=... -->`
  (or `uncertain`); a ticket or document is marked from the note that corrects it,
  `<!-- corrects: KEY; text=...; why=... -->`. Search shows the current text first and labels the
  old one. When a note is saved, the server lists pieces of other files that may still say
  the old thing.
- **Install and upgrade:** `install.sh` first runs `python server.py --index` with the new image and the same `/data`: it
  loads and builds everything and prints how far it is (step, file of how many, size). The server starts only when that
  ended without an error; an old one keeps answering until then. If something can't be loaded, nothing is started or
  replaced, and running the installer again goes on from there (a file cut short starts over, at most 1 GB).
- **After a restart** of the container or the computer the server reads its index from disk again, a minute or so. It answers
  in that time, by words only, and every answer says that it is partial. `/health` says `"search": "loading"`, what it is
  doing (`loading`) and what the search by meaning runs on now (`meaning`). A server started without the step above
  loads everything in this state, which can take hours. Notes merged meanwhile are fetched every `REFRESH_SECONDS`
  and found by words; the search by meaning gets them right after the load.
- **Searching in steps** (`src/start_task.py`, on, `KB_FOLLOW=off`): a first search (`start_task`, or
  `find` with `step` 0) returns 8,000 characters of passages and ends by asking for a follow-up;
  the session writes it from what it has just read and passes `step` 1, then 2, each 5,500
  characters. A session is told, not forced: `usage.jsonl` has the `step` of every `find`. Off: every search is one
  full answer of up to 22,000 characters and nothing is asked for.
- **Room by match** (`find` in `src/passages.py`, on, `KB_MATCH=off`): the weight the session gave
  a category is multiplied by (the category's best match / the best match of any category) ** 8,
  the mean of the word search and the vectors. A category that matches the situation badly gives
  room to those that match it well. One rule for every category; a weight of 0 still leaves a
  category out. Off: the session's weights stand exactly as given.
- **One ranking** (`find_one` in `src/passages.py`, off, `KB_ONE_RANKING=on`): instead of a room per category, all passages
  stand in one order, and each bucket (a source, or a tag) is only guaranteed a small minimum. Five settings
  tune it; what each does, and what turning it up or down costs, stands beside it in the settings file
  (`deploy/gnops-kb-mcp.sysconfig`). It replaces room by match.
- **Multi-vector** (`src/multi.py`, on with one ranking, `KB_MULTI=off`): one vector per word piece instead of one per
  passage, by a second open model in the image (answerai-colbert-small-v1, 34 MB, Apache-2.0). Kept in
  `$KB_DATA/multi`: 4 GB for 275,000 passages, loaded from the release in a few minutes or, without it, made here in one
  to two hours; then only what is new. Outside the image the two
  files go in `COLBERT_DIR`. `/health` says which search by meaning runs. Put `$KB_DATA/multi` on an SSD, or name another
  folder in `MULTI_CACHE`: from cold hard disks a search took 17 s, from an SSD under 2 s, and 0.6 s once in memory.
  With it the server takes about 5 GB of memory for 311,000 passages.
- **Confidence** (`src/confidence.py`, off, `KB_CONFIDENCE=on`): passages a person reported wrong
  rank lower until they are corrected.
- **Scratch pad** (`src/pad.py`, `src/pad_tools.py`, on, `KB_PAD=off`): short-term memory that all sessions of one person
  share, in `$KB_DATA/pad.sqlite` of the server they run. Private to them: not in git, never in the search results. An entry is
  a plain piece of text: a finding, an idea, what the person said, work under way.
  - *Reading:* it comes with the core (at most 4,000 characters), then a notice of at most 300 after an answer when
    something changed, 12,000 in all per reading of the core. The answers themselves are not shortened. `pad` shows more.
  - *Writing:* `pad_write`, and the field `share` in `start_task` and `find`. The tool list calls it required; a call
    without it is answered all the same, with a line that asks for it, because a client may still hold a tool list from before
    the field. Text that is only category sizes is not written.
  - *No decisions:* a text that says a person approved or decided something is refused, unless it quotes their words.
    That is a check of the wording; it can't tell a false quote.
  - *Into the KB:* `pad_distill` gives a session the oldest entries, after the person's yes. `submit_notes(pad_entries=...)` ties them
    to a proposal, which must tag what came from them `from=scratch-pad`; results show the tag. An entry
    leaves when that proposal is merged, or when a session clears it with a reason; never by age.
  - Logins are refused by pattern, which a password in plain words can pass.
  - The last core key fragment is 6 characters longer: that part is the session's own and tells the server what it has seen.
  - Off: the tools, fields and texts are gone and the entries stay in the file for when it is on again.
- **Settings of the search**, all environment variables of the container, read at start. Each
  switch takes `on` or `off`; the ones with a number also take the number.

  | Setting | Default | What it does |
  |---|---|---|
  | `KB_FOLLOW` | `on` (2) | follow-up searches asked for after each first search; `off`: none |
  | `KB_FIRST` | 8000 | characters of passages in a first search, with follow-ups on |
  | `KB_MORE` | 5500 | characters of passages in each follow-up |
  | `KB_MATCH` | `on` (8) | room by match and its strength; `off`: the session's sizes stand as given |
  | `KB_ONE_RANKING` | `off` | one ranking with a minimum per bucket |
  | `KB_BUCKETS_BY`, `KB_BUCKETS`, `KB_BUCKET_MIN` | `source`, 7, 700 | what a bucket is (`source`, `category`, `type` from `types.json`, `tags`, `off`), how many, characters guaranteed to each |
  | all of the search by category | `src/settings-category.env` | the tested values together; what a new install starts with |
  | `KB_CATEGORIES` | `gn` | with `category`: which list, `categories-<name>.toml` and `tags-<name>.tsv.gz` |
  | `KB_CHUNKS`, `KB_MORE_CHUNKS`, `KB_BUCKET_CHUNKS` | 0, 8, 1 | count passages instead of characters: in a first search (0: by characters), in a follow-up, for each bucket; every passage whole |
  | `KB_BUCKET_SHAPE` | empty | graded buckets: `4,3,2` gives the best-matching bucket 4 times its number, the next 3, then 2, the others one |
  | `KB_REPEATS` | on | `once`, `dates` or a share of the words: a text copied from page to page is shown once |
  | `KB_BUCKET_POOL`, `KB_BUCKET_BOOST`, `KB_BUCKET_FITS`, `KB_TOUCHES` | 0, 0, 1, 0 | sizes by match, larger buckets for what is asked, several buckets for a passage, systems only touched; see the config file |
  | `KB_CAP` | 45000 | with `KB_CHUNKS`: characters where a search stops, a safety net only |
  | `KB_BUCKET_BEST`, `KB_BUCKET_GOOD`, `KB_BUCKET_NAMED`, `KB_BUCKET_SHARED` | off, 0, 0, off | how a bucket is filled; see the config file |
  | `KB_SIZES_BY` | `source` | `type`: a session's sizes also raise the kind of text they stand for |
  | `KB_PER_FILE`, `KB_EXACT_SHARE`, `KB_JOB_BOOST`, `KB_CONSIDERED` | 6, 0.2, 0.25, 3000 | limits that seldom need a change; see the config file |
  | `KB_SYSTEM_BUCKETS` | 0 | beside them: one more for each of the best systems that the answer does not show yet |
  | `KB_BOOST`, `KB_RATIO` | 0.1, 0.9 | how much the session's sizes and systems count; words (0) or meaning (1) |
  | `KB_MULTI` | `on` | with one ranking: search by meaning with multi-vector |
  | `KB_SHORT_FORMS` | `off` | with multi-vector: a question is also searched with the acronyms the documents define (`src/short_forms.py`) |
  | `KB_LIMIT` | 24000 | characters of one whole answer, warnings included |
  | `KB_PAD` | `on` | the scratch pad; `off` removes its tools, fields and texts |
  | `KB_CONFIDENCE` | `off` | passages reported wrong rank lower |
  | `KB_ASK` | `on` | sessions ask "Can I save the correction?"; `off` also removes `save_correction` |

  A new install, personal or on a shared server, gets the small core and the search by category; one that is already there keeps its settings.
- **Ready-made data** (`src/release.py`): the notes repo has a release, `kb-data`, with
  the vectors and the other sources. The server gets it at the first start and looks
  for newer files at every refresh, with the token that clones the notes. The notes
  repo's pipeline makes the vectors on each merge (`src/build_vectors.py`). Without the
  release the server embeds what is missing itself. Before a vectors file is used, the model's
  stamp in it, its shape and a sample of its texts, embedded again, must fit this model
  (`src/embed.py`). A server refuses a file that fails, says so in its log and in `/health`
  (`"vectors": "refused"`) and embeds the texts itself; the pipeline stops and leaves the
  release as it was. A few wrong vectors in a good file can slip through.
  The multi-vector files (`src/shelf.py`, made by `src/build_multi.py`) lie in the same release, 4 GB in parts of up to
  1 GB and a list that names the parts belonging together. Only a server that uses multi-vector loads them, and only the
  parts with passages it lacks; size, checksum and a few passages embedded again are checked first. A merge replaces
  only a small part. Parts of a state no longer listed are deleted one publishing later. For a new model, or a release
  without them, make the first ones on a workstation, from the files of a server that has all passages:
  `MULTI_CACHE=<its multi folder> KB_DATA=<dir with notes/ and release/> python src/build_multi.py --first --publish`.
  The publishing runs one at a time (`concurrency` in the notes repo's workflow); a run that finds another list than the
  one it started from stops. A source can also be put by hand
  in `$KB_DATA/sources`; it then goes before the release's file of that name. Clean out
  secrets and personal details before a file goes in: every reader of the notes repo
  can read it.
- **What it needs:** up to 0.7 GB of memory with the notes alone, 1.5 GB with 64,000
  passages. Embedding those without the release takes about half an hour, once, and
  up to 2.3 GB; until it is done the search answers by words. 230,000 passages: about 2.3 GB
  of memory, two hours of embedding, once.
- **Tags** are guessed: the system from the folder and the names in the text, the
  job from its words. A person overrides them in a note's header,
  `tags: job=reboot; system=ted,ag`, or for one section with
  `<!-- tags: job=reboot; system=ted,ag -->` under its heading. `from=scratch-pad` in the same place says
  where a text came from; it is shown with the passage and changes nothing in the search.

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
sudo gnops-kb-mcp-setup        # asks for the GitHub token, loads everything, then starts the service
```

- **Once per host, before that:** Docker installed and running, the team's dnf repo, and the user `software` logged in to GHCR
  (`sudo runuser -u software -- docker login ghcr.io`, classic token with `read:packages`). For other machines to reach it, open port 8002.
- **The same as on a Mac:** the setup command runs the package's copy of `install.sh`: same question, load, progress, messages
  and search. It differs in where the files are, in systemd starting the server instead of Docker, and in leaving Claude Code to each person.
- **The package itself loads nothing:** a `dnf` transaction should not wait for 5 GB. The first load takes from 20 minutes to
  hours; run the setup in `tmux` or `screen`.
- **Settings** are in `/etc/sysconfig/gnops-kb-mcp`, the token too. To change the port or host names, edit it before the setup.
- **The scratch pad** is shared by everybody who uses the server. `KB_PAD=off` turns it off.
- **Upgrade:** `sudo dnf upgrade gnops-kb-mcp`, then `sudo gnops-kb-mcp-setup`. The old version keeps answering until the new
  one is loaded. Needs memory for both, about 6 GB more than the server uses.
- **After a change of the settings:** `sudo gnops-kb-mcp-setup` too, not only a restart.
- **If the load fails** nothing changes. The command says why; run it again and it goes on from there.
- **Restart or reboot:** the service starts the last version that was loaded completely, named in
  `/var/lib/gnops-kb-mcp-setup/image.env`, also when a newer package is installed but not loaded yet. It reads its index from disk
  first, a minute or so, and says in its answers that they are partial. Without that file the service does not start
  ("assertion failed"): run the setup command.

The service runs `ghcr.io/gemini-rtsw/gnops-kb-mcp:<version>-git<hash>` with
`--read-only`; the notes checkout and the search data live in `/var/lib/gnops-kb-mcp`.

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
python test_passages.py                                   # tags, exact lookup, routing, fallback
KB_DATA=<dir with notes/> python check_start_task.py      # no warning is ever dropped
python test_release.py                                     # the release download, no network
python test_vectors.py                                     # vectors of another model are refused
python test_shelf.py                                       # the multi-vector files in the release, no network, no model
python test_multi.py                                       # multi-vector and the one ranking, no model
python test_categories.py                                  # the list, the tags, and text nobody has read
python test_short_forms.py                                 # acronyms from the documents
python test_correction.py; python test_confidence.py      # what a correction does to a note; reports follow the words
python test_start.py                                       # an answer given while sources still load says so
python test_client.py http://localhost:8002/mcp            # --submit: also a real test proposal (test servers only)
./gemini-rtsw-ci/build_rpm.sh --profile lightweight --el 9
```
