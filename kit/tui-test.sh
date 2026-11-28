#!/bin/sh
# tui-test.sh -- two independent checks of the surfaces that failed on 10.9.
#
#   PART A  the server's /api/fs/list endpoint, i.e. the exact request that
#           returned 500 on the target before the SQLite fix. This part needs
#           only curl (shipped with macOS), so it runs even on a bare Mavericks box.
#   PART B  the TUI through a real pty, if this machine can run the harness.
#
# The TUI is the one surface the rest of the kit never enters, and it is the
# surface that used to abort before drawing anything: opencode embeds
# @opentui/core's libopentui.dylib as a bunfs asset, and the npm build of it
# carries LC_BUILD_VERSION minos 13.0, which dyld refuses on 10.9. Patches
# 34/35/36 rebuild or retag those payloads. Part B is what actually looks at the
# result: it allocates a pty, plays the terminal, waits for the banner to be
# painted, and renders the screen a user would see.
#
# Exit codes are deliberately three-valued, because collapsing "could not test"
# into "passed" is the exact failure mode this whole port is about:
#
#     0   both parts that could run passed
#     1   a real failure (including a 500 on /api/fs/list)
#     77  SKIPPED: no python3 on this machine -- Part A still ran
#     2   SKIPPED: the harness or the binary is missing
#
# 77 is the autoconf convention for "skipped" and is not 0 on purpose. macOS
# does not ship python3 and a bare Mavericks box without Xcode command line tools
# will not have it, so a missing interpreter is expected, not a defect -- but it
# does mean the TUI went untested, and whoever reads the results has to be able
# to see that.
#
# Usage:
#     ./tui-test.sh [path-to-opencode]
#     ./tui-test.sh --api-only [path-to-opencode]   # Part A only; for build gates
#
# --api-only exists so the kit builder can gate Part A with both a positive and
# a negative control without depending on a pty being available to a build job.
API_ONLY=0
if [ "${1:-}" = "--api-only" ]; then
    API_ONLY=1
    shift
fi

OC="${1:-./opencode}"
HERE="$(dirname "$0")"
# The kit ships tui-pty-test.py next to this script, but operators often copy
# just the .sh files and the binary into a bin/ folder on the target. Search the
# obvious layouts before declaring the renderer untested: the harness must be
# found when it IS present, while a genuinely missing one must still be a SKIP
# (exit 2) and never a pass.
HARNESS=""
for c in \
    "$HERE/tui-pty-test.py" \
    "$HERE/../tui-pty-test.py" \
    "$HERE/../kit/tui-pty-test.py" \
    "./tui-pty-test.py"; do
    if [ -f "$c" ]; then HARNESS="$c"; break; fi
done

if [ ! -x "$OC" ]; then
    echo "not executable, or not there: $OC" >&2
    echo "pass the path explicitly:  ./tui-test.sh /path/to/opencode" >&2
    exit 2
fi

# ─────────────────────────────────────────────────────────────────────────────
# PART A -- the 500 this build was rebuilt to fix.
#
# On the target the TUI's own ServerProcess called Project.activate, which runs
# UPDATE ... RETURNING. The system SQLite on 10.9 predates 3.35 (RETURNING
# needs 3.35), so GET /api/fs/list returned 500 with `near "returning": syntax error`. The
# fixed binary selects an embedded SQLite 3.53.4 at startup; this request is the
# proof that it actually did so, rather than just painting a banner.
# ─────────────────────────────────────────────────────────────────────────────
echo "=== A. /api/fs/list (the target's 500) ==="
if ! command -v curl >/dev/null 2>&1; then
    echo "FAIL: curl is required to test /api/fs/list and is not on PATH" >&2
    exit 1
fi
OC="$(cd "$(dirname "$OC")" && pwd)/$(basename "$OC")"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/opencode-fslist.XXXXXX")"
mkdir -p "$WORK/project"
printf 'opencode mavericks fs-list probe\n' > "$WORK/project/probe.txt"
SERVER_PID=""
cleanup() {
    [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null
    rm -rf "$WORK"
}
trap cleanup EXIT HUP INT TERM

# Port 0 lets the OS pick a free port; the server prints the chosen URL and a
# freshly generated password on stdout. Parse both instead of hard-coding.
(cd "$WORK/project" && "$OC" serve --hostname 127.0.0.1 --port 0) >"$WORK/serve.out" 2>"$WORK/serve.err" &
SERVER_PID=$!

URL=""
PW=""
i=0
while [ $i -lt 40 ]; do
    URL="$(sed -n 's/^server listening on \(http:\/\/[^ ]*\).*/\1/p' "$WORK/serve.out" | head -1)"
    PW="$(sed -n 's/^server password //p' "$WORK/serve.out" | head -1)"
    [ -n "$URL" ] && [ -n "$PW" ] && break
    kill -0 "$SERVER_PID" 2>/dev/null || break
    sleep 0.5
    i=$((i + 1))
done

if [ -z "$URL" ] || [ -z "$PW" ]; then
    echo "FAIL: server did not print a listening URL and password" >&2
    sed 's/^/    /' "$WORK/serve.out" | head -20 >&2
    sed 's/^/    /' "$WORK/serve.err" | head -20 >&2
    exit 1
fi

CODE="$(curl -s -u "opencode:$PW" -o "$WORK/list.json" -w '%{http_code}' \
    --get --data-urlencode "location[directory]=$WORK/project" \
    "$URL/api/fs/list")"
echo "  GET /api/fs/list -> HTTP $CODE"

if [ "$CODE" != "200" ]; then
    echo "FAIL: expected HTTP 200, got $CODE -- the SQLite/RETURNING 500 is not fixed" >&2
    head -c 500 "$WORK/list.json" >&2
    echo >&2
    grep -i 'sqlite\|returning\|500' "$WORK/serve.err" | head -10 >&2
    exit 1
fi
if ! grep -q '"data"' "$WORK/list.json"; then
    echo "FAIL: HTTP 200 but no data array in the response" >&2
    head -c 500 "$WORK/list.json" >&2
    echo >&2
    exit 1
fi
if grep -qiE 'SQLiteError|near "?returning"?|syntax error' "$WORK/serve.err"; then
    echo "FAIL: server logged a SQLite/RETURNING error despite HTTP 200" >&2
    grep -iE 'SQLiteError|returning|syntax error' "$WORK/serve.err" | head -10 >&2
    exit 1
fi
echo "  OK: 200 with a data array, no SQLite error -- embedded SQLite is in use"
kill "$SERVER_PID" 2>/dev/null
wait "$SERVER_PID" 2>/dev/null || true
SERVER_PID=""
echo ""

if [ "$API_ONLY" -eq 1 ]; then
    echo "OK: --api-only: /api/fs/list answered 200 with embedded SQLite"
    exit 0
fi

# ─────────────────────────────────────────────────────────────────────────────
# PART B -- the renderer, through a pty.
# ─────────────────────────────────────────────────────────────────────────────
echo "=== B. TUI frame through a pty ==="
if [ -z "$HARNESS" ]; then
    # Embedded fallback. Operators routinely copy only the .sh files and the
    # binary into a bin/ folder, leaving the pty harness behind on the build
    # host. That must not turn the renderer into an untested surface. This blob
    # is byte-identical to selftest/tui-pty-test.py (a kit-builder gate checks
    # that), so the fallback runs the very same audited instrument.
    HARNESS="$WORK/tui-pty-test.py"
    cat > "$HARNESS" <<'__OPENCODE_PTY_HARNESS__'
#!/usr/bin/env python3
"""
tui-pty-test.py -- drive the opencode TUI through a real pseudo-terminal.

The TUI only exercises its terminal/JS path when stdout is a tty, so a plain
subprocess capture is not a valid test: it takes a different code path entirely.
This allocates a pty, runs opencode, waits for it to paint its banner, types a
request, reads back what was rendered, and optionally runs a second binary
(say, a forced-scalar build) and compares the two renderings.

Two details matter for the result to mean anything:

  * The harness has to play the terminal. A TUI that only ever sees a dumb pipe
    blocks forever waiting for replies to DECRQM / XTGETTCAP / cursor-position,
    so `respond()` answers every probe it sees.

  * It has to wait for a sentinel, not for a fixed delay. The first paint is
    timed (JIT warmup, config load, session creation), so a sleep-based harness
    compares "how far did each build get in N seconds" rather than "what do the
    two builds render". `drive()` blocks until the ASCII banner appears.

Usage:
    python3 tui-pty-test.py <opencode-binary> [--compare <other-binary>]
                                      [--compare-env KEY=VALUE]
                                      [--prompt <text>] [--timeout <sec>]

--compare-env applies KEY=VALUE to the second run only, so one binary can be
compared against itself under a different simdutf dispatch. That is how the
TUI is checked against the code a pre-SSE4.2 CPU runs:

    python3 tui-pty-test.py ./opencode --compare ./opencode \\
            --compare-env SIMDUTF_FORCE_IMPLEMENTATION=fallback
"""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time

# The banner is block-drawing characters, emitted only once the real frame is up.
SENTINEL = "█▀▀█"

# Volatile per-run tokens, normalized before any comparison. These are all
# random per launch by design, so they cannot indicate a build difference and
# would otherwise make every comparison fail:
#   * the session id, and the creation timestamp
#   * the version string, which is derived from a build timestamp
#   * the rotating placeholder prompt and the rotating "tip" line
#   * the update-available notice, which depends on a registry check that races
NOISE = (
    (re.compile(r"Ask anything…\s*\"[^\"]*\""), "Ask anything… <PLACEHOLDER>"),
    (re.compile(r"●\s*Tip\s+.*"), "● Tip <TIP>"),
    (re.compile(r"Update Available"), "<UPDATE_NOTICE>"),
    (re.compile(r"A new release v[^\s]+ is available[^\n]*"), "<UPDATE_TEXT>"),
    (re.compile(r"ses_[A-Za-z0-9]+"), "ses_<ID>"),
    (re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.]+Z"), "<TS>"),
    (re.compile(r"\b\d+\.\d+\.\d+[-\w]*\b"), "<VER>"),
    (re.compile(r"\b[0-9a-f]{16,}\b"), "<HASH>"),
)


def normalize(text):
    for pat, rep in NOISE:
        text = pat.sub(rep, text)
    return text


class Screen:
    """A minimal VT screen: enough of the protocol for a full-screen TUI.

    Stripping escapes is not enough to compare two renders. A TUI repaints by
    moving the cursor to absolute positions and overwriting, so the byte stream
    interleaves fragments of many lines and a naive "strip the escapes and split
    on newlines" pass produces one enormous line that says nothing about what was
    drawn. This models the cursor and the three operations the TUI actually uses
    (absolute positioning, erase-display, erase-line, plus printable text), so
    what comes out is the screen a user would actually see.

    Deliberately self-contained rather than pulling in a terminal-emulation
    package: the deliverable has to run on the Mavericks machine, where installing
    Python packages is not something to assume.
    """

    def __init__(self, rows=40, cols=120):
        self.rows, self.cols = rows, cols
        self.grid = [[" "] * cols for _ in range(rows)]
        self.cy = self.cx = 0

    def _put(self, ch):
        if self.cy >= self.rows or self.cx >= self.cols:
            return
        self.grid[self.cy][self.cx] = ch
        self.cx += 1
        if self.cx >= self.cols:
            self.cx = self.cols - 1

    def erase_display(self, mode):
        if mode in (2, 3):
            self.grid = [[" "] * self.cols for _ in range(self.rows)]
        elif mode == 0:
            for x in range(self.cx, self.cols):
                self.grid[self.cy][x] = " "
            for y in range(self.cy + 1, self.rows):
                self.grid[y] = [" "] * self.cols
        elif mode == 1:
            for y in range(0, self.cy):
                self.grid[y] = [" "] * self.cols
            for x in range(0, self.cx + 1):
                self.grid[self.cy][x] = " "

    def erase_line(self, mode):
        if mode == 0:
            rng = range(self.cx, self.cols)
        elif mode == 1:
            rng = range(0, self.cx + 1)
        else:
            rng = range(0, self.cols)
        for x in rng:
            self.grid[self.cy][x] = " "

    def lines(self):
        return [l.rstrip() for l in ("".join(r) for r in self.grid) if l.strip()]

    def feed(self, text):
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                m = re.match(r"\x1b\[([0-9;?]*)([A-Za-z])", text[i:])
                if m:
                    self._csi(m.group(1), m.group(2))
                    i += m.end()
                    continue
                m = re.match(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", text[i:])
                if m:                       # OSC — no effect on the screen
                    i += m.end()
                    continue
                m = re.match(r"\x1bP[^\x1b]*\x1b\\", text[i:])
                if m:                       # DCS (XTGETTCAP) — likewise
                    i += m.end()
                    continue
                m = re.match(r"\x1b_[^\x1b]*\x1b\\", text[i:])
                if m:                       # APC
                    i += m.end()
                    continue
                m = re.match(r"\x1b[()][B0]", text[i:])
                if m:                       # charset selection
                    i += m.end()
                    continue
                i += 1
                continue
            if ch == "\r":
                self.cx = 0
            elif ch == "\n":
                self.cy = min(self.cy + 1, self.rows - 1)
            elif ch == "\b":
                self.cx = max(0, self.cx - 1)
            elif ch == "\t":
                self.cx = min(self.cols - 1, (self.cx // 8 + 1) * 8)
            elif ch >= " ":
                self._put(ch)
            i += 1

    def _csi(self, params, final):
        priv = params.startswith("?")
        nums = [int(p) if p.isdigit() else 0
                for p in (params.lstrip("?<>=").split(";") if params.lstrip("?<>=") else [])]
        a = nums[0] if nums else 0
        if final == "H" or final == "f":          # cursor position
            r = (nums[0] if len(nums) > 0 and nums[0] else 1) - 1
            c = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            self.cy = max(0, min(self.rows - 1, r))
            self.cx = max(0, min(self.cols - 1, c))
        elif final == "A":
            self.cy = max(0, self.cy - max(1, a))
        elif final == "B":
            self.cy = min(self.rows - 1, self.cy + max(1, a))
        elif final == "C":
            self.cx = min(self.cols - 1, self.cx + max(1, a))
        elif final == "D":
            self.cx = max(0, self.cx - max(1, a))
        elif final == "G":
            self.cx = max(0, min(self.cols - 1, (a or 1) - 1))
        elif final == "d":
            self.cy = max(0, min(self.rows - 1, (a or 1) - 1))
        elif final == "J":
            self.erase_display(a)
        elif final == "K":
            self.erase_line(a)
        elif final == "L":                        # insert lines
            for _ in range(max(1, a)):
                self.grid.insert(self.cy, [" "] * self.cols)
                del self.grid[-1]
        elif final == "M":                        # delete lines
            for _ in range(max(1, a)):
                del self.grid[self.cy]
                self.grid.append([" "] * self.cols)
        elif final == "X":                        # erase chars
            for x in range(self.cx, min(self.cols, self.cx + max(1, a))):
                self.grid[self.cy][x] = " "
        elif final in ("h", "l") and priv:
            pass                                  # modes: nothing to model
        elif final == "m":
            pass                                  # SGR: colours, no layout


def render(raw, rows=40, cols=120):
    """The screen a user would see for this byte stream."""
    scr = Screen(rows, cols)
    scr.feed(raw.decode("utf-8", "replace"))
    return scr.lines()


def visible_lines(raw):
    """Rendered screen content, ANSI and layout applied.

    Lines that carry no render information (escape-sequence residue echoed back
    by the pty) are dropped so they cannot masquerade as content.
    """
    out = []
    for l in render(raw):
        if re.search(r"[A-Za-z0-9█▀▄▌▐░▒▓/]", l):
            out.append(l)
    return out


def respond(chunk):
    """Answer the terminal capability queries a TUI probes for on startup.

    Every reply below is a legal "not supported" / "reset" answer, which is
    exactly what a plain VT100 would give.
    """
    replies = []
    for n in re.findall(rb"\x1b\[\?(\d+)\$p", chunk):        # DECRQM
        replies.append(b"\x1b[?%s;2$y" % n)
    for _ in re.findall(rb"\x1bP\+q[0-9a-fA-F]+\x1b\\", chunk):  # XTGETTCAP
        replies.append(b"\x1bP0+r\x1b\\")
    for _ in re.findall(rb"\x1b\[>\d+q", chunk):             # XTVERSION
        replies.append(b"\x1bP>|pty-harness\x1b\\")
    for _ in re.findall(rb"\x1b\[(?:0)?c", chunk):           # Primary DA
        replies.append(b"\x1b[?1;2c")
    for _ in re.findall(rb"\x1b\[6n", chunk):                # cursor position
        replies.append(b"\x1b[1;1R")
    return replies


def drive(binary, prompt, timeout=120.0, settle=4.0, extra_env=None):
    """Run `binary` in a pty and return (raw_output, n_probes_answered).

    Blocks until the banner sentinel appears (or `timeout` elapses), then sends
    `prompt`, then quits. The first-frame bytes are returned separately by the
    caller via the `first` element.
    """
    env = dict(os.environ)
    env.update({
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LINES": "40", "COLUMNS": "120",
        "CI": "",
        "BUN_DEBUG_QUIET_LOGS": "1",
        # The update check is a network round-trip whose result races the first
        # paint: on some runs the "Update Available" modal lands before the
        # banner, on others after. That is a real difference in arrival order,
        # not a difference between builds, and it makes the render comparison
        # flaky. Suppress it so the frame is deterministic.
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
    })
    env.pop("NO_COLOR", None)
    # Extra variables for this run only. This exists so the same binary can be
    # compared against itself under a different simdutf dispatch:
    # SIMDUTF_FORCE_IMPLEMENTATION=fallback makes an SSE4.2 host run the exact
    # scalar kernel a pre-SSE4.2 CPU selects, which is the only way to test the
    # target CPU's code path for the real application without the target CPU.
    env.update(extra_env or {})

    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execve(binary, [binary], env)
        finally:
            os._exit(127)

    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

    out = bytearray()
    answered = set()
    deadline = time.time() + timeout
    saw_banner_at = None

    def pump(until, stop_on_banner=False):
        nonlocal saw_banner_at
        while time.time() < until:
            r, _, _ = select.select([fd], [], [], 0.15)
            if fd not in r:
                continue
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return False
            if not chunk:
                return False
            out.extend(chunk)
            for rep in respond(chunk):
                if rep not in answered:
                    answered.add(rep)
                    try:
                        os.write(fd, rep)
                    except OSError:
                        pass
            if stop_on_banner and saw_banner_at is None:
                if SENTINEL in bytes(out).decode("utf-8", "replace"):
                    saw_banner_at = time.time()
                    return True
        return True

    # Phase 1: wait for the first real frame (sentinel, not a sleep).
    pump(deadline, stop_on_banner=True)
    if saw_banner_at is None:
        pass  # fall through; the caller reports the missing banner
    else:
        # Let the rest of the first frame land.
        pump(min(saw_banner_at + 1.5, deadline))
        # Then wait for startup to finish, so the frame we compare is a fully
        # painted screen rather than a repaint in progress. Bounded: if the
        # status never goes away we capture anyway and let the comparison speak.
        startup_deadline = min(saw_banner_at + 20.0, deadline)
        while time.time() < startup_deadline:
            if not any(STARTUP_BUSY.search(l) for l in visible_lines(bytes(out))):
                break
            pump(min(time.time() + 0.25, deadline))
        # One more beat so the final repaint of the settled screen is in.
        pump(min(time.time() + 0.5, deadline))
    first = bytes(out)

    # Phase 2: submit the prompt.
    try:
        os.write(fd, prompt.encode() + b"\r")
    except OSError:
        pass
    pump(min(time.time() + settle, deadline))

    # Phase 3: quit cleanly.
    for sig in (b"\x03", b"\x03"):
        try:
            os.write(fd, sig)
        except OSError:
            break
        pump(time.time() + 0.8)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    for _ in range(20):
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            break
        if done:
            break
        time.sleep(0.1)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        os.close(fd)
    except OSError:
        pass
    return first, bytes(out), len(answered), saw_banner_at is not None


# The banner appears while opencode is still starting up, and the startup status
# is drawn on the SAME line as the working directory. A frame captured then is a
# screen mid-repaint: one run shows "~/…/opencode ⠋ Finishing startup…" while the
# next, a moment later, shows the full path with the status gone. That is a
# repaint race, not a difference between builds, and comparing it produced
# roughly one spurious failure in six runs. So the captured frame is taken once
# startup has actually finished -- detected by this text disappearing -- instead
# of a fixed delay after the banner. Same reason the harness waits for the
# banner rather than sleeping: a state transition, not a duration.
STARTUP_BUSY = re.compile(r"Finishing startup")


def summarize(raw, name):
    lines = visible_lines(raw)
    return {
        "name": name,
        "bytes": len(raw),
        "lines": [normalize(l) for l in lines],
    }


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    binary = os.path.abspath(argv[0])
    compare = None
    if "--compare" in argv:
        compare = os.path.abspath(argv[argv.index("--compare") + 1])
    prompt = argv[argv.index("--prompt") + 1] if "--prompt" in argv else "list files"
    timeout = float(argv[argv.index("--timeout") + 1]) if "--timeout" in argv else 120.0
    # --compare-env K=V applies K=V to the SECOND run only, so one binary can be
    # compared against itself under a different simdutf dispatch:
    #   --compare-env SIMDUTF_FORCE_IMPLEMENTATION=fallback
    # Inert when --compare is omitted.
    compare_env = {}
    if "--compare-env" in argv:
        spec = argv[argv.index("--compare-env") + 1]
        if "=" not in spec:
            print(f"--compare-env wants KEY=VALUE, got: {spec}")
            return 2
        k, v = spec.split("=", 1)
        compare_env[k] = v

    for b in (binary, compare):
        if b and not os.path.exists(b):
            print(f"no such binary: {b}")
            return 2

    print(f"binary  : {binary}")
    first, full, nrep, banner = drive(binary, prompt, timeout)
    s = summarize(first, os.path.basename(binary))
    print(f"answered: {nrep} terminal capability queries")
    print(f"banner  : {'rendered' if banner else 'MISSING'}")
    print(f"first frame: {s['bytes']} bytes, {len(s['lines'])} visible lines")
    for line in s["lines"][:20]:
        print("   |", line[:150])

    if not banner or len(s["lines"]) < 4:
        print("FAIL: the TUI did not render a complete first frame")
        return 1
    print("OK: TUI rendered a complete frame through a pty")

    if not compare:
        return 0

    print(f"\ncompare : {compare}" + (f"  [{' '.join(f'{k}={v}' for k, v in compare_env.items())}]"
                                    if compare_env else ""))
    cfirst, cfull, crep, cbanner = drive(compare, prompt, timeout,
                                         extra_env=compare_env)
    c = summarize(cfirst, os.path.basename(compare))
    print(f"answered: {crep} terminal capability queries")
    print(f"banner  : {'rendered' if cbanner else 'MISSING'}")
    print(f"first frame: {c['bytes']} bytes, {len(c['lines'])} visible lines")

    if not cbanner:
        print("FAIL: the comparison build did not render a frame")
        return 1

    if s["lines"] == c["lines"]:
        print("OK: both builds render identical visible text")
    else:
        print("FAIL: the two builds render different text")
        for a, b in zip(s["lines"], c["lines"]):
            if a != b:
                print("   A |", a[:150])
                print("   B |", b[:150])
        if len(s["lines"]) != len(c["lines"]):
            print(f"   line counts differ: {len(s['lines'])} vs {len(c['lines'])}")
        return 1
    print("OK: no SIGILL, no truncated frame, same rendering on the scalar path")
    return 0


if __name__ == "__main__":
    sys.exit(main())
__OPENCODE_PTY_HARNESS__
fi
if [ ! -f "$HARNESS" ]; then
    echo "FAIL: could not materialise the embedded tui-pty-test.py harness" >&2
    exit 2
fi
PY=""
for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1; then
        if "$c" -c 'import pty, fcntl, termios, select' >/dev/null 2>&1; then
            PY="$c"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    echo "SKIPPED: no python3 with the pty/termios modules on this machine." >&2
    echo "         Part A still ran and passed; the renderer stays UNTESTED." >&2
    echo "         If you can install python3, re-run this script." >&2
    exit 77
fi

echo "interpreter: $PY ($("$PY" -V 2>&1))"
echo "binary:      $OC"
echo ""

# Run it in the directory the TUI will open, so the harness is exercising the
# same file-watching setup a real session would.
"$PY" "$HARNESS" "$OC"
rc=$?

case "$rc" in
    0) echo ""; echo "OK: /api/fs/list 200 and the TUI painted a complete frame" ;;
    77|2) ;;  # harness's own skip paths; already explained above
    *) echo ""; echo "FAIL: the TUI did not render a complete frame" ;;
esac
exit $rc
