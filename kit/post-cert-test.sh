#!/bin/sh
# post-cert-test.sh -- exercise the layers run-tests.sh does not reach.
#
# run-tests.sh covers the runtime, the string/encoding surface and the corpus
# hash. It never makes opencode do any work: it never opens a database, writes a
# file, spawns a process, or paints a terminal. Those all share the runtime, but
# sharing a runtime is not the same as being tested.
#
# Everything here is offline and credential-free on purpose -- no API key, no
# network, no model call. The point is to prove the process works on this OS,
# not that you like the answers.
#
# Usage:
#     ./post-cert-test.sh [path-to-opencode]
#
# Default is ./opencode next to this script. Exit 0 if every check passed.

OC="${1:-./opencode}"
LOG="post-cert-$$.txt"

# `timeout` does not exist on 10.9, and the shipped binutils has no coreutils
# either. A watchdog subshell is the portable way to bound a child: it kills the
# whole process group and returns 124, so a hang is reported as a failure rather
# than stalling the run. Same technique run-tests.sh uses.
run() {
    desc="$1"; shift
    start=$(date +%s)
    ( "$@" > "$LOG.out" 2>&1 ) &
    child=$!
    waited=0
    while kill -0 "$child" 2>/dev/null; do
        sleep 1
        waited=$((waited + 1))
        if [ "$waited" -ge 45 ]; then
            kill -9 "$child" 2>/dev/null
            wait "$child" 2>/dev/null
            fail "$desc" "HANG after 45s"
            return 1
        fi
    done
    wait "$child" 2>/dev/null
    rc=$?
    took=$(( $(date +%s) - start ))
    if [ "$rc" -eq 0 ]; then
        pass "$desc" "exit 0 in ${took}s"
        return 0
    fi
    fail "$desc" "exit $rc after ${took}s -- $(head -c 200 "$LOG.out" | tr '\n' ' ')"
    return 1
}

pass() { printf '  ok    %-38s %s\n' "$1" "$2"; }
fail() { printf '  FAIL  %-38s %s\n' "$1" "$2"; FAILED=$((FAILED + 1)); }

FAILED=0

echo "=== POST-CERTIFICATION TEST ==="
echo "binary: $OC"
if [ ! -x "$OC" ]; then
    echo "not executable, or not there: $OC" >&2
    echo "pass the path explicitly:  ./post-cert-test.sh /path/to/opencode" >&2
    exit 2
fi
echo "arch (of this shell): $(arch 2>&1)"
echo "uname -m:             $(uname -m 2>&1)"
echo "file:                 $(file "$OC" 2>&1)"
echo "sw_vers:              $(sw_vers -productVersion 2>&1)"
echo ""

# Each of these is one layer the kit never entered. Keep them separate so a
# failure names the layer that broke instead of just "opencode failed".
echo "=== 1. the binary and its library load ==="
run "loads and reports version"        "$OC" --version
run "prints the command surface"       "$OC" --help
run "bundled ICU initialises"          "$OC" models

echo ""
echo "=== 2. filesystem: writes, reads, creates a directory ==="
WORK="post-cert-work-$$"
rm -rf "$WORK"
if mkdir -p "$WORK/nested" 2>/dev/null; then
    pass "mkdir -p" "created $WORK/nested"
else
    fail "mkdir -p" "could not create the work directory"
fi
# v2 removed the `completion` subcommand; the same output is the global flag.
if "$OC" --completions zsh > "$WORK/completion.zsh" 2>"$WORK/completion.err"; then
    BYTES=$(wc -c < "$WORK/completion.zsh" | tr -d ' ')
    if [ "$BYTES" -gt 100 ]; then
        pass "wrote a file via the CLI" "completion.zsh, $BYTES bytes"
    else
        fail "wrote a file via the CLI" "only $BYTES bytes"
    fi
else
    fail "wrote a file via the CLI" "non-zero exit"
fi
# Round-trip through the filesystem: if the write were truncated by a wrong
# length function, this is where it shows.
if grep -q "compdef" "$WORK/completion.zsh" 2>/dev/null; then
    pass "read the file back" "content is intact"
else
    fail "read the file back" "expected content not found in what was written"
fi

echo ""
echo "=== 3. sqlite (v2: no 'db' escape hatch; go through the API) ==="
# v2 removed the v1 `opencode db <sql>` command. The session store is still
# SQLite and the API reaches the very same handle the TUI uses: GET/POST
# /api/session are credential-free. tui-test.sh Part A separately proves the
# UPDATE ... RETURNING path that failed on the old system SQLite on 10.9.
run "opens the session database" "$OC" session list
sqlite_read() {
    "$OC" api --standalone GET /api/session > "$WORK/sessions.json" 2>"$WORK/sessions.err" &&
    grep -q '"data"' "$WORK/sessions.json"
}
if sqlite_read; then
    pass "sqlite answers a query" "$(wc -c < "$WORK/sessions.json" | tr -d ' ') bytes of JSON"
else
    fail "sqlite answers a query" "$(head -c 160 "$WORK/sessions.err" | tr '\n' ' ')"
fi
# A real write: POST creates a session row and returns its id. This replaces
# the v1 `db insert` + `db select` round trip, which no longer exists.
sqlite_write() {
    "$OC" api --standalone -d '{}' POST /api/session > "$WORK/created.json" 2>"$WORK/created.err" &&
    grep -q '"id"' "$WORK/created.json"
}
if sqlite_write; then
    pass "sqlite writes and reads back" "POST /api/session returned an id"
else
    fail "sqlite writes and reads back" "$(head -c 160 "$WORK/created.err" | tr '\n' ' ')"
fi

echo ""
echo "=== 4. JSON round-trip through the session store ==="
# v2 moved `export` under `session` and requires a session id without a tty.
# Reuse the row created in section 3, so this is a true store -> JSON round trip.
SID="$(sed -n 's/.*"id":"\([^"]*\)".*/\1/p' "$WORK/created.json" | head -1)"
if [ -n "$SID" ] && "$OC" session export "$SID" > "$WORK/export.json" 2>"$WORK/export.err"; then
    if grep -q "$SID" "$WORK/export.json"; then
        pass "exports session data as JSON" "session export echoed $SID"
    else
        fail "exports session data as JSON" "no session id in exported JSON"
    fi
else
    fail "exports session data as JSON" "$(head -c 160 "$WORK/export.err" | tr '\n' ' ')"
fi

echo ""
echo "=== 5. spawn (patch 28: posix_spawn_file_actions_addchdir_np is 10.15+) ==="
# No subcommand spawns a child with a working directory, so this cannot be
# forced from the CLI. It is called out rather than tested: see the note printed
# at the end. What is checked here is that the runtime can find and exec
# anything at all.
if command -v /bin/echo >/dev/null 2>&1; then
    pass "can locate /bin/echo" "spawn prerequisites present"
else
    fail "can locate /bin/echo" "not found"
fi

echo ""
echo "=== 5b. TUI native payloads (libopentui.dylib, watcher.node) ==="
# The TUI is the one surface no script here can drive, because it only draws on
# a tty. But it is also the surface that could not start AT ALL on 10.9: the
# two native payloads it needs are embedded in this binary as bunfs assets
# straight from npm, and both carried a load-command floor above 10.9 --
# libopentui.dylib minos 13.0 (an unpinned Zig target upstream) and
# watcher.node minos 10.15. dyld refuses to load either, and the TUI aborts.
# Patches 34/35/36 rebuild or retag them. The audit of every embedded payload
# is the build host's gate in build-bisect-kit.sh, not something a stock Mavericks
# box can run.
#
# v2 removed `debug file read`. `debug config` is the cheapest credential-free
# command that still builds the config/location layer. The FileWatcher itself is
# exercised by tui-test.sh Part B (a real TUI through a pty), which is the
# authoritative native-payload test and is run immediately after this script.
if "$OC" debug config > "$WORK/watch.out" 2>&1; then
    pass "config/location layer loads (v2: debug config)" "debug config ran clean"
else
    fail "config/location layer loads (v2: debug config)" "$(head -c 160 "$WORK/watch.out" | tr '\n' ' ')"
fi
# filesystem/watcher.ts logs "watcher backend" only AFTER the native binding
# loads; the failure path returns a no-op service silently. So the line being
# present is real evidence that it loaded. Its absence is NOT proof that it did
# not: the service may simply not have been constructed on this code path, and
# either way the failure mode is a caught dlopen error -- a TUI that runs with
# file watching disabled, not one that crashes. Reported, not gated, for that
# reason.
if grep -q "watcher backend" "$WORK/watch.out" 2>/dev/null; then
    pass "parcel watcher native binding" "announced 'watcher backend' -> it loaded"
else
    printf '  note  %-38s %s\n' "parcel watcher native binding" "no 'watcher backend' line: not constructed here, or refused by dyld"
fi
# The libopentui dylib has no CLI path at all -- only the TUI's renderer reaches
# it. There is nothing to assert here beyond the payload audit the build host
# already performed, so this is stated rather than pretended at.
printf '  note  %-38s %s\n' "libopentui dylib" "TUI-renderer only; no CLI path reaches it"

echo ""
echo "=== 6. what this script cannot test ==="
cat <<'EOF'
  * The TUI. It only draws when stdout is a tty, so no script here can exercise
    it -- it needs a human in front of the machine. This is still the largest
    gap in the certification, though a much smaller one than it was: the two
    native payloads that used to make it abort before it drew anything have
    been rebuilt/retagged and audited (section 5b, plus the build host's
    embedded-payload gate). One command closes it:

        ./opencode

    in a real Terminal window. You are looking for the box-drawing banner, the
    prompt line, and no "Illegal instruction".

    If it starts but does not notice files changing on disk, that is the parcel
    watcher: patch 36 relaxed its deployment tag rather than rebuilding it, and
    its failure mode is a silently disabled watcher rather than a crash. Say so
    in the results; do not record it as passing.

  * Spawn with a working directory (patch 28). opencode only calls it when a
    session shells out, which needs a model and a tool call. To check the
    underlying mechanism without a model, run this by hand in Terminal:

        opencode run "run: pwd"

    A model is required for that one, so it is not in this script.

  * A real session. Everything above is bookkeeping: schema, config, files.
    The runtime work happens once a model is answering, and that needs
    credentials.
EOF

echo ""
echo "=== RESULT ==="
rm -rf "$WORK" "$LOG" "$LOG.out"
if [ "$FAILED" -eq 0 ]; then
    echo "all scripted checks passed"
    echo ""
    echo "Still to do by hand: open ./opencode in a real Terminal window."
    exit 0
fi
echo "$FAILED check(s) failed -- the lines above name the layer"
exit 1
