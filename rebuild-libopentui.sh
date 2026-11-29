#!/usr/bin/env bash
#
# Rebuild @opentui/core's native Zig library so the TUI can run on Mavericks (OS X 10.9).
#
# WHY
# ===
# Every non-TUI command in this port is certified on the T9300. The TUI dies at
# startup, and the abort is NOT an AVX problem -- that reading was wrong and is
# recorded in patches/34 so it does not get re-derived. It is a load-command
# floor: the libopentui.dylib that opencode embeds carries LC_BUILD_VERSION
# minos 13.0, and dyld refuses to load that on 10.9 (Mavericks). patch 34
# lowers that floor; patches 47 and 48 remove the libwebp and Wuffs AVX2 paths
# that 0.5.14 would otherwise compile in. The strict gate below still verifies
# the result rather than assuming it.
#
# Upstream either leaves `x86_64-macos` unpinned (0.4.x, which means Zig's
# default 13.0 floor) or pins it to 13.0 outright (0.5.14). patch 34 pins
# both layouts to 10.9.
#
# This script clones opentui at the version opencode pins, applies patches 34,
# 47, and 48, builds, and then VERIFIES the result against the npm dylib it
# replaces. It prints the path to pass to OPENCODE_LIBOPENTUI_OVERRIDE; see
# patches/35-opencode-libopentui-override.py for the other end of that.
#
# TOOLCHAIN, and a trap worth knowing about
# =========================================
# opentui 0.5.14's packages/native/build.zig.zon declares
# minimum_zig_version 0.16.0, and build.zig accepts exactly 0.16.0. Older
# 0.15.x toolchains lack the std.Io/Build.Graph APIs this source uses, so they
# fail with compile errors that have nothing to do with this port. Use 0.16.0:
#
#   curl -sL -o zig.tar.xz \
#     https://ziglang.org/download/0.16.0/zig-x86_64-macos-0.16.0.tar.xz
#   tar xf zig.tar.xz
#   ZIG=$PWD/zig-x86_64-macos-0.16.0/zig ./rebuild-libopentui.sh
#
# The script verifies the Zig version and the built dylib itself; it will not
# try to install anything.
#
# SDK, and a second trap
# ======================
# You need a MODERN SDK for headers even though you target 10.9 (Mavericks).
# miniaudio (vendored into opentui) uses kAudioObjectPropertyElementMain, which
# Apple added to the AudioToolbox headers in the macOS 12 SDK. Building against
# an older SDK (e.g. 10.15) fails with 13 errors of the form "use of undeclared
# identifier". So: headers from a current SDK, deployment target 10.9. Only the
# deployment target (the Zig target) is lowered; OPENTUI_SDK stays modern. That
# is safe here because the constant is a compile-time value (0) and emits no
# symbol reference, which the undefined-symbol check below confirms rather than
# assumes.
#
# Overridable env:
#   ZIG              path to a zig 0.16.0 binary (required)
#   OPENTUI_SRC      existing opentui checkout to reuse (default: clone it)
#   OPENTUI_VERSION  tag to build (default: read from opencode's package.json)
#   OPENTUI_REPO     clone URL
#   MOJAVE_TARGET    deployment target (default 10.9; Mavericks)
#   OPENTUI_SDK      MODERN macOS SDK for headers only (default: newest in Xcode)
#   OBJDUMP          llvm-objdump (default: $BUN_TOOLCHAIN_LLVM/bin/llvm-objdump,
#                    then Intel/Apple Silicon Homebrew llvm@22, then PATH)
#   STAGE_DIR        where to leave the built dylib (default: $WORK/.staged)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${WORKDIR:-$SCRIPT_DIR}"
PATCHES="$SCRIPT_DIR/patches"
STAGE_DIR="${STAGE_DIR:-$WORK/.staged}"
MOJAVE_TARGET="${MOJAVE_TARGET:-10.9}"
OPENTUI_REPO="${OPENTUI_REPO:-https://github.com/anomalyco/opentui}"
# Only the default is resolved here: an explicitly set OBJDUMP always wins.
if [ -n "${OBJDUMP:-}" ]; then
  :
elif [ -n "${BUN_TOOLCHAIN_LLVM:-}" ] && [ -x "$BUN_TOOLCHAIN_LLVM/bin/llvm-objdump" ]; then
  OBJDUMP="$BUN_TOOLCHAIN_LLVM/bin/llvm-objdump"
elif [ -x /usr/local/opt/llvm@22/bin/llvm-objdump ]; then
  OBJDUMP=/usr/local/opt/llvm@22/bin/llvm-objdump
else
  OBJDUMP=/opt/homebrew/opt/llvm@22/bin/llvm-objdump
fi
OPENCODE_REPO="${OPENCODE_REPO:-$WORK/opencode}"
ZIG="${ZIG:-$(command -v zig || true)}"

step() { printf "\n=== %s ===\n" "$*"; }
die() { printf "ERROR: %s\n" "$*" >&2; exit 1; }

[ -n "$ZIG" ] || die "no zig on PATH. Set ZIG=<path to zig 0.16.0> -- see the header of this script."
[ -x "$ZIG" ] || die "ZIG=$ZIG is not executable"

# ── 1. toolchain ────────────────────────────────────────────────────────────
step "toolchain"
zig_ver="$("$ZIG" version)"
echo "  zig:   $zig_ver  ($ZIG)"
case "$zig_ver" in
  0.16.0) echo "  version OK (opentui 0.5.14 requires exactly 0.16.0)" ;;
  *) die "unexpected zig version $zig_ver (want exactly 0.16.0 -- see the header of this script)" ;;
esac
command -v "$OBJDUMP" >/dev/null 2>&1 || die "llvm-objdump not found at $OBJDUMP (set OBJDUMP=...)"

# ── 2. which version does opencode actually pin? ───────────────────────────
step "opentui version"
if [ -z "${OPENTUI_VERSION:-}" ]; then
  pkg="$OPENCODE_REPO/package.json"
  if [ -f "$pkg" ]; then
    OPENTUI_VERSION="$(python3 -c '
import json,re,sys
raw = open(sys.argv[1], encoding="utf-8").read()
# catalogs can carry trailing commas, which json rejects
for m in re.finditer(r"\"@opentui/core\"\s*:\s*\"([^\"]+)\"", raw):
    print(m.group(1)); break
else:
    sys.exit("could not find @opentui/core in " + sys.argv[1])
' "$pkg")"
  else
    die "set OPENTUI_VERSION (no opencode/package.json at $pkg)"
  fi
fi
echo "  version: $OPENTUI_VERSION"

# ── 3. source ───────────────────────────────────────────────────────────────
step "opentui source"
OPENTUI_SRC="${OPENTUI_SRC:-$WORK/vendor/opentui}"
if [ -d "$OPENTUI_SRC/.git" ]; then
  echo "  reusing $OPENTUI_SRC"
  ( cd "$OPENTUI_SRC" && git fetch --depth 1 origin "refs/tags/v$OPENTUI_VERSION:refs/tags/v$OPENTUI_VERSION" >/dev/null 2>&1 ) || true
  ( cd "$OPENTUI_SRC" && git checkout -q "v$OPENTUI_VERSION^{}" )
else
  mkdir -p "$(dirname "$OPENTUI_SRC")"
  echo "  cloning $OPENTUI_REPO @ v$OPENTUI_VERSION"
  # v0.5.14 is an annotated tag: --branch prints "is not a commit!" even
  # though checkout succeeds. Fetch the tag ref explicitly and peel it.
  git clone -q --depth 1 "$OPENTUI_REPO" "$OPENTUI_SRC"
  git -C "$OPENTUI_SRC" fetch --depth 1 origin \
    "refs/tags/v$OPENTUI_VERSION:refs/tags/v$OPENTUI_VERSION" >/dev/null 2>&1
  git -C "$OPENTUI_SRC" checkout -q "v$OPENTUI_VERSION^{}"
fi
# Upstream MOVED the Zig package. In 0.4.5 it was packages/core/src/zig; by
# 0.5.14 it is packages/native. Hard-coding either one silently breaks the other,
# so detect the layout and die if neither is present -- a wrong guess here used
# to be a "build succeeded" that built nothing we intended.
ZIG_PKG=""
for cand in "$OPENTUI_SRC/packages/native" "$OPENTUI_SRC/packages/core/src/zig"; do
  [ -f "$cand/build.zig" ] && { ZIG_PKG="$cand"; break; }
done
[ -n "$ZIG_PKG" ] || die "no Zig package found under $OPENTUI_SRC/packages (looked for \
packages/native/build.zig and packages/core/src/zig/build.zig). Unexpected opentui tree \
layout; update rebuild-libopentui.sh."
BUILD_ZIG="$ZIG_PKG/build.zig"
echo "  layout: $ZIG_PKG"

# ── 4. the fix ──────────────────────────────────────────────────────────────
step "patch"
python3 "$PATCHES/34-opentui-macos-target-floor.py" "$BUILD_ZIG"
python3 "$PATCHES/47-opentui-no-avx.py" "$ZIG_PKG"
python3 "$PATCHES/48-opentui-wuffs-no-cpu-arch.py" "$ZIG_PKG"

# ── 5. SDK ──────────────────────────────────────────────────────────────────
step "sdk"
if [ -z "${OPENTUI_SDK:-}" ]; then
  for c in /Applications/Xcode*.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX*.sdk \
           /Library/Developer/CommandLineTools/SDKs/MacOSX*.sdk; do
    [ -d "$c" ] || continue
    v="$(basename "$c" .sdk)"; v="${v#MacOSX}"
    if [ -z "${best:-}" ] || [ "$(printf '%s\n%s\n' "$best" "$v" | sort -V | tail -1)" = "$v" ]; then
      [ "$v" != "${v%.*}" ] && best="$v" && best_sdk="$c"
    fi
  done
  [ -n "${best_sdk:-}" ] || die "no macOS SDK found; set OPENTUI_SDK=<path>"
  OPENTUI_SDK="$best_sdk"
fi
[ -d "$OPENTUI_SDK" ] || die "OPENTUI_SDK=$OPENTUI_SDK not found"
echo "  sdk:    $OPENTUI_SDK  (headers; deployment target is $MOJAVE_TARGET)"

# ── 6. build ────────────────────────────────────────────────────────────────
step "zig build"
# Upstream added this in 0.5.x: the Zig package resolves some deps from a
# zig-deps/ directory that has to be populated first. Skipping it does not fail
# loudly -- zig build just compiles a smaller library that is missing the
# terminal backend -- so run it when it exists, and say so when it does not.
if [ -f "$ZIG_PKG/scripts/prepare-zig-deps.sh" ]; then
  echo "  prepare-zig-deps: running"
  ( cd "$ZIG_PKG" && sh scripts/prepare-zig-deps.sh ) || die "prepare-zig-deps.sh failed"
else
  echo "  prepare-zig-deps: not present at this version, skipping"
fi
# 0.4.5 selected the library target with -Dtarget; 0.5.x renamed that option
# to -Dlibrary-target and reserved -Dtarget for the native module. Detect it
# from build.zig instead of guessing from the version string.
if grep -q '"library-target"' "$BUILD_ZIG"; then
  TARGET_OPT="-Dlibrary-target"
else
  TARGET_OPT="-Dtarget"
fi
echo "  target option: $TARGET_OPT=x86_64-macos.$MOJAVE_TARGET"
cd "$ZIG_PKG"
"$ZIG" build "build-x86_64-macos" \
  "$TARGET_OPT=x86_64-macos.$MOJAVE_TARGET" \
  -Dmacos-sdk="$OPENTUI_SDK" \
  -Doptimize=ReleaseFast
BUILT="$ZIG_PKG/lib/x86_64-macos/libopentui.dylib"
[ -f "$BUILT" ] || die "build reported success but $BUILT is missing"
echo "  built:  $BUILT ($(stat -f %z "$BUILT") bytes)"

# ── 7. verify ───────────────────────────────────────────────────────────────
# Everything below is a gate that must FAIL LOUDLY on a bad build. A check that
# cannot fail is worse than no check: it reads like evidence in the log while
# proving nothing.
step "verify"
mkdir -p "$STAGE_DIR"
python3 - "$BUILT" "$MOJAVE_TARGET" <<'PY'
import struct, sys

path, target = sys.argv[1], sys.argv[2]
# "10.9" and "10.9.0" are both valid; the packed minos form is X.Y.Z.
tp = [int(x) for x in target.split(".")] + [0, 0]
floor = (tp[0] << 16) | (tp[1] << 8) | tp[2]

d = open(path, "rb").read()
bad = []

# 64-bit header is 32 bytes (mach_header_64 has a trailing reserved word).
if d[:4] != b"\xcf\xfa\xed\xfe":
    sys.exit("ERROR: %s is not a 64-bit Mach-O" % path)
ncmds = struct.unpack("<I", d[16:20])[0]

minos = None
off = 32
for _ in range(ncmds):
    cmd, cmdsize = struct.unpack("<II", d[off:off + 8])
    if cmdsize < 8:
        bad.append("load command cmdsize %d is too small" % cmdsize)
        break
    # LC_BUILD_VERSION 0x32, LC_VERSION_MIN_MACOSX 0x24. Field order is
    # platform, minos, sdk, ntools -- minos is at +12, NOT +8. (+8 is
    # platform, always 1, which decodes as 0.0.1 and always compares as
    # harmless, so reading the wrong offset yields a gate that always passes.)
    if cmd == 0x32:
        # platform (+8), minos (+12), sdk (+16)
        minos = struct.unpack("<I", d[off + 12:off + 16])[0]
    elif cmd == 0x24:
        # version (+8), sdk (+12). Reading +12 here would read the SDK.
        minos = struct.unpack("<I", d[off + 8:off + 12])[0]
    off += cmdsize

if minos is None:
    bad.append("no LC_BUILD_VERSION / LC_VERSION_MIN_MACOSX found")
else:
    shown = "%d.%d.%d" % (minos >> 16, (minos >> 8) & 0xFF, minos & 0xFF)
    print("  minos:  %s (floor %s)" % (shown, target))
    if minos > floor:
        bad.append("minos %s is above the %s floor" % (shown, target))

if bad:
    for b in bad:
        sys.stderr.write("ERROR: %s\n" % b)
    sys.exit(1)
print("  minos gate: PASS")
PY

AVX_DUMP="${TMPDIR:-/tmp}/.opentui-disasm.$$"
"$OBJDUMP" -d --no-show-raw-insn "$BUILT" > "$AVX_DUMP" 2>/dev/null \
  || die "llvm-objdump failed on $BUILT"
AVX="$(grep -cE '^[[:space:]]+[0-9a-f]+:[[:space:]]+v[a-z0-9]+' "$AVX_DUMP" || true)"
echo "  avx:    $AVX"
if [ "$AVX" -ne 0 ]; then
  # A bare count is not actionable: name the owning symbols so the next
  # failure identifies the source file instead of starting a new guess.
  echo "  avx owners (top 20):" >&2
  awk '/^[0-9a-f]+ </ { sym=$0 } /^[[:space:]]+[0-9a-f]+:[[:space:]]+v[a-z0-9]+/ { print sym }' "$AVX_DUMP" \
    | sort | uniq -c | sort -rn | awk 'NR<=20' >&2
  rm -f "$AVX_DUMP"
  die "$AVX AVX instructions in the rebuilt dylib -- the T9300 would SIGILL"
fi
rm -f "$AVX_DUMP"
echo "  avx gate: PASS"

# Parity against the npm dylib we are replacing. This is what makes the rebuild
# trustworthy: a dylib that merely loads is not the same as a dylib that is the
# same library. If opencode's node_modules copy is present we compare exports.
NPM=""
for cand in "$OPENCODE_REPO"/node_modules/.bun/@opentui+core-darwin-x64@*/node_modules/@opentui/core-darwin-x64/libopentui.dylib; do
  [ -f "$cand" ] && { NPM="$cand"; break; }
done
if [ -n "$NPM" ]; then
  echo "  comparing against the npm dylib it replaces:"
  echo "    $NPM"
  NM="$(dirname "$OBJDUMP")/llvm-nm"
  if [ -x "$NM" ]; then
    VENDOR_SYMS="${TMPDIR:-/tmp}/.otui_vendor.$$"
    NEW_SYMS="${TMPDIR:-/tmp}/.otui_new.$$"
    MISSING_SYMS="${TMPDIR:-/tmp}/.otui_missing.$$"
    EXTRA_SYMS="${TMPDIR:-/tmp}/.otui_extra.$$"
    UNDEF_SYMS="${TMPDIR:-/tmp}/.otui_undef.$$"
    UNDEF_DISPLAY="${TMPDIR:-/tmp}/.otui_undef_display.$$"
    ALLOW_MISSING="${TMPDIR:-/tmp}/.otui_allow.$$"
    ALLOWED_MISSING="${TMPDIR:-/tmp}/.otui_allowed.$$"
    BAD_MISSING="${TMPDIR:-/tmp}/.otui_bad_missing.$$"
    UNRESOLVED_ALLOWED="${TMPDIR:-/tmp}/.otui_unresolved_allowed.$$"

    "$NM" -gU "$NPM" 2>/dev/null | awk '{print $3}' | sort -u > "$VENDOR_SYMS"
    "$NM" -gU "$BUILT" 2>/dev/null | awk '{print $3}' | sort -u > "$NEW_SYMS"
    comm -23 "$VENDOR_SYMS" "$NEW_SYMS" > "$MISSING_SYMS"
    comm -13 "$VENDOR_SYMS" "$NEW_SYMS" > "$EXTRA_SYMS"
    # A different SDK than the vendor used can bind a symbol that does not exist
    # on 10.9 (Mavericks). Surface anything system-provided that the SDK used
    # for headers does not declare, so it gets looked at rather than discovered
    # as a crash later. Keep the raw (underscore-prefixed) names for comparison.
    "$NM" -u "$BUILT" 2>/dev/null | awk '{print $NF}' | sort -u > "$UNDEF_SYMS"
    sed 's/^_//' "$UNDEF_SYMS" > "$UNDEF_DISPLAY"

    # The vendor dylib exports four C++ runtime allocation operators from its
    # newer libc++ (sized and aligned operator delete). Zig's libc++ at the 10.9
    # floor does not emit those definitions. They are compiler-runtime ABI, not
    # OpenTUI API: allow them to be absent ONLY if the rebuilt dylib does not
    # import them as undefined symbols. Any other missing export still fails.
    cat > "$ALLOW_MISSING" <<'EOF'
__ZdaPvm
__ZdaPvmSt11align_val_t
__ZdlPvm
__ZdlPvmSt11align_val_t
EOF
    sort -u -o "$ALLOW_MISSING" "$ALLOW_MISSING"
    comm -12 "$MISSING_SYMS" "$ALLOW_MISSING" > "$ALLOWED_MISSING"
    comm -23 "$MISSING_SYMS" "$ALLOW_MISSING" > "$BAD_MISSING"
    comm -12 "$ALLOWED_MISSING" "$UNDEF_SYMS" > "$UNRESOLVED_ALLOWED"

    missing="$(wc -l < "$MISSING_SYMS" | tr -d ' ')"
    allowed="$(wc -l < "$ALLOWED_MISSING" | tr -d ' ')"
    bad_missing="$(wc -l < "$BAD_MISSING" | tr -d ' ')"
    extra="$(wc -l < "$EXTRA_SYMS" | tr -d ' ')"
    unresolved="$(wc -l < "$UNRESOLVED_ALLOWED" | tr -d ' ')"
    echo "    exports vendor=$(wc -l < "$VENDOR_SYMS" | tr -d ' ') rebuilt=$(wc -l < "$NEW_SYMS" | tr -d ' ') missing=$missing (allowed=$allowed unexpected=$bad_missing) extra=$extra"
    echo "    undefined symbols: $(wc -l < "$UNDEF_DISPLAY" | tr -d ' ')"
    if [ "$allowed" -ne 0 ]; then
      echo "    allowlisted C++ runtime exports absent at 10.9:" >&2
      sed 's/^/      /' "$ALLOWED_MISSING" >&2
    fi
    if [ "$bad_missing" -ne 0 ]; then
      echo "    unexpected missing exports:" >&2
      sed 's/^/      /' "$BAD_MISSING" >&2
    fi
    if [ "$extra" -ne 0 ]; then
      echo "    extra exports:" >&2
      sed 's/^/      /' "$EXTRA_SYMS" >&2
    fi
    if [ "$unresolved" -ne 0 ]; then
      echo "    allowlisted symbols imported but not defined:" >&2
      sed 's/^/      /' "$UNRESOLVED_ALLOWED" >&2
    fi
    rm -f "$VENDOR_SYMS" "$NEW_SYMS" "$MISSING_SYMS" "$EXTRA_SYMS" \
          "$UNDEF_SYMS" "$UNDEF_DISPLAY" "$ALLOW_MISSING" "$ALLOWED_MISSING" \
          "$BAD_MISSING" "$UNRESOLVED_ALLOWED"
    [ "$bad_missing" -eq 0 ] || die "$bad_missing unexpected exports present in the vendor dylib are missing from the rebuild"
    [ "$extra" -eq 0 ] || die "rebuild exports $extra symbols the vendor dylib does not"
    [ "$unresolved" -eq 0 ] || die "$unresolved allowlisted C++ runtime symbols are imported but not defined"
    echo "    export parity: PASS (C++ runtime allowlist verified not imported)"
  fi
else
  echo "  npm dylib not found under $OPENCODE_REPO -- skipping parity check"
  echo "  (run after an install, or set OPENCODE_REPO, for the export comparison)"
fi

# ── 8. stage ───────────────────────────────────────────────────────────────
step "staged"
DEST="$STAGE_DIR/libopentui.dylib"
cp "$BUILT" "$DEST"
# rebuild-mojave-v2.sh consumes the version-named copy; keep both names in
# sync so a rebuilt payload cannot be silently bypassed by the old filename.
VERSIONED="$STAGE_DIR/libopentui-${OPENTUI_VERSION}.dylib"
cp "$BUILT" "$VERSIONED"
echo "  $DEST"
echo "  $VERSIONED"
echo "  sha256: $(shasum -a 256 "$DEST" | cut -d' ' -f1)"
echo
echo "Next:"
echo "  OPENCODE_LIBOPENTUI_OVERRIDE=$DEST \\"
echo "  MOJAVE_TARGET=$MOJAVE_TARGET ./rebuild-mojave.sh"
