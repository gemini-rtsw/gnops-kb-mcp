#!/bin/bash
# gnops-kb one-line installer for a Mac or Linux machine with Docker.
#
#   curl -fsSL https://raw.githubusercontent.com/gemini-rtsw/gnops-kb-mcp/main/install.sh | bash
#
# Writes the settings to ~/.gnops-kb, starts the gnops-kb-mcp container (restarts with
# Docker), and registers it with Claude Code. Re-run it to upgrade: settings and the
# token are kept. For a shared server use the RPM instead (README, "Install").
#
# Needs: Docker running; a GitHub account with access to gemini-rtsw; two tokens:
#   - GHCR (classic token, read:packages), for `docker login ghcr.io`, to pull the image
#   - notes (fine-grained, owner gemini-rtsw, repo gnops-kb-notes only,
#     Contents + Pull requests read/write), asked for below and stored in the env file
#
# Overrides (environment): GNOPS_KB_IMAGE, GNOPS_KB_PORT (8002), GNOPS_KB_DIR (~/.gnops-kb),
# GNOPS_KB_NAME (container, gnops-kb-mcp), GITHUB_TOKEN (skips the prompt), CORE_MODE, and to try
# a branch: GNOPS_KB_IMAGE as built on this machine, NOTES_BRANCH.
# Written for bash 3.2 (macOS).
set -euo pipefail

IMAGE="${GNOPS_KB_IMAGE:-ghcr.io/gemini-rtsw/gnops-kb-mcp:latest}"
PORT="${GNOPS_KB_PORT:-8002}"
DIR="${GNOPS_KB_DIR:-$HOME/.gnops-kb}"
NAME="${GNOPS_KB_NAME:-gnops-kb-mcp}"
ENV_FILE="$DIR/gnops-kb.env"
URL="http://localhost:$PORT/mcp"

PLATFORM=(--platform linux/amd64)

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# 1. Docker
command -v docker >/dev/null || die "Docker is not installed (Mac: Docker Desktop, or Colima)."
docker info >/dev/null 2>&1 || die "Docker is not running, or this user can't use it. Start Docker and re-run."

# 2. Image (private on GHCR)
say "Pulling $IMAGE"
if [ -n "${GNOPS_KB_IMAGE:-}" ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
    say "Using the local image $IMAGE"       # built here, e.g. to try a branch
    PLATFORM=()
elif ! docker pull --platform linux/amd64 "$IMAGE" >/dev/null; then
    die "Could not pull $IMAGE. Log in to GHCR with a classic token that has read:packages:
       docker login ghcr.io
   then re-run this installer."
fi

# 3. Settings (kept across re-runs)
mkdir -p "$DIR/data"
chmod 700 "$DIR"
chmod 777 "$DIR/data"     # the container runs as nobody and keeps the notes checkout here
token=""
[ -f "$ENV_FILE" ] && token="$(sed -n 's/^GITHUB_TOKEN=//p' "$ENV_FILE")"
mode="${CORE_MODE:-}"        # small for a new install, else as it is in the file; see README
[ -z "$mode" ] && [ -f "$ENV_FILE" ] && mode="$(sed -n 's/^CORE_MODE=//p' "$ENV_FILE")"
keep=""                      # the search settings (KB_...) someone added to the file stay
if [ ! -f "$ENV_FILE" ] && [ "${mode:-small}" = small ]; then
    mode=small               # a new install starts with the search by category; its tested settings are in the image
    keep="$(docker run --rm ${PLATFORM[@]+"${PLATFORM[@]}"} "$IMAGE" cat settings-category.env | grep -E '^KB_[A-Z_]+=')" ||
        die "$IMAGE has no settings-category.env: it is older than this installer. Pull a newer one, or set CORE_MODE=full."
    say "New install: the search by category. It loads about 5 GB from GitHub once and keeps it in $DIR/data"
fi
mode="${mode:-full}"
[ -f "$ENV_FILE" ] && keep="$(grep -E '^KB_[A-Z_]+=' "$ENV_FILE" || true)"
[ -n "${GITHUB_TOKEN:-}" ] && token="$GITHUB_TOKEN"
if [ -z "$token" ]; then
    [ -r /dev/tty ] || die "No terminal to ask for the token; set GITHUB_TOKEN and re-run."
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
    [ -n "$token" ] || die "No token given."
fi
(
    umask 077
    cat > "$ENV_FILE" <<EOF
NOTES_REMOTE=https://github.com/gemini-rtsw/gnops-kb-notes.git
NOTES_BRANCH=${NOTES_BRANCH:-main}
GITHUB_TOKEN=$token
REFRESH_SECONDS=300
CORE_MODE=$mode
$keep
EOF
)
say "Settings in $ENV_FILE"

# The small core searches an index that a new version builds first, minutes with other sources in data/sources.
# Build it while the old container still answers.
if [ "$mode" = small ] && [ -d "$DIR/data/notes" ]; then
    say "Building the search index (the first time this can take a while)"
    docker run --rm ${PLATFORM[@]+"${PLATFORM[@]}"} --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
        --env-file "$ENV_FILE" -v "$DIR/data:/data" "$IMAGE" python server.py --index ||
        say "Not built ahead; the server builds it after the start and says in its answers what is missing"
fi

# 4. Container (replaced only now that the new image is here)
docker rm -f "$NAME" >/dev/null 2>&1 || true
say "Starting container $NAME on localhost:$PORT"
docker run -d --name "$NAME" --restart unless-stopped ${PLATFORM[@]+"${PLATFORM[@]}"} \
    -p "127.0.0.1:$PORT:8002" \
    --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    --env-file "$ENV_FILE" -v "$DIR/data:/data" \
    "$IMAGE" >/dev/null

ok=""
for _ in $(seq 1 60); do
    if curl -sf "http://localhost:$PORT/health" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
done
if [ -z "$ok" ]; then
    docker logs --tail 20 "$NAME" >&2 || true
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    rm -f "$ENV_FILE"
    die "The server did not come up (log above; a wrong, expired or unapproved token shows as
   a git clone error). Container and settings removed; re-run to enter the token again."
fi
say "Server up: $(curl -s "http://localhost:$PORT/health" | cut -c1-80)..."

# 5. Claude Code
if command -v claude >/dev/null; then
    if claude mcp get gnops-kb >/dev/null 2>&1; then
        say "Claude Code already has gnops-kb (check its URL is $URL with: claude mcp get gnops-kb)"
    else
        claude mcp add --scope user --transport http gnops-kb "$URL" && say "Added gnops-kb to Claude Code"
    fi
else
    say "Claude Code not found. When it is installed, run:"
    echo "    claude mcp add --scope user --transport http gnops-kb $URL"
fi

cat <<EOF

Done. Start a new Claude Code session to use gnops-kb.
  Ready?     curl -s localhost:$PORT/health   shows "search":"ready" when everything is loaded; until then answers say what is missing
  Logs:      docker logs $NAME
  Upgrade:   re-run the install line
  Remove:    docker rm -f $NAME; rm -rf $DIR; claude mcp remove gnops-kb -s user
EOF
