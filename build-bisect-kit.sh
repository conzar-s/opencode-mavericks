#!/bin/bash
# build-bisect-kit.sh -- assemble mojave-bisect-kit.tar.gz for the OS X 10.9 (Mavericks) machine.
#
# The kit is the only artefact that runs on hardware this port targets: a
# pre-SSE4.2, no-AVX CPU where simdutf's runtime dispatch finds no supported
# implementation. Everything it contains is a binary or a script, because the
# Mavericks box has no build toolchain.
#
# Usage:
#   build-bisect-kit.sh [--out <path>] [--bun <path>] [--opencode <path>]
#
# Defaults assume checkouts inside this directory:
#   ./bun/build/release/bun-profile                        (certified bun 1.4.3)
#   ./opencode-v2/packages/cli/dist/<cli-target>/bin/opencode
#                                   (built by ./rebuild-mojave-v2.sh, target
#                                    dir named cli-darwin-x64-baseline)
#
# v2, not v1. v1 is abandoned (RCE) and no longer a deliverable. The bun path
# is unchanged: the v2 orchestrator deliberately reuses the certified 1.4.3
# bun rather than v2's pinned bun@1.4.2.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT_DIR="${PORT_DIR:-$SCRIPT_DIR}"
V2="${V2_REPO:-$SCRIPT_DIR/opencode-v2}"
# OS X 10.9 (Mavericks) is the deployment floor every minos gate below uses.
MOJAVE_TARGET="${MOJAVE_TARGET:-10.9}"
OUT="$SCRIPT_DIR/mojave-bisect-kit.tar.gz"
BUN_BIN="$PORT_DIR/bun/build/release/bun-profile"
# Resolved below with a glob, because the exact dist filename carries the build
# target and version. Hard-coding it is how this script ended up pointing at a
# v1 path that no longer exists and failing for the wrong reason.
OPENCODE_BIN="${OPENCODE_BIN:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --out)      OUT="$2"; shift 2 ;;
    --bun)      BUN_BIN="$2"; shift 2 ;;
    --opencode) OPENCODE_BIN="$2"; shift 2 ;;
    -h|--help)  sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

die() { echo "ERROR: $*" >&2; exit 1; }

if [ -z "$OPENCODE_BIN" ]; then
  # The build writes dist/<cli-target>/bin/opencode. A bare *baseline* glob
  # used to match the cli-darwin-x64-baseline DIRECTORY and fail the -f test
  # (that is how this script ended up pointing at a v1 path that no longer
  # exists). Look below the target dir instead.
  for c in "$V2"/packages/cli/dist/*/bin/opencode; do
    [ -f "$c" ] && { OPENCODE_BIN="$c"; break; }
  done
fi
if [ -z "$OPENCODE_BIN" ]; then
  OPENCODE_BIN="$(find "$V2/packages/cli/dist" -type f -name 'opencode' -perm -u+x 2>/dev/null | head -1 || true)"
fi
[ -n "$OPENCODE_BIN" ] && [ -f "$OPENCODE_BIN" ] || die "no opencode v2 binary found. Expected \
$V2/packages/cli/dist/<cli-target>/bin/opencode to exist (run ./rebuild-mojave-v2.sh first), or pass \
--opencode <path>. v1 is out of scope."

[ -f "$BUN_BIN" ]      || die "bun runtime not found at $BUN_BIN"
[ -f "$OPENCODE_BIN" ] || die "opencode binary not found at $OPENCODE_BIN"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/mojave-kit.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
KIT="$WORK/kit"
mkdir -p "$KIT/samples"

cp "$BUN_BIN" "$KIT/bun"
cp "$OPENCODE_BIN" "$KIT/opencode"
chmod +x "$KIT/bun" "$KIT/opencode"

# Refuse to ship a binary that could not possibly load on 10.9 (Mavericks). A
# hard reference to a post-10.9 libSystem symbol makes dyld refuse the process
# outright, and that is invisible until you are standing at the machine. The
# runtime-resolved ulock patch removes ALL THREE __ulock_* references.
# NM is only a default: an explicit NM env override always wins.
if [ -n "${NM:-}" ]; then
  NM_BIN="$NM"
elif [ -n "${BUN_TOOLCHAIN_LLVM:-}" ] && [ -x "$BUN_TOOLCHAIN_LLVM/bin/llvm-nm" ]; then
  NM_BIN="$BUN_TOOLCHAIN_LLVM/bin/llvm-nm"
elif [ -x /usr/local/opt/llvm@22/bin/llvm-nm ]; then
  NM_BIN=/usr/local/opt/llvm@22/bin/llvm-nm
else
  NM_BIN=/opt/homebrew/opt/llvm@22/bin/llvm-nm
fi
command -v "$NM_BIN" >/dev/null 2>&1 || die "llvm-nm not found at $NM_BIN (set NM=... or BUN_TOOLCHAIN_LLVM)"
if ! UNDEFS="$("$NM_BIN" -u "$KIT/opencode" 2>/dev/null)"; then
  die "llvm-nm failed on $KIT/opencode — cannot verify libSystem symbol references; refusing to guess"
fi
for sym in __ulock_wait2 __ulock_wait __ulock_wake posix_spawn_file_actions_addchdir_np; do
  # No -q: grep reads all of UNDEFS, so pipefail cannot turn a real hit into
  # a miss via SIGPIPE on the producer.
  if printf '%s\n' "$UNDEFS" | grep -w -- "$sym" >/dev/null; then
    die "opencode hard-references $sym — dyld would refuse to launch it on 10.9 (Mavericks)"
  fi
done
echo "OK: no post-10.9 libSystem symbol is hard-referenced"

# Both load command layouts are legal on the target: LC_BUILD_VERSION spells
# the floor as `minos`, LC_VERSION_MIN_MACOSX as `version`. Read either, then
# compare component-wise against MOJAVE_TARGET (10.9 sorts AFTER 10.14 as a
# string, so a lexical test would reject the correct floor).
MINOS="$(otool -l "$KIT/opencode" | awk '
  /^ *cmd LC_BUILD_VERSION *$/        { build = 1; mincmd = 0; next }
  /^ *cmd LC_VERSION_MIN_MACOSX *$/   { mincmd = 1; build = 0; next }
  /^ *cmd /                           { build = 0; mincmd = 0; next }
  build && /^ *minos /                { print $2; exit }
  mincmd && /^ *version /             { print $2; exit }
')"
[ -n "$MINOS" ] || die "opencode has no LC_BUILD_VERSION/LC_VERSION_MIN_MACOSX minos — refusing to guess"
if [ "$(printf '%s\n%s\n' "$MINOS" "$MOJAVE_TARGET" \
        | sort -t. -k1,1n -k2,2n -k3,3n | head -1)" != "$MINOS" ]; then
  die "opencode minos is $MINOS, above the $MOJAVE_TARGET (Mavericks) ceiling"
fi
echo "OK: opencode minos $MINOS <= $MOJAVE_TARGET (Mavericks)"

# The check above only ever looked at the main executable. The binary also
# carries prebuilt vendor dylibs as bunfs assets -- the TUI renderer
# (libopentui), the file watcher, the fuzzy-search addon (fff) and bun-pty --
# and those are NOT built here, so they can carry a minos and an instruction set
# this port has no control over.
#
# Both failure modes are real, and they are different:
#   * minos  A payload above 10.9 is REFUSED by dyld on 10.9 (Mavericks), before
#            any code runs. libopentui and watcher are genuinely baseline code, so
#            retagging or rebuilding IS the right fix for them.
#   * AVX    A payload whose minos is fine but whose INSTRUCTIONS are not. Stock
#            fff 0.10.5 declares 13.0 AND carries 151,226 unguarded VEX
#            instructions; that is a different, larger problem than v1's fff
#            0.9.4. No load-command edit changes an instruction encoding.
#
# On the fff AVX, v2 does NOT use a runtime CPU gate (v1's patch 37 line of
# thinking). It eliminates the code at compile time instead: fff is rebuilt from
# source with -Ctarget-cpu=penryn (patch 41), neo_frizbee is vendored and its
# AVX/AVX-512 backends are gated behind target_feature = "avx" (patch 42), and
# one SSE helper is moved out of a module patch 42 would otherwise remove
# (patch 44). That drops fff from 151,226 unguarded VEX instructions to roughly
# 1,300 -- the remainder being genuinely runtime-dispatched AVX-512 code in
# aho-corasick, which is unreachable on a Penryn and provably so at the call
# site. A runtime gate was rejected because the census cannot verify it from
# symbol names: Rust mangles generic parameters into the symbol, so a name like
# MatcherAVX<...NtNtNt...> does not distinguish an AVX instantiation from an SSE
# one. Whitelisting it would have waived every future fff AVX symbol too.
#
# The checks below are the ones that would have caught a regression in any of
# that, and they run against the binary as shipped, not against the source.
#
# Both halves are checked below and BOTH ALWAYS RUN: this binary is wrong in both
# ways at once, and a gate that exits on the first defect hides the second.
#
# This is the gate whose absence let a kit ship a binary that could not start.
# It walks every embedded Mach-O payload, not just the outer executable.
#
# Both halves must always run. This block used to `exit 1` on the first minos
# violation, so the AVX scan below never executed. A binary that was wrong in
# BOTH ways therefore only ever reported one of them, and the other had to be
# found by hand -- which is exactly how an AVX-512 payload went unnoticed for a
# whole build cycle. Record the failure, keep going, then report everything.
MINOS_FAILED=0
python3 - "$KIT/opencode" "$MOJAVE_TARGET" <<'PY' || MINOS_FAILED=1
import sys, struct
path, target = sys.argv[1], sys.argv[2]
# The floor comes from the shell's MOJAVE_TARGET, never a hardcoded 10.14.
tp = [int(x) for x in target.split(".")] + [0, 0, 0]
floor = (tp[0] << 16) | (tp[1] << 8) | tp[2]
data = open(path, 'rb').read()
bad = []
for i in range(len(data) - 28):
    if data[i:i+4] != b'\xcf\xfa\xed\xfe':
        continue
    ncmds = struct.unpack('<I', data[i+16:i+20])[0]
    if not 0 < ncmds < 200:
        continue
    # A 64-bit Mach-O header is 32 bytes, not 28: mach_header_64 carries a
    # trailing `reserved` field. Reading load commands from +28 walks into the
    # middle of that field and desynchronises on the first bogus cmd size.
    off, minos = i + 32, None
    for _ in range(ncmds):
        if off + 8 > len(data):
            break
        cmd, sz = struct.unpack('<II', data[off:off+8])
        if sz < 8:
            break
        if cmd in (0x32, 0x24):          # LC_BUILD_VERSION / LC_VERSION_MIN_MACOSX
            # The two commands spell the version field at DIFFERENT offsets.
            # LC_BUILD_VERSION (0x32) lays out platform, minos, sdk, ntools --
            # minos is at +12 (reading +8 yields `platform` = 1, which compares
            # as 0.0.1 and silently passes everything). LC_VERSION_MIN_MACOSX
            # (0x24) lays out version, sdk -- minos is at +8, and +12 is the
            # SDK. Reading +12 for BOTH scored librust_pty.dylib's sdk 15.5 as
            # its minos (true minos 10.12) and falsely refused a Mavericks-clean
            # payload. The bun-pty dylib v2 embeds is the only 0x24 carrier, so
            # branch on the command, never assume one layout.
            if cmd == 0x32:
                minos = struct.unpack('<I', data[off+12:off+16])[0]
            else:
                minos = struct.unpack('<I', data[off+8:off+12])[0]
        off += sz
    if minos is None:
        continue
    v = (minos >> 16, (minos >> 8) & 0xff, minos & 0xff)
    packed = (v[0] << 16) | (v[1] << 8) | v[2]
    if packed > floor:
        bad.append((i, v))
if bad:
    for off, v in bad:
        print("ERROR: embedded Mach-O at offset %d has minos %d.%d.%d — dyld "
              "refuses a dylib whose minos exceeds the running OS, so this "
              "payload cannot load on %s (Mavericks). Vendor payloads are built with an "
              "unpinned deployment target, so they inherit the toolchain's "
              "default floor. (Note: for opentui 0.4.5, the PUBLISHED npm "
              "artifact is already 10.14 — the 13.0 floor is a property of "
              "building opentui from source, and conflating the two caused a "
              "false diagnosis in v1. For 0.5.14 the published artifact really "
              "is 13.0, so the distinction matters: read THIS file's own load "
              "commands, never a sibling version's.) For libopentui and watcher "
              "the fix is a rebuild at x86_64-macos.%s / a retag. For fff see "
              "the AVX check below before assuming a floor fix is enough: it is "
              "NOT a matter of passing a -march or -mcpu flag. Those change "
              "instruction selection, not the load command, and no value of them "
              "lowers minos."
              % (off, v[0], v[1], v[2], target, target), file=sys.stderr)
    sys.exit(1)
print("OK: every embedded Mach-O payload has minos <= %s (Mavericks)" % target)
PY

# minos alone is not sufficient. The stock fff payload compiled for AVX-512
# (VEX and ZMM opcodes) is a latent SIGILL on a Penryn, even after its load
# command is lowered: dlopen only answers "can I load this image?", never
# "can this CPU execute it?". Patches 41-44 eliminate those backends at compile
# time. The AVX-512 defect is latent; the crash actually observed on the
# Mavericks target (Penryn-era) was an unguarded SSE4.2 `pcmpestri` in the
# main executable, caused by the old -march=nehalem floor (patch 38).
# A VEX-only scan cannot see SSE4.2, and this
# scan skips the main executable, which is why kit/isa-census.py below is a
# separate, mandatory gate.
# OBJDUMP is only a default: an explicit OBJDUMP env override wins.
if [ -n "${OBJDUMP:-}" ]; then
  :
elif [ -n "${BUN_TOOLCHAIN_LLVM:-}" ] && [ -x "$BUN_TOOLCHAIN_LLVM/bin/llvm-objdump" ]; then
  OBJDUMP="$BUN_TOOLCHAIN_LLVM/bin/llvm-objdump"
elif [ -x /usr/local/opt/llvm@22/bin/llvm-objdump ]; then
  OBJDUMP=/usr/local/opt/llvm@22/bin/llvm-objdump
else
  OBJDUMP=/opt/homebrew/opt/llvm@22/bin/llvm-objdump
fi
if command -v "$OBJDUMP" >/dev/null 2>&1; then
    CARVE="$(mktemp -d "${TMPDIR:-/tmp}/mojave-payloads.XXXXXX")"
    trap 'rm -rf "$WORK" "$CARVE"' EXIT
    python3 - "$KIT/opencode" "$CARVE" <<'PY'
import sys, struct, os
data, out = open(sys.argv[1], 'rb').read(), sys.argv[2]
starts = [i for i in range(len(data) - 32)
          if data[i:i+4] == b'\xcf\xfa\xed\xfe'
          and 0 < struct.unpack('<I', data[i+16:i+20])[0] < 200]
# A chunk runs to the next header hit, so the last one over-reads into whatever
# follows it in the file. That is safe only because objdump bounds its output by
# the load commands; record offset+size so the shell can show what it inspected.
with open(os.path.join(out, 'offsets.txt'), 'w') as f:
  for n, i in enumerate(starts):
    end = starts[n+1] if n + 1 < len(starts) else len(data)
    open(os.path.join(out, 'p%d' % n), 'wb').write(data[i:end])
    f.write('%d %d\n' % (i, end - i))
PY
    AVX_FAILED=0
    PAYLOADS=0
    n=0
    while read -r off sz; do
        p="$CARVE/p$n"
        n=$((n + 1))
        # Skip the chunk starting at offset 0: that is the main executable, whose
        # minos and instruction set are checked above. Skipping by *position*
        # ("p0") would silently exempt a vendor payload if the carve ever
        # reordered; skipping by *offset* cannot.
        if [ "$off" = "0" ]; then
            echo "  skip  offset 0 ($sz bytes) -- the main executable, already checked"
            continue
        fi
        PAYLOADS=$((PAYLOADS + 1))
        echo "  check offset $off ($sz bytes):"
        # The census, NOT a bare `grep -cE 'v[a-z0-9]+'`. A raw VEX count
        # rejects the good build: fff legitimately ships runtime-dispatched
        # AVX2 backends a Penryn never reaches because CPUID selects SSE2.
        # isa-census.py separates dispatched variants from unguarded ones.
        # correctly: it separates dispatched variants from unguarded ones, it
        # skips embedded data islands instead of decoding them as code, and it
        # prints the owning symbol name rather than a bare count, so a failure
        # is actionable instead of a number. Its distinctions are themselves
        # controlled -- self-test controls 0-11 (the data-island pair in 8/9,
        # the shadowed-gate pair in 10/11), a --mutation-test that breaks the
        # island skip in both directions and requires those controls to fail,
        # plus negative mutations proving each DISPATCH_MARKERS entry does
        # real work.
        # --require-no-shadowed: the staged payload each carve reproduces was
        # measured with zero island-shadowed instructions, so for these
        # binaries an empty shadowed list is the established state and any
        # new entry is an unexamined remainder, which fails the gate.
        if ! python3 "$SCRIPT_DIR/kit/isa-census.py" --require-no-shadowed "$p"; then
            echo "  FAIL offset $off: either unguarded instructions above the Penryn floor, or an island-hidden remainder (see which in the census output above)" >&2
            AVX_FAILED=$((AVX_FAILED + 1))
        fi
    done < "$CARVE/offsets.txt"
    # A carve that found nothing has not cleared the binary, it has failed to
    # look. Passing here would be the same defect as the rest of this port:
    # a check that looks like it is verifying something and is not.
    if [ "$PAYLOADS" -eq 0 ]; then
        die "the carve found no embedded payload beyond the main executable, so the ISA gate proved nothing. Either the payloads are gone (re-check what build.ts embeds) or the carve is broken -- do not treat this build as cleared."
    fi
    if [ "$AVX_FAILED" -gt 0 ]; then
        die "$AVX_FAILED of the $PAYLOADS embedded vendor payloads contain instructions above the Penryn floor in code that is NOT runtime-dispatched. Each is a SIGILL on the Mavericks target (Penryn-era T9300). Read the census output above for the owning symbol names -- that is what identifies which payload and which code. If it is a payload we build ourselves, fix it at source (a -march/-C target-cpu floor) and rebuild. If it is a prebuilt npm payload, it cannot be retagged by a toolchain flag; it must be rebuilt from source the way fff was, or replaced."
    fi
    echo "OK: all $PAYLOADS embedded vendor payloads are Penryn-clean in non-dispatched code"
else
    echo "WARN: no llvm-objdump; skipped the embedded-payload AVX check" >&2
    echo "WARN: that is a real gap, not a pass -- the AVX half of this gate did not run." >&2
fi

# Now that both halves have reported, act on the minos result. Doing this after
# the AVX block is the whole point: one run must surface every defect, not the
# first one encountered.
if [ "$MINOS_FAILED" -ne 0 ]; then
    echo "ERROR: refusing to package a binary with an embedded payload above minos $MOJAVE_TARGET (Mavericks)" >&2
    exit 1
fi

# ── third gate: the instruction set of the MAIN executable ───────────────────
#
# The AVX scan above cannot see this class of defect, for two reasons that are
# both structural rather than incidental:
#
#   1. It skips the main executable, because the main executable's instruction
#      set was supposedly checked elsewhere. It was not -- that assumption is
#      what let the crash reach the target.
#   2. SSE4.2 is not AVX. A scan for VEX/`v`-prefixed mnemonics is blind to
#      pcmpestri, which is exactly what llhttp.c and picohttpparser.c were
#      executing on the Mavericks target's (Penryn-era T9300) "HTTP Client" thread.
#
# The floor was `-march=nehalem`, chosen because Nehalem has no AVX -- which is
# true, and was the only property anyone checked. Nehalem is the FIRST uarch
# with SSE4.2, so it set the floor two generations above a Penryn while looking
# like it had satisfied the requirement. Patch 38 drops it to penryn.
#
# Two binaries, two modes, because they answer different questions:
#
#   $KIT/bun       unstripped, so every hit can be attributed to its owning
#                  symbol and classified dispatched / unguarded. This is the
#                  verdict: an instruction above the floor in a NON-dispatched
#                  function is a SIGILL waiting for the right input.
#   $KIT/opencode  stripped, so attribution is impossible and the tool refuses
#                  to pretend otherwise. But the classes that must be zero in
#                  the image entirely need no attribution: if pcmpestri occurs
#                  0 times, nothing can reach it.
#
# Both run even if the first fails, for the same reason the minos and AVX
# halves both run: one pass must surface every defect, not the first one.
ISA_FAILED=0
cp "$SCRIPT_DIR/kit/isa-census.py" "$KIT/isa-census.py"
chmod +x "$KIT/isa-census.py"
if ! python3 "$SCRIPT_DIR/kit/isa-census.py" --self-test; then
    echo "ERROR: isa-census.py failed its own controls -- its output cannot be trusted" >&2
    ISA_FAILED=1
fi
# Passing is not enough; the controls must also have TEETH. --mutation-test
# breaks the data-island skip in both directions -- too little (the pre-fix
# behavior that counted phantom Group B instructions) and too much (never
# resyncing at a symbol header, so real code after an island is skipped) --
# and requires control 8 / control 9 to fail loudly on each. It works on
# temp copies; the shipped file is asserted unchanged afterwards.
if ! python3 "$SCRIPT_DIR/kit/isa-census.py" --mutation-test; then
    echo "ERROR: isa-census.py's island controls are inert under mutation -- the skip could be broken in either direction without any control noticing" >&2
    ISA_FAILED=1
fi
if [ "$ISA_FAILED" -eq 0 ]; then
    python3 "$SCRIPT_DIR/kit/isa-census.py" "$KIT/bun" || ISA_FAILED=1
    python3 "$SCRIPT_DIR/kit/isa-census.py" \
      --require-zero 'SSE4.2 string,SSE4.2 crc32,SSE4.2 movbe,POPCNT,BMI1/BMI2,ADX,RDRAND' \
      "$KIT/opencode" || ISA_FAILED=1
fi
if [ "$ISA_FAILED" -ne 0 ]; then
    echo "ERROR: refusing to package: code above the Penryn floor is reachable without a CPU check" >&2
    exit 1
fi

# The kernel simdutf falls back to must be in the binary AND reachable. A kit
# that fails this ships a binary whose every pre-SSE4.2 simdutf call resolves
# to the "unsupported" singleton: length functions return 0, validate returns
# false, and to_well_formed_utf16 writes nothing at all. That is not a crash,
# it is wrong answers, and it is invisible until you are standing at the
# machine -- which is exactly how it got shipped once already.
#
# simdutf honours SIMDUTF_FORCE_IMPLEMENTATION, its own dispatch hook, so the
# scalar path can be exercised on this host instead of only on the target.
FBDESC=$(strings -a "$KIT/bun" | grep -cF "Generic fallback implementation" || true)
[ "$FBDESC" -ge 1 ] || die "bun has no simdutf scalar fallback kernel compiled in (the ISA floor compiled it out; patch 33 missing?). Do NOT blame a specific -march: the floor is -march=penryn (patch 38), which makes this MORE likely to be present, not less, so a failure here means patch 33 is genuinely not linked."
echo "OK: simdutf scalar fallback kernel linked into bun ($FBDESC sites)"

WF_GOOD=61efbfbd62
wf() { "$1" -e 'process.stdout.write("a\ud800b".toWellFormed())' 2>/dev/null | od -An -tx1 | tr -d ' \n'; }
WF_DEF="$(wf "$KIT/bun")"
[ "$WF_DEF" = "$WF_GOOD" ] || die "bun's toWellFormed is wrong on the default path (got ${WF_DEF:-nothing}, want $WF_GOOD)"
WF_FB="$(SIMDUTF_FORCE_IMPLEMENTATION=fallback "$KIT/bun" -e 'process.stdout.write("a\ud800b".toWellFormed())' 2>/dev/null | od -An -tx1 | tr -d ' \n')"
[ "$WF_FB" = "$WF_GOOD" ] || die "forcing simdutf's fallback changes toWellFormed (got ${WF_FB:-nothing}, want $WF_GOOD) — the kernel is absent or wrong"
echo "OK: toWellFormed is identical with and without SIMDUTF_FORCE_IMPLEMENTATION=fallback"

# mini.ts: the smallest thing that still exercises the runtime end to end
# (standalone compile + event loop). Paired with ./minibun below.
cat > "$KIT/mini.ts" <<'EOF'
// Two lines on purpose. The first proves the runtime started and reports its
// version; the second proves the event loop actually turns, which is a
// different code path from synchronous evaluation. The timer is deliberately
// NOT unref'd: an unref'd timer lets the loop drain and the second line never
// prints, which would make this probe look like it passed while testing
// nothing.
console.log("mini-standalone-ok", process.versions.bun)
setTimeout(() => {
  console.log("eventloop-ok")
  process.exit(0)
}, 10)
EOF
cp "$BUN_BIN" "$KIT/minibun"
"$KIT/minibun" build --compile --outfile "$KIT/.minibun.tmp" "$KIT/mini.ts" >/dev/null 2>&1 \
  || die "could not compile mini.ts standalone"
mv "$KIT/.minibun.tmp" "$KIT/minibun"
chmod +x "$KIT/minibun"
rm -f "$KIT/mini.ts"
# Verify the compiled standalone actually prints both expected lines before it
# goes anywhere near the target machine. A minibun that only prints the first
# line would pass a grep-based check while silently not testing the event loop.
MINI_OUT="$("$KIT/minibun" 2>&1 || true)"
echo "OK: minibun compiled standalone"
case "$MINI_OUT" in
  *"mini-standalone-ok"*) : ;;
  *) die "minibun did not print mini-standalone-ok; got: $MINI_OUT" ;;
esac
case "$MINI_OUT" in
  *"eventloop-ok"*) : ;;
  *) die "minibun never printed eventloop-ok — the event-loop probe is not testing anything; got: $MINI_OUT" ;;
esac

# The scalar-path probes. On a pre-SSE4.2 CPU these are the only ones that
# actually execute the fallback; on an SSE4.2+ host they still pass, so the kit
# doubles as a smoke test there.
cp "$SCRIPT_DIR/selftest/smoke.mjs"      "$KIT/smoke.mjs"
cp "$SCRIPT_DIR/selftest/diffcorpus.mjs" "$KIT/diffcorpus.mjs"

# The shipping corpus hash. The target run must reproduce it exactly; a
# mismatch means the scalar path diverges from simdutf on real hardware.
cat > "$KIT/expected-corpus-hash.txt" <<'EOF'
7011811abb470a0d
EOF

cp "$SCRIPT_DIR/kit/run-tests.sh" "$KIT/run-tests.sh"
chmod +x "$KIT/run-tests.sh"

# The second stage. run-tests.sh certifies the runtime and the encoding surface;
# post-cert-test.sh exercises the layers it never enters -- filesystem, sqlite
# (patch 24's SDK bridge), the JSON store. Shipping both means the target run
# covers more than one process's worth of surface.
cp "$SCRIPT_DIR/kit/post-cert-test.sh" "$KIT/post-cert-test.sh"
chmod +x "$KIT/post-cert-test.sh"
# Refuse to ship a stage-2 script that does not run. A broken test that errors out
# on the target is worse than no test: it looks like a result.
if ! sh -n "$KIT/post-cert-test.sh"; then
    die "post-cert-test.sh does not parse under sh"
fi
echo "OK: post-cert-test.sh parses"

# The v1 harness used `completion`, `db`, `export` and `debug file read`, all of
# which v2 renamed or removed. sh -n cannot catch that: it parses fine and then
# reports six FAILs on a perfectly good v2 binary. Gate the REAL command surface
# with both controls before a kit can ship.
if ! sh "$KIT/post-cert-test.sh" "$OPENCODE_BIN" >/dev/null 2>&1; then
    die "post-cert-test.sh rejected the real v2 artefact (positive control failed) -- stale CLI surface?"
fi
if sh "$KIT/post-cert-test.sh" /nonexistent-opencode >/dev/null 2>&1; then
    die "post-cert-test.sh accepted a missing binary (negative control failed)"
fi
echo "OK: post-cert-test.sh v2 surface: real artefact PASS, missing binary FAIL"

# Stage 3: the TUI, through a real pty. This is the only stage that ever
# instantiates the renderer, and the renderer is what carried the minos 13.0
# payload that aborted on 10.9 (Mavericks). tui-test.sh exits 77 (not 0) when there is no
# python3, so a machine that cannot run it reports SKIPPED rather than silently
# counting as a pass.
cp "$SCRIPT_DIR/selftest/tui-pty-test.py" "$KIT/tui-pty-test.py"
cp "$SCRIPT_DIR/kit/tui-test.sh" "$KIT/tui-test.sh"
chmod +x "$KIT/tui-test.sh"
if ! sh -n "$KIT/tui-test.sh"; then
    die "tui-test.sh does not parse under sh"
fi
# And prove the skip path is a skip, not a pass, before shipping it.
if sh "$KIT/tui-test.sh" /nonexistent-opencode >/dev/null 2>&1; then
    die "tui-test.sh returned success for a missing binary"
fi
echo "OK: tui-test.sh parses and fails loudly on a missing binary"

# The /api/fs/list check is the one that detects the target-only 500. Prove
# it has teeth with a POSITIVE control (the real artefact must answer 200)
# and a NEGATIVE control (a shim that returns the exact SQLiteError/500 must
# be rejected with a non-zero exit). A gate that passed both would be unable
# to tell the fix from the bug, so refuse to ship the kit. --api-only keeps
# these independent of a pty and of python3 being installed on the builder.
if ! sh "$KIT/tui-test.sh" --api-only "$OPENCODE_BIN" >/dev/null 2>&1; then
    die "tui-test.sh --api-only rejected the real artefact (positive control failed)"
fi
if sh "$KIT/tui-test.sh" --api-only "$SCRIPT_DIR/selftest/fake-500-server.py" >/dev/null 2>&1; then
    die "tui-test.sh --api-only accepted a 500 response (negative control failed)"
fi
echo "OK: tui-test.sh fs-list gate: real artefact PASS, 500 shim FAIL"

# tui-test.sh carries an embedded copy of the pty harness so a flat bin/
# deployment cannot turn the renderer into an untested surface. That fallback
# is only trustworthy if it is the SAME instrument the build host audited.
EMBEDDED="$WORK/embedded-pty.py"
awk "/<<'__OPENCODE_PTY_HARNESS__'/{f=1;next} /^__OPENCODE_PTY_HARNESS__\$/{f=0} f" \
    "$KIT/tui-test.sh" > "$EMBEDDED"
cmp -s "$EMBEDDED" "$SCRIPT_DIR/selftest/tui-pty-test.py" || \
    die "embedded pty harness differs from selftest/tui-pty-test.py -- the target would run an unaudited instrument"
echo "OK: embedded pty harness byte-identical to the audited selftest copy"

# Keep a copy of the target machine's previous run next to the new one.
[ -f "$SCRIPT_DIR/results.txt" ] && cp "$SCRIPT_DIR/results.txt" "$KIT/results-previous-run.txt"

( cd "$WORK" && tar -czf "$OUT" kit )
echo
echo "wrote $OUT"
ls -la "$OUT"
shasum -a 256 "$OUT"
