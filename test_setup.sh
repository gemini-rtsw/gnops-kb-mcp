#!/bin/bash
# deploy/gnops-kb-mcp-setup.in against stand-ins for docker, systemctl and curl: bash test_setup.sh (no network, no root, no token).
set -u
here="$(cd "$(dirname "$0")" && pwd)"; t="$(mktemp -d)"; mkdir "$t/bin"; trap 'rm -rf "$t"' EXIT
sed 's|@IMAGE@|img:new|' "$here/deploy/gnops-kb-mcp-setup.in" > "$t/setup"
cat > "$t/bin/docker" <<'D'
#!/bin/bash
echo "docker $*" >> "$T/calls"
case "$*" in
    "image inspect"*) [ -e "$T/pulled" ] ;;
    *--index) exit "$(cat "$T/index")" ;;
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
export T="$t" PATH="$t/bin:/usr/bin:/bin" KB_CONF="$t/conf" KB_DIR="$t/data" KB_STATE="$t/state"
conf() { printf 'MCP_PORT=8002\nNOTES_REMOTE=https://example.org/notes.git\nGITHUB_TOKEN=%s\nCORE_MODE=%s\n' "$1" "$2" > "$t/conf"; }
go() { : > "$t/calls"; echo "$1" > "$t/index"; out="$(bash "$t/setup" 2>&1)"; code=$?; }
no() { echo "FAILED: $1"; echo "$out"; cat "$t/calls"; exit 1; }
has() { case "$out" in *"$1"*) ;; *) no "$2: no \"$1\"" ;; esac; }
restarted() { grep -q 'systemctl restart' "$t/calls"; }

conf "" small; go 0;     [ $code = 1 ] && ! restarted || no "no token, no load"
conf tok small; go 0;    [ $code = 1 ] && ! restarted || no "no image, nothing changes"
has "docker pull img:new" "how to get the image"
touch "$t/pulled"
go 1;                    [ $code = 1 ] && ! restarted && [ ! -e "$t/state/image.env" ] || no "a first load that fails starts nothing"
has "No server was started" "first load"
go 0;                    [ $code = 0 ] && restarted && [ "$(cat "$t/state/image.env")" = IMAGE=img:new ] || no "complete: named and started"
has "Ready: search by meaning: multi-vector; categories: gn: 12 categories" "complete"
[ "$(grep -n -- --index "$t/calls" | cut -d: -f1)" -lt "$(grep -n restart "$t/calls" | cut -d: -f1)" ] || no "load first, start after"
touch "$t/active"; echo IMAGE=img:old > "$t/state/image.env"
for c in 1 3 137; do
    go $c;               [ $code = 1 ] && ! restarted && [ "$(cat "$t/state/image.env")" = IMAGE=img:old ] || no "an upgrade that fails ($c) changes nothing"
    has "still runs, unchanged" "upgrade"
done
conf tok full; go 1;     [ $code = 0 ] && restarted && ! grep -q -- --index "$t/calls" || no "the full core needs no load"
echo "all passed"
