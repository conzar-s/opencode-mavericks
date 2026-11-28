#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════════
# rebuild-mojave-v2.sh — build OpenCode v2 for OS X 10.9 Mavericks / Penryn (T9300)
# ═══════════════════════════════════════════════════════════════════════════════
#
# WHY THIS EXISTS
# ===============
# v1 reached the T9300's main screen, but v1 carries remote-code-execution
# vulnerabilities. This script builds the `v2` branch instead. v1's tree and
# artefacts are left untouched as the certified historical record.
#
# THE TARGET
# ==========
# OS X 10.9 Mavericks on a Penryn-class Core i7 (T9300). That CPU has SSE4.1, SSE4.2,
# SSSE3 and PCLMUL. It has NO AES-NI (Westmere), NO AVX, NO AVX2, NO AVX-512,
# NO SHA-NI. Anything in that set raises SIGILL the moment it executes.
#
# WHAT THIS SCRIPT DOES NOT DO
# ============================
#   * It does not rebuild Bun. The certified `bun-profile` from the v1 port
#     (1.4.3, source-built, patch-38 penryn floor) is reused as-is and re-gated
#     here. Rebuilding it would take hours and re-risk a working artefact.
#     v2's package.json pins bun@1.4.2; we deliberately ship 1.4.3 because that
#     is the binary that was measured and certified, not because of the pin.
#   * It never runs `bun update --stable -t bun-profile`. That regenerates the
#     binary from upstream sources and silently discards every patch in it.
#   * It does not weaken a gate to make a build pass. Every gate below runs
#     against a known-bad input in kit/ before it is trusted on a real one.
#
# HOW THE VENDORED PAYLOADS GET IN
# ================================
# build.ts runs `bun install --os="*" --cpu="*" @opentui/core @opencode-ai/pty`
# unless --skip-install, which would re-fetch and undo any hand-placed payload.
# So we pass --skip-install and place the payloads ourselves.
#
# That is sound rather than a shortcut, because every one of them is imported
# with Bun's `with { type: "file" }` -- opentui dlopens the embedded copy and
# fff-bun FFI-loads it. Bun snapshots those bytes at BUNDLE time, so the file in
# node_modules at build time is the file that ends up in the binary. Verified by
# census of the finished artefact, not assumed.
#
# The pty needs no hand-placement at all: v2 has an upstream hook,
# OPENCODE_PTY_BIN, which build.ts resolves to an absolute path and records as
# version "local" with a computed sha256. We use the hook instead of patching.
#
# GATES (all fail closed; none can report success they did not deliver)
#   G1  the ISA census instrument passes its own positive AND negative controls
#   G2  the certified bun-profile: minos == 10.9 and zero instructions above
#       the Penryn floor outside a runtime-dispatched variant
#   G3  every staged payload: minos <= 10.9 and the same ISA verdict
#   G4  the finished opencode binary: same ISA verdict
# ═══════════════════════════════════════════════════════════════════════════════

set -euo pipefail

MOJAVE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPENCODE_REPO="${OPENCODE_REPO:-$MOJAVE_DIR/opencode-v2}"
OPENCODE_REV="${OPENCODE_REV:-7e42a897bc6dbbba580392d779e47137038bcafb}"
BUN_REPO="${BUN_REPO:-$MOJAVE_DIR/bun}"
KIT="$MOJAVE_DIR/kit"

MOJAVE_TARGET="${MOJAVE_TARGET:-10.9}"
MOJAVE_SDK="${MOJAVE_SDK:-$MOJAVE_DIR/.sdks/MacOSX10.9.sdk}"
# The checked-in payloads are the certified historical binaries. Never mutate
# them in place: copy into a build-local directory and retag the copy's minos
# to this port's floor before any gate sees it.
STAGED_SRC="${STAGED_SRC:-$MOJAVE_DIR/.staged}"
STAGED="${STAGED:-$MOJAVE_DIR/.staged-$MOJAVE_TARGET}"
BUILD_TARGET="${BUILD_TARGET:-opencode-darwin-x64-baseline}"
BUN_BIN_TARGET="${BUN_BIN_TARGET:-bun-darwin-x64}"

die()  { echo "ERROR: $*" >&2; exit 1; }
step() { echo; echo "══ $* ══"; }

# minos of a Mach-O, as vtool reports it. LC_BUILD_VERSION and
# LC_VERSION_MIN_MACOSX spell the field differently, so match either.
minos_of() {
  vtool -show-build "$1" 2>/dev/null \
    | grep -iE 'minos|^ *cmd LC_VERSION_MIN_MACOSX' \
    | sed -E 's/.*minos//; s/.*version //' | awk '{print $1}' | head -1
}

# Gate G3/G2 shape: one file must satisfy a minos ceiling AND the ISA census.
# Both must hold. Reporting either one without the other is the silent green
# light this project keeps getting bitten by.
gate_binary() {
  local label="$1" path="$2" ceiling="${3:-$MOJAVE_TARGET}" extra="${4:-}"
  [ -f "$path" ] || die "$label: MISSING — $path"

  local m; m="$(minos_of "$path")"
  [ -n "$m" ] || die "$label: no LC_BUILD_VERSION/LC_VERSION_MIN_MACOSX — cannot read the load command; refusing to guess"
  # Compare component-wise, not lexically: "10.9" sorts AFTER "10.14" as a
  # string but is a LOWER floor. Sort numerically and accept only when the
  # binary's own floor is the smaller of the two.
  #
  # Careful, this was inverted once and every check above it passed anyway:
  # testing "did the CEILING sort first" accepts minos 13.0 and rejects
  # minos 10.9, i.e. precisely backwards. Accept iff the BINARY sorts first.
  if [ "$(printf '%s\n%s\n' "$m" "$ceiling" | sort -t. -k1,1n -k2,2n -k3,3n | head -1)" != "$m" ]; then
    die "$label: minos $m is ABOVE the $ceiling ceiling — dyld would refuse it on $ceiling"
  fi

  # $extra is passed unquoted on purpose: it holds at most one flag token
  # (--require-no-shadowed) with no spaces, and an empty value must expand
  # to nothing.
  if ! python3 "$KIT/isa-census.py" $extra "$path" >"$MOJAVE_DIR/.gate.$$" 2>&1; then
    echo "--- $label census ---" >&2
    grep -vE 'dispatch markers' "$MOJAVE_DIR/.gate.$$" >&2 || true
    rm -f "$MOJAVE_DIR/.gate.$$"
    die "$label: ISA census FAILED — either instructions above the Penryn floor in non-dispatched code, or (with --require-no-shadowed) an island-hidden remainder; the census output above names what it caught"
  fi
  rm -f "$MOJAVE_DIR/.gate.$$"
  printf '  %-34s %10s B  minos %-8s ISA PASS\n' "$label" "$(stat -f%z "$path")" "$m"
}

# ─────────────────────────────────────────────────────────────────────────────
step "G1  ISA census instrument must pass its own controls"
# A gate that cannot detect a known-bad input is not a gate. The self-test
# asserts both directions (bare SSE4.2 and bare VEX-128 must FAIL; their
# dispatched twins and clean code must PASS; a blank object must be reported
# blind rather than clean).
python3 "$KIT/isa-census.py" --self-test 2>&1 | sed 's/^/  /' \
  | grep -vE '^  ERROR: objdump produced no instructions' || true
python3 "$KIT/isa-census.py" --self-test >/dev/null 2>&1 \
  || die "the ISA census failed its own self-test — refusing to use a broken gate"
echo "  census instrument: self-test PASSED (instrument is trustworthy)"
# Controls that only ever passing prove nothing. The mutation test breaks
# the data-island (desync) skip in both directions on temp copies and
# requires controls 8 and 9 to fail on each — too little skip counts the
# island's planted VEX as code, too much skip swallows the real VEX in the
# next symbol. Both are the defects this fix exists to prevent.
python3 "$KIT/isa-census.py" --mutation-test 2>&1 | sed 's/^/  /' || true
python3 "$KIT/isa-census.py" --mutation-test >/dev/null 2>&1 \
  || die "the census island controls are inert under mutation — a broken data-island skip would go undetected, so the gate's PASS output cannot be trusted"
echo "  census instrument: mutation-test PASSED (island controls have teeth)"

# ─────────────────────────────────────────────────────────────────────────────
step "G2  certified bun-profile"
BUN_PROFILE="$BUN_REPO/build/release/bun-profile"
[ -f "$BUN_PROFILE" ] || die "certified bun-profile missing at $BUN_PROFILE — see README, do NOT 'bun update --stable -t bun-profile'"
# No --require-no-shadowed here, unlike G3: bun-profile's census prints 4
# island-shadowed candidates (DFG AbstractInterpreter::executeEffects, B3
# Air::Inst::generate, bun_react_compiler each_instruction_value_operand_...,
# Cmd::transition_to_exec) and every one was confirmed a decoded-constant
# phantom in the G2 investigation — bytes a desynced sweep read as code,
# none of them instructions. The flag would fail on phantoms that are argued,
# so this gate stays attribution-only and the 4-line list is its evidence;
# a NEW shadowed symbol here is still printed for review on every run.
gate_binary "bun-profile" "$BUN_PROFILE"

# ─────────────────────────────────────────────────────────────────────────────
step "G3a stage payload copies at the $MOJAVE_TARGET load-command floor"
# The historical payloads were floored at 10.14. dyld refuses to load an image
# whose minos exceeds the running OS, so retag a COPY down to this port's
# floor. This changes only the minos field; it does NOT prove the payload uses
# no post-10.9 APIs. The ISA gates below and the target-side tests still have
# to earn that conclusion.
PAYLOADS="libopentui-0.5.14.dylib libfff_c-0.10.5.dylib watcher-2.5.1.node opencode-pty-0.1.13 libsqlite3-3.53.4.dylib"
rm -rf "$STAGED"
mkdir -p "$STAGED"
for f in $PAYLOADS; do
  [ -f "$STAGED_SRC/$f" ] || die "$f: missing from $STAGED_SRC"
  cp "$STAGED_SRC/$f" "$STAGED/$f"
done
python3 "$KIT/retag-minos.py" --target "$MOJAVE_TARGET" \
  "$STAGED"/libopentui-0.5.14.dylib \
  "$STAGED"/libfff_c-0.10.5.dylib \
  "$STAGED"/watcher-2.5.1.node \
  "$STAGED"/opencode-pty-0.1.13 \
  "$STAGED"/libsqlite3-3.53.4.dylib \
  || die "payload minos retagging failed — refusing to build from unverified payloads"
# Retagging invalidates any existing code signature. Re-sign ad hoc so the
# modern CI host can dlopen the x86_64 payloads under Rosetta during G6.
if command -v codesign >/dev/null 2>&1; then
  for f in $PAYLOADS; do
    codesign --force --sign - "$STAGED/$f" >/dev/null 2>&1 \
      || die "could not ad-hoc sign retagged payload $STAGED/$f"
  done
  echo "  ad-hoc signatures refreshed on $STAGED"
fi

# ─────────────────────────────────────────────────────────────────────────────
step "G3  staged vendor payloads"
# --require-no-shadowed: all five staged payloads were measured with ZERO
# island-shadowed instructions (their islands hide nothing above the floor),
# so for these binaries an empty list is the established state and any new
# entry is an unexamined remainder, which is what fails the gate.
gate_binary "libopentui 0.5.14"  "$STAGED/libopentui-0.5.14.dylib" "$MOJAVE_TARGET" --require-no-shadowed
gate_binary "libfff_c 0.10.5"    "$STAGED/libfff_c-0.10.5.dylib"    "$MOJAVE_TARGET" --require-no-shadowed
gate_binary "watcher 2.5.1"      "$STAGED/watcher-2.5.1.node"       "$MOJAVE_TARGET" --require-no-shadowed
gate_binary "opencode-pty 0.1.13" "$STAGED/opencode-pty-0.1.13"     "$MOJAVE_TARGET" --require-no-shadowed
# Fifth payload: SQLite 3.53.4 for the Mavericks system-SQLite bug. Same ceiling
# and shadowed-byte standard as the other four — it is a dylib dyld loads on
# the target, so an AVX/AVX2 instruction above the Penryn floor is a SIGILL.
gate_binary "libsqlite3 3.53.4"  "$STAGED/libsqlite3-3.53.4.dylib"  "$MOJAVE_TARGET" --require-no-shadowed

# ─────────────────────────────────────────────────────────────────────────────
step "Resolve opencode revision"
OCP="$OPENCODE_REPO/packages/cli"
[ -d "$OCP" ] || die "$OPENCODE_REPO does not look like an opencode v2 checkout (no packages/cli)"
if [ -d "$OPENCODE_REPO/.git" ]; then
  HEAD_SHA="$(git -C "$OPENCODE_REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
  [ "$HEAD_SHA" = "$OPENCODE_REV" ] \
    || echo "  WARNING: tree HEAD is $HEAD_SHA but OPENCODE_REV is $OPENCODE_REV." >&2
  echo "  opencode: $OPENCODE_REPO @ $HEAD_SHA"
else
  echo "  opencode: $OPENCODE_REPO (not a git checkout — cannot verify $OPENCODE_REV)"
fi

# ─────────────────────────────────────────────────────────────────────────────
step "Apply source patches (idempotent)"
python3 "$MOJAVE_DIR/patches/10-opencode-build-target.py" "$OCP/script/build.ts" \
  | sed 's/^/  /' || die "patch 10 (build target) failed"
python3 "$MOJAVE_DIR/patches/11-opencode-nullish-sort.py" "$OPENCODE_REPO" \
  | sed 's/^/  /' || die "patch 11 (nullish sort) failed"

# The SQLite fix needs its payload in the SOURCE tree, not node_modules: it is
# embedded by a `with { type: "file" }` import in the generated startup module
# so the bytes Bun snapshots at bundle time are the G3-gated bytes. Patch 12
# refuses to run without it, so a missing payload cannot yield a silent build.
SQLITE_EMBED="$OPENCODE_REPO/packages/cli/src/mojave/libsqlite3-3.53.4.dylib"
mkdir -p "$(dirname "$SQLITE_EMBED")"
if ! cmp -s "$STAGED/libsqlite3-3.53.4.dylib" "$SQLITE_EMBED"; then
  cp "$STAGED/libsqlite3-3.53.4.dylib" "$SQLITE_EMBED"
  echo "  placed libsqlite3 3.53.4 -> ${SQLITE_EMBED#$OPENCODE_REPO/}"
else
  echo "  libsqlite3 3.53.4 already in place"
fi
cmp -s "$STAGED/libsqlite3-3.53.4.dylib" "$SQLITE_EMBED" \
  || die "libsqlite3 payload copy did not take"

python3 "$MOJAVE_DIR/patches/12-opencode-mojave-sqlite.py" "$OPENCODE_REPO" \
  | sed 's/^/  /' || die "patch 12 (mojave sqlite selection) failed"

# Identity: the executable keeps its upstream name, but the TUI names this
# compatibility build and credits the rewrite on the home screen and in the
# debug dialog.
python3 "$MOJAVE_DIR/patches/45-opencode-legacy-branding.py" "$OPENCODE_REPO" \
  | sed 's/^/  /' || die "patch 45 (legacy branding) failed"

# G5: prove the selector works AND that the gate can fail. bad mode falls back
# to the host's system SQLite (3.43.2) with setCustomSQLite removed; if the
# gate accepted that, the target's 3.24 system library would sail through too.
step "G5  SQLite selection instrument (positive + negative controls)"
python3 "$KIT/sqlite-selection-gate.py" "$BUN_PROFILE" "$OPENCODE_REPO" "$STAGED/libsqlite3-3.53.4.dylib" \
  | sed 's/^/  /' || die "G5: SQLite selection gate FAILED — the fix either does not select 3.53.4, or the gate cannot detect a broken selector"

# ─────────────────────────────────────────────────────────────────────────────
step "Place payloads into node_modules"
# bun resolves native packages through node_modules/.bun/<name>@<ver>/...; find
# the real directory rather than assuming the layout, so a hoisting change
# cannot silently leave the stock payload in place.
place() {
  local glob="$1" src="$2" what="$3"
  local dest
  dest="$(find "$OPENCODE_REPO/node_modules" -type f -path "*/$glob" -not -name '*.orig' 2>/dev/null | head -1)"
  [ -n "$dest" ] || die "$what: no node_modules file matching '$glob' — cannot place the payload"
  if ! cmp -s "$src" "$dest"; then
    cp "$src" "$dest"
    echo "  placed $what -> ${dest#$OPENCODE_REPO/}"
  else
    echo "  $what already in place"
  fi
  cmp -s "$src" "$dest" || die "$what: copy did not take (read-only? cross-device?)"
}

place "@opentui/core-darwin-x64/libopentui.dylib"     "$STAGED/libopentui-0.5.14.dylib"  "libopentui"
place "@ff-labs/fff-bin-darwin-x64/libfff_c.dylib"    "$STAGED/libfff_c-0.10.5.dylib"    "libfff_c"
place "@parcel/watcher-darwin-x64/watcher.node"       "$STAGED/watcher-2.5.1.node"      "watcher.node"

# ─────────────────────────────────────────────────────────────────────────────
step "Force a relink of the embedded bun"
# Traced through StandaloneModuleGraph::target_executable, a --compile build
# embeds: (1) compile_options.executable_path if build.ts set one — it does
# not, because BUN_COMPILE_RELEASE is empty below; (2) otherwise the running
# bun's own exe when the target is its host default — our "bun-darwin-x64" is,
# so the bun that RUNS build.ts is what gets baked in (G4 verifies this with
# the revision string); (3) otherwise a file named after the target in the
# build's cwd, else a registry download. Only branch 3 reads this file, and
# branch 2 short-circuits it — but the guard costs one rm, so delete it from
# BOTH the invocation cwd and $OCP (the cwd the build actually runs in)
# rather than trust the branch order. Wiping all of build/release would throw
# away the certified binary we just gated in G2; only this file is removed.
rm -f "$BUN_BIN_TARGET" "$OCP/$BUN_BIN_TARGET" 2>/dev/null || true
[ -e "$BUN_BIN_TARGET" ] && die "unexpected: $BUN_BIN_TARGET was not removed"
[ -e "$OCP/$BUN_BIN_TARGET" ] && die "unexpected: $OCP/$BUN_BIN_TARGET was not removed"
echo "  $BUN_BIN_TARGET removed from cwd and $OCP (build/release otherwise untouched)"
echo "  NOTE: not running 'bun update --stable -t bun-profile' — that would discard every patch in the certified binary."

# ─────────────────────────────────────────────────────────────────────────────
step "Build"
export PATH="$(dirname "$BUN_PROFILE"):$PATH"
export MACOSX_DEPLOYMENT_TARGET="$MOJAVE_TARGET"
export BUN_MACOS_ICU_ROOT="$MOJAVE_DIR/.icu-74.2"
export OPENCODE_BUN_TARGET="$BUN_BIN_TARGET"
export OPENCODE_PTY_BIN="$STAGED/opencode-pty-0.1.13"
export BUN_COMPILE_RELEASE=""   # unset: compileExecutable() must not fetch a baseline bun

echo "  target          : $BUILD_TARGET"
echo "  bun target      : $OPENCODE_BUN_TARGET  ($BUN_PROFILE)"
echo "  pty (upstream)  : OPENCODE_PTY_BIN=$OPENCODE_PTY_BIN"
echo "  ICU root        : $BUN_MACOS_ICU_ROOT"
echo "  deployment      : $MACOSX_DEPLOYMENT_TARGET"

cd "$OCP"
# As $BUN_PROFILE by absolute path, not as `bun` found on PATH: the compile
# self-embeds process.execPath() (relink step above), so whoever executes
# this line is the bun baked into the artefact. PATH's first entry is
# build/release, which holds an ungated `bun` beside the gated `bun-profile`
# — same tree and revision, but only bun-profile has been censused (G2), so
# only bun-profile may be embedded. A failed build dies HERE: continuing to
# G4 would otherwise gate a stale artefact from an earlier run.
# Stamp the REAL release version from package.json, exactly as the v1
# pipeline does. Without this, packages/script/src/index.ts derives a
# 0.0.0-v2-<timestamp> preview from the git branch, and opencode.ai's hosted
# gateway refuses it: "OpenCode 1.18.0 or newer is required to use the free
# tier" on every message. 2.0.21 is the version of the upstream tree we are
# actually building from, so this is not a spoof -- it is the omitted v1 step.
OPENCODE_VERSION="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$OCP/package.json")"
echo "  OPENCODE_VERSION=$OPENCODE_VERSION (real release version, not a 0.0.0-* preview)"
OPENCODE_VERSION="$OPENCODE_VERSION" \
  "$BUN_PROFILE" run script/build.ts --target="$BUILD_TARGET" --skip-install \
  || die "v2 build FAILED (bun run script/build.ts) — see output above"

# ─────────────────────────────────────────────────────────────────────────────
step "G4  verify the artefact"
# The build produces dist/<cli-target>/bin/opencode — the target directory is
# named after BUILD_TARGET (here cli-darwin-x64-baseline), which is why the
# earlier `-maxdepth 1 -name "*baseline*"` found nothing: the binary sits two
# levels below dist and is called 'opencode', not '*baseline*'.
OUT="$(find "$OCP/dist" -type f -name 'opencode' -perm -u+x 2>/dev/null | head -1)"
[ -n "$OUT" ] || OUT="$(find "$OCP" -type f -name 'opencode' -perm -u+x -path '*/bin/*' 2>/dev/null | head -1)"
[ -n "$OUT" ] || die "could not find the built binary under $OCP/dist (expected dist/<cli-target>/bin/opencode)"
echo "  artefact: $OUT"
echo "  size    : $(stat -f%z "$OUT") bytes"
echo "  sha256  : $(shasum -a 256 "$OUT" | cut -d' ' -f1)"
# Whose bun is inside — checked BEFORE the census so a wrong embed fails in
# seconds instead of after it. With BUN_COMPILE_RELEASE empty the compile
# self-embeds process.execPath(), which the Build step pinned to $BUN_PROFILE,
# and the revision string survives embedding (measured: bun-profile
# build --compile then strings -> 2 hits). A registry bun — the silent
# failure patch 10 exists to prevent — carries its own revision and dies
# here instead of SIGILLing on the T9300. grep -c, not -q: -q exits early,
# strings takes SIGPIPE, and pipefail would then report FOUND as a failure.
BUN_REV="$("$BUN_PROFILE" --revision)"
REV_HITS="$(strings -a "$OUT" | grep -cF "$BUN_REV" || true)"
[ "$REV_HITS" -ge 1 ] || die "the artefact does not contain bun-profile's revision '$BUN_REV' (strings hits: $REV_HITS) — it embedded some other bun, so G2's verdict describes a file that is not in it. Do not ship this."
echo "  embedded bun: $BUN_REV (revision string found, $REV_HITS hit(s))"
# No --require-no-shadowed here, mirroring G2: measured after the first
# build, the artefact's shadowed list is EXACTLY bun-profile's four argued
# phantoms (same symbols, same 14,324,487-instruction total and 821,494
# island bytes — the compile copies the certified __TEXT verbatim), so the
# list is the argued evidence, not an unexamined remainder. A NEW shadowed
# symbol appearing here is printed for review on every run.
gate_binary "opencode (final)" "$OUT"

# ─────────────────────────────────────────────────────────────────────────────
step "G6  runtime SQLite selection in the final binary"
# G5 proves the selector module works; this proves the BUILT binary actually
# uses it. The selector runs at module load (first import of the CLI entry)
# and throws unless sqlite_version() == 3.53.4 AND RETURNING works, so a
# successful --version is itself proof the payload was selected. The dyld
# trace is the second, independent half: it must show OUR extracted dylib.
#
# NOTE: /usr/lib/libsqlite3.dylib may also appear EARLY in the trace as a
# transitive dependency of a system framework loaded at startup (AppKit et
# al). That mapping is benign: bun's sqlite3_handle is still null at that
# point, and setCustomSQLite() dlsym's every function from OUR handle. The
# corruption caveat in NodeSqlite.cpp is about two copies *both used* for
# the same DB files, not about a mapped-but-unused image.
TRACE="$(mktemp -d "${TMPDIR:-/tmp}/opencode-g6.XXXXXX")"
DYLD_PRINT_LIBRARIES=1 "$OUT" --version >"$TRACE/out" 2>"$TRACE/err" || {
  cat "$TRACE/err" | sed 's/^/    /'
  die "G6: the built binary failed to start with its SQLite payload (the selector's 3.53.4/RETURNING self-test throws on any fallback)"
}
HIT="$(grep -oE '/[^ ]*opencode-mojave-sqlite-[^ /]*/libsqlite3\.dylib' "$TRACE/err" | head -1)"
[ -n "$HIT" ] || die "G6: no extracted SQLite payload was dlopen'd by the built binary"
echo "  dlopen'd: $HIT"
echo "  startup self-test passed (sqlite_version 3.53.4 + RETURNING)"

# ─────────────────────────────────────────────────────────────────────────────
step "G7  version stamp must pass the hosted gateway's free-tier check"
# opencode.ai reads `opencode/<channel>/<version>/cli` from the client's
# user-agent and refuses versions older than 1.18.0 on the free tier. The v1
# pipeline stamps package.json's real version; v2 omitted it and shipped
# 0.0.0-v2-<timestamp>, so EVERY message failed with
#   "OpenCode 1.18.0 or newer is required to use the free tier".
# Gate both halves: exact match to package.json (proves the env var reached
# the compile) and >= 1.18.0 (proves the gateway will accept it).
V="$("$OUT" --version | sed -n 's/^opencode v//p')"
[ "$V" = "$OPENCODE_VERSION" ] || die "G7: artefact says '$V', package.json says '$OPENCODE_VERSION' -- the version stamp was not applied"
version_ge() {
  python3 -c '
import sys
def nums(v):
    core = v.split("-", 1)[0]
    out = []
    for p in core.split(".")[:3]:
        out.append(int(p) if p.isdigit() else -1)
    while len(out) < 3:
        out.append(0)
    return tuple(out)
sys.exit(0 if nums(sys.argv[1]) >= nums(sys.argv[2]) else 1)' "$1" "$2"
}
version_ge "$V" "1.18.0" || die "G7: version '$V' is older than 1.18.0 -- the hosted free tier will reject every message"
# Negative control: the old 0.0.0-v2 stamp must be REJECTED by the same test.
if version_ge "0.0.0-v2-202611281304" "1.18.0"; then
  die "G7: the version comparator accepted the old preview stamp; it has no teeth"
fi
echo "  version: $V (>= 1.18.0, matches package.json; 0.0.0-* control rejected)"
rm -rf "$TRACE"

echo
echo "All gates passed. The binary is ISA-clean and floored at $MOJAVE_TARGET."
echo "It is NOT yet certified — run kit/post-cert-test.sh on the T9300."