#!/bin/bash
# gnops-kb installer. One script, two ways to run it:
#
#   A Mac or Linux machine with Docker, for one person:
#     curl -fsSL https://raw.githubusercontent.com/gemini-rtsw/gnops-kb-mcp/main/install.sh | bash
#   A shared Linux server, after `dnf install gnops-kb-mcp`:
#     sudo gnops-kb-mcp-setup        (the package's copy of this script, for the version of the package)
#
# Both ask for the GitHub token once, load and build everything (about 5 GB the first time), and start the server
# only when that is complete; until then an older one keeps answering. If it stops on the way, run it again: what
# came is kept. Run it again too after an upgrade of the package, and to upgrade a personal install; settings and
# token stay. What differs is below, under "Where things are" and in start_server: Docker restarts a personal server,
# systemd a shared one.
#
# Needs: Docker running; a GitHub account with access to gemini-rtsw; two tokens:
#   - GHCR (classic token, read:packages), for `docker login ghcr.io`, to pull the image. On a shared server the
#     user `software` logs in, never root
#   - notes (fine-grained, owner gemini-rtsw, repo gnops-kb-notes only,
#     Contents + Pull requests read/write), asked for below and stored in the settings file
#
# Overrides (environment): GITHUB_TOKEN (skips the question), CORE_MODE; for a personal install also GNOPS_KB_IMAGE,
# GNOPS_KB_PORT (8002), GNOPS_KB_DIR (~/.gnops-kb), GNOPS_KB_NAME (container, gnops-kb-mcp), and to try a branch:
# GNOPS_KB_IMAGE as built on this machine, NOTES_BRANCH.
# Written for bash 3.2 (macOS).
set -euo pipefail

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# --- Where things are
SERVICE="${GNOPS_KB_SERVICE:-}"                 # set by gnops-kb-mcp-setup: a shared server, run by systemd
IMAGE="${GNOPS_KB_IMAGE:-ghcr.io/gemini-rtsw/gnops-kb-mcp:latest}"
if [ -n "$SERVICE" ]; then
    NAME=gnops-kb-mcp
    ENV_FILE="${KB_CONF:-/etc/sysconfig/$NAME}"
    DATA="${KB_DIR:-/var/lib/$NAME}"
    STATE="${KB_STATE:-/var/lib/$NAME-setup}"   # not under DATA: the container can write there, and this names what root starts
    AGAIN="sudo gnops-kb-mcp-setup"
    RUN=(--network host)
    MOUNT="$DATA:/data:z"                       # z, not Z: Z takes the files from the server that still runs (SELinux)
else
    NAME="${GNOPS_KB_NAME:-gnops-kb-mcp}"
    DIR="${GNOPS_KB_DIR:-$HOME/.gnops-kb}"
    ENV_FILE="$DIR/gnops-kb.env"
    DATA="$DIR/data"
    AGAIN="the install line"
    RUN=(--platform linux/amd64)
    MOUNT="$DATA:/data"
fi

setting() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -1; }
put() {      # a setting's new value, in its place in the file; everything else in the file stays
    (umask 077; KEY="$1=" VALUE="$2" awk '
        index($0, ENVIRON["KEY"]) == 1 { if (!done) print ENVIRON["KEY"] ENVIRON["VALUE"]; done = 1; next }
        { print }
        END { if (!done) print ENVIRON["KEY"] ENVIRON["VALUE"] }' "$ENV_FILE" > "$ENV_FILE.new")
    cat "$ENV_FILE.new" > "$ENV_FILE"           # into the same file: owner and SELinux label stay
    rm -f "$ENV_FILE.new"
    chmod 600 "$ENV_FILE"
}
field() { curl -s --max-time 10 "http://localhost:$PORT/health" 2>/dev/null | sed -n "s/.*\"$1\": *\"\([^\"]*\)\".*/\1/p"; }
running() {
    if [ -n "$SERVICE" ]; then systemctl is-active -q "$NAME"; else [ -n "$(docker ps -q --filter "name=^$NAME\$")" ]; fi
}
now() { if running; then echo "The old server is still running, unchanged."; else echo "No server was started."; fi; }

start_server() {
    if [ -n "$SERVICE" ]; then
        echo "IMAGE=$IMAGE" > "$STATE/image.env.new" &&   # the service starts what this names, after a reboot too
            mv "$STATE/image.env.new" "$STATE/image.env" &&
            systemctl daemon-reload && systemctl enable -q "$NAME" && systemctl restart "$NAME"
    else
        docker rm -f "$NAME" >/dev/null 2>&1 || true
        docker run -d --name "$NAME" --restart unless-stopped ${RUN[@]+"${RUN[@]}"} -p "127.0.0.1:$PORT:8002" \
            --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
            --env-file "$ENV_FILE" -v "$MOUNT" "$IMAGE" >/dev/null
    fi
}
LOGS="docker logs $NAME"
[ -z "$SERVICE" ] || LOGS="journalctl -u $NAME"

# --- 1. Docker
if [ -n "$SERVICE" ]; then
    [ "$(id -u)" = 0 ] || die "Run it as root: $AGAIN"
    mkdir -p "$STATE"
    exec 9> "$STATE/lock"
    flock -n 9 || die "Another gnops-kb-mcp-setup is running."
fi
command -v docker >/dev/null || die "Docker is not installed (Mac: Docker Desktop, or Colima)."
docker info >/dev/null 2>&1 || die "Docker is not running, or this user can't use it. Start Docker and run $AGAIN again."

# --- 2. Image (private on GHCR)
if [ -n "$SERVICE${GNOPS_KB_IMAGE:-}" ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
    say "Using the image that is here, $IMAGE"       # the package's version, or built here to try a branch
    [ -n "$SERVICE" ] || RUN=()
elif [ -n "$SERVICE" ]; then
    say "Pulling $IMAGE"
    runuser -u software -- docker pull "$IMAGE" >/dev/null || die "Could not pull $IMAGE. $(now)
       Log the user \`software\` in to GHCR once, with a classic token that has read:packages:
       sudo runuser -u software -- docker login ghcr.io
       then run $AGAIN again."
else
    say "Pulling $IMAGE"
    docker pull --platform linux/amd64 "$IMAGE" >/dev/null || die "Could not pull $IMAGE. $(now)
       Log in to GHCR with a classic token that has read:packages:
       docker login ghcr.io
       then run $AGAIN again."
fi

# --- 3. Settings: a new install gets the search by category, whose tested settings are in the image; one that is there
# keeps what it has. On a shared server the package brings the file, with the same settings.
if [ ! -f "$ENV_FILE" ]; then
    [ -z "$SERVICE" ] || die "$ENV_FILE is missing. Reinstall the package: sudo dnf reinstall $NAME"
    keep=""
    if [ "${CORE_MODE:-small}" = small ]; then
        keep="$(docker run --rm ${RUN[@]+"${RUN[@]}"} "$IMAGE" cat settings-category.env | grep -E '^KB_[A-Z_]+=')" ||
            die "$IMAGE has no settings-category.env: it is older than this installer. Pull a newer one, or set CORE_MODE=full."
    fi
    mkdir -p "$DATA"
    chmod 700 "$DIR"
    chmod 777 "$DATA"     # the container runs as nobody and keeps the notes checkout here
    (
        umask 077
        cat > "$ENV_FILE" <<EOF
NOTES_REMOTE=https://github.com/gemini-rtsw/gnops-kb-notes.git
NOTES_BRANCH=main
GITHUB_TOKEN=
REFRESH_SECONDS=300
CORE_MODE=small
$keep
EOF
    )
fi
[ -n "$(setting CORE_MODE)" ] || put CORE_MODE full       # settings from before there was a choice
[ -z "${CORE_MODE:-}" ] || put CORE_MODE "$CORE_MODE"
if [ -n "$SERVICE" ]; then
    PORT="$(setting MCP_PORT)"; PORT="${PORT:-8002}"
else
    PORT="${GNOPS_KB_PORT:-8002}"
    put NOTES_BRANCH "${NOTES_BRANCH:-main}"
fi
URL="http://localhost:$PORT/mcp"
mode="$(setting CORE_MODE)"

[ -z "${GITHUB_TOKEN:-}" ] || put GITHUB_TOKEN "$GITHUB_TOKEN"
if [ -z "$(setting GITHUB_TOKEN)" ] && [ -n "$(setting NOTES_REMOTE)" ]; then
    (: < /dev/tty) 2>/dev/null || die "GitHub token needed, and there is no terminal to ask for it. $(now)
       Run $AGAIN in a terminal, or put the token in $ENV_FILE as GITHUB_TOKEN=... first."
    cat <<'EOF'

The server needs a GitHub token to clone the private notes repo and to open
proposal PRs from submit_notes. Create a fine-grained token at:

    https://github.com/settings/personal-access-tokens/new

  Resource owner:       gemini-rtsw
  Repository access:    Only select repositories -> gnops-kb-notes
  Permissions -> Repository permissions:
      Contents:         Read and write
      Pull requests:    Read and write
  (Metadata: Read is added automatically; nothing else is needed.
   Choosing the repo alone is not enough: without Contents the clone fails.)

If the org asks for approval, wait until it is approved before pasting.

EOF
    printf 'Paste the token (input is hidden), then press Enter: '
    read -rs token < /dev/tty
    echo
    [ -n "$token" ] || die "No token given. $(now)"
    put GITHUB_TOKEN "$token"
fi
say "Settings in $ENV_FILE"

# --- 4. The search needs its data and an index of them. All of it is made here, before the server starts (an old one goes
# on answering): a server that has only half of it says "not found" about things that are there.
if [ "$mode" = small ]; then
    say "Loading and building everything the search needs. The first time this takes from 20 minutes to hours"
    docker rm -f "$NAME-load" >/dev/null 2>&1 || true      # left behind if the terminal of an earlier run went away
    code=0
    docker run --rm --name "$NAME-load" ${RUN[@]+"${RUN[@]}"} --read-only --tmpfs /tmp --cap-drop ALL \
        --security-opt no-new-privileges --env-file "$ENV_FILE" -v "$MOUNT" "$IMAGE" python server.py --index || code=$?
    case $code in
        0) ;;
        3) put GITHUB_TOKEN ""        # the next run asks again
           die "GitHub refused the token (above): wrong, expired, or not approved yet. $(now)
       Run $AGAIN again to enter a new one; everything else is kept." ;;
        137) die "The load was stopped, most likely for lack of memory: it needs about 6 GB. $(now)
       Give it more (Docker Desktop: Settings, Resources), then run $AGAIN again: it goes on from here." ;;
        *) die "Not everything could be loaded (above). $(now)
       Run $AGAIN again: it goes on from here, what came is kept." ;;
    esac
fi

# --- 5. The server
say "Starting $NAME on port $PORT"
start_server || die "The server did not start. See: $LOGS"
ok=""
for _ in $(seq 1 60); do
    if curl -sf "http://localhost:$PORT/health" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
done
if [ -z "$ok" ]; then
    $LOGS 2>&1 | tail -20 >&2 || true
    die "The server did not come up (log above). Settings and data are kept.
       A git error in the log means the token: remove it from $ENV_FILE, and $AGAIN asks for a new one."
fi
if [ "$mode" = small ]; then
    say "Server up. It reads the index into memory, some minutes at most"
    ready=""
    for i in $(seq 1 180); do
        if [ "$(field search)" = ready ]; then ready=1; break; fi
        [ $((i % 6)) -ne 0 ] || say "  still reading ($((i / 6)) min) $(field loading)"
        sleep 10
    done
    [ -n "$ready" ] || die "The server runs but is not complete after 30 minutes. See: $LOGS"
    say "Ready: search by meaning: $(field meaning); categories: $(field categories)"
else
    say "Server up: $(curl -s "http://localhost:$PORT/health" | cut -c1-80)..."
fi

# --- 6. Claude Code: on one's own machine here, for a shared server by each person
if [ -n "$SERVICE" ]; then
    cat <<EOF

Done. Each person adds it to their Claude Code once:
    claude mcp add --scope user --transport http gnops-kb http://$(hostname -f 2>/dev/null || hostname):$PORT/mcp
EOF
elif command -v claude >/dev/null; then
    if claude mcp get gnops-kb >/dev/null 2>&1; then
        say "Claude Code already has gnops-kb (check its URL is $URL with: claude mcp get gnops-kb)"
    else
        claude mcp add --scope user --transport http gnops-kb "$URL" && say "Added gnops-kb to Claude Code"
    fi
    printf '\nDone. Start a new Claude Code session to use gnops-kb.\n'
else
    say "Claude Code not found. When it is installed, run:"
    echo "    claude mcp add --scope user --transport http gnops-kb $URL"
fi

cat <<EOF
  State:     curl -s localhost:$PORT/health   "search":"ready" = complete. After a restart it reads its index again first, a minute or
             so; answers in that time say that they are partial
  Logs:      $LOGS
EOF
if [ -n "$SERVICE" ]; then
    echo "  Upgrade:   sudo dnf upgrade $NAME, then $AGAIN"
else
    echo "  Upgrade:   re-run the install line"
    echo "  Remove:    docker rm -f $NAME; rm -rf $DIR; claude mcp remove gnops-kb -s user"
fi
