#!/bin/bash
# install.sh as a personal install and as a shared server, the same cases for both, against stand-ins for docker, systemctl
# and curl: bash test_install.sh (no network, no Docker, no root, no token).
set -u
here="$(cd "$(dirname "$0")" && pwd)"; t="$(mktemp -d)"; mkdir "$t/bin"; trap 'rm -rf "$t"' EXIT
cat > "$t/bin/docker" <<'D'
#!/bin/bash
echo "docker $*" >> "$T/calls"
case "$*" in
    "image inspect"*) [ -e "$T/pulled" ] ;;
    pull*) exit 1 ;;
    *--index) echo "Step 1 of 4: the notes"; exit "$(cat "$T/index")" ;;
    *settings-category.env) cat "$HERE/src/settings-category.env" ;;
    "ps -q"*) [ ! -e "$T/active" ] || echo abc ;;
esac
D
cat > "$t/bin/systemctl" <<'D'
#!/bin/bash
[ "$1" = is-active ] && exec test -e "$T/active"
echo "systemctl $*" >> "$T/calls"
D
printf '#!/bin/bash\necho 0\n' > "$t/bin/id"
printf '#!/bin/bash\nexit 1\n' > "$t/bin/runuser"
printf '#!/bin/bash\necho "{\\"search\\":\\"ready\\",\\"meaning\\":\\"multi-vector\\",\\"categories\\":\\"gn: 12 categories\\"}"\n' > "$t/bin/curl"
chmod +x "$t/bin/"*
export T="$t" HERE="$here" PATH="$t/bin:/usr/bin:/bin" GNOPS_KB_IMAGE=img:new GNOPS_KB_DIR="$t/kb" KB_CONF="$t/conf" KB_DIR="$t/data" KB_STATE="$t/state"
unset GITHUB_TOKEN CORE_MODE NOTES_BRANCH
no() { echo "FAILED ($kind): $1"; echo "$out"; cat "$t/calls"; exit 1; }
has() { case "$out" in *"$1"*) ;; *) no "$2: no \"$1\"" ;; esac; }
started() { grep -q '^docker run -d\|^systemctl restart' "$t/calls"; }
value() { sed -n "s/^$1=//p" "$file"; }
go() { : > "$t/calls"; echo "$1" > "$t/index"; out="$(setsid bash "$here/install.sh" 2>&1 < /dev/null)"; code=$?; }        # no terminal
typed() {     # at a terminal, with this typed when it asks
    : > "$t/calls"; echo "$1" > "$t/index"
    out="$(python3 - "$2" "$here/install.sh" <<'P'
import os, pty, sys, time
pid, fd = pty.fork()
if not pid:
    os.execvp("bash", ["bash", sys.argv[2]])
got, sent = b"", False
while True:
    try:
        part = os.read(fd, 4096)
    except OSError:
        break
    if not part:
        break
    got += part
    if b"press Enter" in got and not sent:
        time.sleep(0.5)               # the input is hidden from just after the question
        os.write(fd, sys.argv[1].encode() + b"\n")
        sent = True
print(got.decode())
sys.exit(os.WEXITSTATUS(os.waitpid(pid, 0)[1]))
P
)"; code=$?; }

for kind in personal service; do
    rm -f "$t/active"
    if [ $kind = service ]; then export GNOPS_KB_SERVICE=1; file="$t/conf"; cp "$here/deploy/gnops-kb-mcp.sysconfig" "$file"; chmod 600 "$file"
    else export GNOPS_KB_SERVICE=; file="$t/kb/gnops-kb.env"; fi
    rm -f "$t/pulled"
    go 0;                   [ $code = 1 ] && ! started || no "no image, nothing starts"
    has "docker login ghcr.io" "how to log in"
    touch "$t/pulled"
    go 0;                   [ $code = 1 ] && ! started || no "no token and no terminal"
    has "no terminal to ask" "no terminal"
    typed 1 tok-1;          [ $code = 1 ] && ! started && [ "$(value GITHUB_TOKEN)" = tok-1 ] || no "asks; a first load that fails starts nothing and keeps the token"
    has "Only select repositories -> gnops-kb-notes" "which token"
    case "$out" in *tok-1*) no "the token is shown" ;; esac
    has "No server was started" "first install"
    [ ! -e "$t/state/image.env" ] || no "nothing loaded, nothing named"
    go 0;                   [ $code = 0 ] && started || no "the next run doesn't ask, and starts"
    has "Ready: search by meaning: multi-vector; categories: gn: 12 categories" "complete"
    [ "$(grep -n -- '--index' "$t/calls" | cut -d: -f1)" -lt "$(grep -n '^docker run -d\|^systemctl restart' "$t/calls" | cut -d: -f1)" ] || no "load first, start after"
    [ "$(stat -c %a "$file")" = 600 ] || no "only its owner reads the settings"
    [ "$(value CORE_MODE)" = small ] || no "a new install gets the small core"
    grep -E '^KB_[A-Z_]+=' "$here/src/settings-category.env" | while read -r line; do grep -qxF "$line" "$file" || exit 1; done || no "and the search by category"
    touch "$t/active"
    sed -i 's/^KB_BUCKETS=.*/KB_BUCKETS=5/' "$file"; echo MINE=1 >> "$file"
    for c in 1 137; do
        go $c;              [ $code = 1 ] && ! started && ! grep -q '^docker rm -f gnops-kb-mcp$' "$t/calls" || no "an upgrade that fails ($c) leaves the old server alone"
        has "still running, unchanged" "upgrade"
    done
    has "memory" "stopped for memory"
    go 3;                   [ $code = 1 ] && ! started && [ -z "$(value GITHUB_TOKEN)" ] || no "a refused token goes"
    typed 0 tok-2;          [ $code = 0 ] && started && [ "$(value GITHUB_TOKEN)" = tok-2 ] || no "and the next run asks for a new one"
    [ "$(value KB_BUCKETS)" = 5 ] && [ "$(value MINE)" = 1 ] || no "the settings of an install stay"
    sed -i 's/^CORE_MODE=.*/CORE_MODE=full/' "$file"
    go 1;                   [ $code = 0 ] && started && ! grep -q -- --index "$t/calls" && [ "$(value CORE_MODE)" = full ] || no "the full core stays, and needs no load"
done
[ "$(cat "$t/state/image.env")" = IMAGE=img:new ] || no "the service is told what to start"
grep -v '^KB_BUCKETS=\|^MINE=\|^CORE_MODE=\|^GITHUB_TOKEN=' "$t/conf" | diff - <(grep -v '^KB_BUCKETS=\|^CORE_MODE=\|^GITHUB_TOKEN=' "$here/deploy/gnops-kb-mcp.sysconfig") || no "the rest of the server's file is untouched"
echo "all passed"
