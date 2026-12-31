#!/bin/bash
# install.sh against a stand-in for docker and curl: bash test_install.sh (no network, no Docker, no token).
set -u
here="$(cd "$(dirname "$0")" && pwd)"; t="$(mktemp -d)"; mkdir "$t/bin"; trap 'rm -rf "$t"' EXIT
cat > "$t/bin/docker" <<'D'
#!/bin/bash
echo "$*" >> "$T/calls"
case "$*" in
    *--index) echo "Step 1 of 4: the notes"; exit "$(cat "$T/index")" ;;
    *settings-category.env) echo KB_MULTI=on ;;
    "ps -q"*) cat "$T/old" ;;
esac
D
printf '#!/bin/bash\necho "{\\"ok\\":true,\\"search\\":\\"ready\\",\\"meaning\\":\\"multi-vector\\",\\"categories\\":\\"gn: 12 categories\\"}"\n' > "$t/bin/curl"
chmod +x "$t/bin/"*
export T="$t" PATH="$t/bin:/usr/bin:/bin" GNOPS_KB_DIR="$t/kb"
go() { : > "$t/calls"; echo "$1" > "$t/index"; printf '%s' "$2" > "$t/old"; out="$(GITHUB_TOKEN="${3:-}" bash "$here/install.sh" 2>&1 < /dev/null)"; code=$?; }
has() { case "$out" in *"$1"*) ;; *) echo "FAILED: $2: no \"$1\" in:"; echo "$out"; exit 1 ;; esac; }
started() { grep -q '^run -d' "$t/calls"; }
no() { echo "FAILED: $1"; echo "$out"; exit 1; }

go 1 "" tok;   [ $code = 1 ] && ! started || no "a first install that is not complete must not start"
has "No server was started" "first install"; grep -q '^GITHUB_TOKEN=tok$' "$t/kb/gnops-kb.env" || no "the token is kept"
go 0 "";       [ $code = 0 ] && started || no "the next run takes the kept token, and starts"
has "Ready: search by meaning: multi-vector; categories: gn: 12 categories" "complete"
[ "$(grep -n -- '--index' "$t/calls" | cut -d: -f1)" -lt "$(grep -n '^run -d' "$t/calls" | cut -d: -f1)" ] || no "load first, start after"
for c in 1 137; do
    go $c abc; [ $code = 1 ] && ! started && ! grep -q '^rm' "$t/calls" || no "an upgrade that fails ($c) leaves the old server alone"
    has "still running" "upgrade"
done
has "memory" "stopped for memory"
go 3 "";       [ $code = 1 ] && ! started && ! grep -q TOKEN "$t/kb/gnops-kb.env" && grep -q '^KB_MULTI=on' "$t/kb/gnops-kb.env" || no "a refused token goes, the settings stay"
echo "all passed"
