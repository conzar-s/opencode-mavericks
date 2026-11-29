#!/usr/bin/env bash
# build-icu-mojave.sh — build a static ICU 74.2 for the Mavericks port.
#
# The final bun/opencode binary links the SYSTEM ICU on macOS (bun.ts
# systemLibs: -licucore). That works only when the SDK's ICU exports what the
# JSC/WTF code references. The port builds WebKit against the UNICODE 74.2
# headers (the generated deps/WebKit/ICU/Headers, copied from the host SDK's
# /usr/include/unicode — the SDK used here ships none), and JSC's Intl/Temporal
# code calls ICU-72-era APIs (ulistfmt_openForType, unumrf_*, ubrk_clone,
# ucal_getTimeZoneOffsetFromLocal, ...) that the system icucore on old macOS
# cannot supply. So this builds the ICU 74.2 library that the headers
# describe, statically, with the data packaged INTO libicudata.a, and the main
# recipe links it instead of -licucore (see patch 25).
#
# Version choice: 74.2 — the exact version the WebKit build compiled against.
# The ICU version must be >= the #if U_ICU_VERSION_MAJOR_NUM gates JSC
# evaluated; bundling the same release removes all uncertainty, and its data
# package is self-consistent with the bundled library.
#
# Idempotent: the build is skipped when libicuuc.a is already installed and
# the SHA-256 pin matches.
#
# Usage: ./build-icu-mojave.sh            (SDK defaults to $WORK/.sdks/...)
#   env overrides:
#     MOJAVE_SDK     path to the macOS SDK (default $WORK/.sdks/MacOSX10.9.sdk)
#     ICU_OUT        install prefix (default $WORK/.icu-74.2)
#     ICUTGZ         cached tarball (default $ICU_OUT/icu4c-74_2-src.tgz)
#     MOJAVE_TARGET  deployment target (default 10.9; Mavericks)
#     CC/CXX/NM      explicit compiler/nm paths (these always win)
#     BUN_TOOLCHAIN_LLVM  LLVM prefix used only for the CC/CXX/NM defaults

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${WORKDIR:-$SCRIPT_DIR}"
ICU_OUT="${ICU_OUT:-$WORK/.icu-74.2}"
MOJAVE_SDK="${MOJAVE_SDK:-$WORK/.sdks/MacOSX10.9.sdk}"
MOJAVE_TARGET="${MOJAVE_TARGET:-10.9}"
ICUTGZ="${ICUTGZ:-$ICU_OUT/icu4c-74_2-src.tgz}"
# SHA-256 of icu4c-74_2-src.tgz (https://github.com/unicode-org/icu/releases/download/release-74-2/):
ICU_SHA256="68db082212a96d6f53e35d60f47d38b962e9f9d207a74cfac78029ae8ff5e08c"
RUN="${RUN:-}"

step() { printf "\n=== %s ===\n" "$*"; }
die() { printf "ERROR: %s\n" "$*" >&2; exit 1; }

# `make` output is redirected to make.log, and its tail is often just warnings
# from still-running parallel jobs. Show the FIRST hard errors with context and
# keep a copy for the CI log artifact, so a failure is diagnosable without a
# second run.
icu_fail_log() {
  local log="$1" name="$2"
  echo "=== first errors in $log ==="
  grep -n -B 8 -A 16 -m 4 \
    -E 'fatal error:|error:|Undefined symbols|ld:|Error [0-9]+' "$log" 2>/dev/null \
    || echo "(no error pattern found; showing tail only)"
  echo "=== tail of $log ==="
  tail -60 "$log" 2>/dev/null || true
  if [ -n "${RUNNER_TEMP:-}" ] && [ -d "$RUNNER_TEMP" ]; then
    cp "$log" "$RUNNER_TEMP/icu-$name.log" 2>/dev/null || true
    echo "saved full log: $RUNNER_TEMP/icu-$name.log"
  fi
}

# LLVM lookup for DEFAULTS only. CI sets BUN_TOOLCHAIN_LLVM; otherwise try
# Intel Homebrew (/usr/local) then Apple Silicon Homebrew (/opt/homebrew),
# and finally the tool on PATH. Explicit CC/CXX/NM overrides win below.
llvm_tool() {
  local tool="$1" root
  for root in "${BUN_TOOLCHAIN_LLVM:-}" /usr/local/opt/llvm@22 /opt/homebrew/opt/llvm@22; do
    [ -n "$root" ] || continue
    [ -x "$root/bin/$tool" ] && { printf '%s\n' "$root/bin/$tool"; return 0; }
  done
  command -v "$tool" 2>/dev/null || true
}

[ -d "$MOJAVE_SDK" ] || die "SDK not found at $MOJAVE_SDK"

step "Build static ICU 74.2 (prefix=$ICU_OUT, sdk=$MOJAVE_SDK, minos=$MOJAVE_TARGET)"
mkdir -p "$ICU_OUT"

# Skip if already installed and built with all the port fixes: the common
# symbol _ubrk_clone must resolve unsuffixed (--disable-renaming) and the
# archives must carry no C++-exception runtime refs (U ___gxx_personality_v0
# and friends — bun links -fno-exceptions and flags those as forbidden
# imports in the final binary).
NM_BIN="${NM:-$(llvm_tool llvm-nm)}"
if [ -f "$ICU_OUT/lib/libicuuc.a" ] && [ -f "$ICU_OUT/lib/libicui18n.a" ] && [ -f "$ICU_OUT/lib/libicudata.a" ]; then
  if command -v "$NM_BIN" >/dev/null 2>&1; then
    if "$NM_BIN" "$ICU_OUT/lib/libicuuc.a" 2>/dev/null | grep -qw '_ubrk_clone' \
       && ! "$NM_BIN" "$ICU_OUT/lib/libicuuc.a" 2>/dev/null | grep -qE 'U ___gxx_personality_v0$'; then
      echo "ICU already built at $ICU_OUT — OK"
      exit 0
    fi
    echo "ICU built at $ICU_OUT but needs a rebuild (version-suffixed symbols or exceptions enabled); rebuilding"
  else
    # No llvm-nm available — trust the pre-built archives as-is.
    echo "ICU already built at $ICU_OUT (llvm-nm unavailable; sanity checks skipped) — OK"
    exit 0
  fi
  rm -f "$ICU_OUT/lib/libicuuc.a" "$ICU_OUT/lib/libicui18n.a" "$ICU_OUT/lib/libicudata.a"
fi

# Obtain the source (download first time) and verify the pin.
if [ ! -f "$ICUTGZ" ]; then
  step "Download ICU 74.2 source"
  curl -fL --max-time 600 -o "$ICUTGZ" \
    "https://github.com/unicode-org/icu/releases/download/release-74-2/icu4c-74_2-src.tgz" \
    || die "download failed"
fi
echo "verifying sha256 of $ICUTGZ"
echo "$ICU_SHA256  $ICUTGZ" | shasum -a 256 -c - || die "ICU tarball checksum mismatch"

# Extract and build (in-source, as ICU's configure prefers).
rm -rf "$ICU_OUT/src"
mkdir -p "$ICU_OUT/src"
tar xzf "$ICUTGZ" -C "$ICU_OUT/src" || die "extract failed"
cd "$ICU_OUT/src/icu/source" || die "src tree missing"

CC="${CC:-$(llvm_tool clang)}"
CXX="${CXX:-$(llvm_tool clang++)}"
[ -n "$CC" ] && [ -n "$CXX" ] || die "no clang/clang++ found (set CC/CXX or BUN_TOOLCHAIN_LLVM)"
# --disable-renaming: keep the C API symbols suffix-less. The WebKit headers
# set U_DISABLE_RENAMING, so JSC references plain ubrk_clone & co; a default
# ICU build exports them as ubrk_clone_74 and the final link fails. Put the
# define in CFLAGS too (the generated Makefile.inc CPPFLAGS injection does not
# reliably reach every common/ object's compile on darwin).
# -fno-exceptions: bun's own objects are built with exceptions off and its
# binary-expectations check forbids importing the C++ exception runtime
# (__Unwind_Resume / __cxa_begin_catch / __gxx_personality_v0). ICU
# auto-detects U_HAVE_EXCEPTIONS at configure time; without the flag, the
# static archives drag those symbols into the link. Not -fno-rtti: ICU 74
# itself uses dynamic_cast/typeid (normalizer2.cpp, rbbi.cpp).
export CFLAGS="-isysroot $MOJAVE_SDK -mmacosx-version-min=$MOJAVE_TARGET -DU_DISABLE_RENAMING=1 -fno-exceptions -O2"
# LLVM 22's libc++ pulls in <sys/_types/_mbstate_t.h> without first including
# <machine/_types.h>, where the 10.9 SDK defines __darwin_mbstate_t. The CI
# clang++ wrapper injects this globally; do it here too for direct local runs.
# Guard on the header so other SDK versions are unaffected.
if [ -f "$MOJAVE_SDK/usr/include/machine/_types.h" ]; then
  export CXXFLAGS="$CFLAGS -include machine/_types.h"
else
  export CXXFLAGS="$CFLAGS"
fi
export LDFLAGS="-isysroot $MOJAVE_SDK -mmacosx-version-min=$MOJAVE_TARGET"

step "configure ICU"
./configure --enable-static --disable-shared --with-data-packaging=static \
  --disable-renaming --disable-samples --disable-tests --disable-layoutex \
  --prefix="$ICU_OUT" CC="$CC" CXX="$CXX" > configure.log 2>&1 \
  || { icu_fail_log configure.log configure; die "configure failed"; }

make clean > /dev/null 2>&1 || true

step "make ICU"
# ICU's recursive make has had parallel dependency races on some hosts. Retry
# serially once: that both removes the race and gives a deterministic log if
# the failure is a real compile/link error.
ICU_JOBS="${ICU_JOBS:-$(sysctl -n hw.ncpu)}"
if ! make -j"$ICU_JOBS" > make.log 2>&1; then
  icu_fail_log make.log make-parallel
  echo "ICU parallel make failed; retrying serially to rule out a dependency race"
  if ! make > make-serial.log 2>&1; then
    icu_fail_log make-serial.log make-serial
    die "make failed"
  fi
  echo "ICU serial make succeeded (parallel race avoided)"
fi

step "install ICU"
make install > install.log 2>&1 \
  || { icu_fail_log install.log install; die "install failed"; }

for _a in lib/libicuuc.a lib/libicui18n.a lib/libicudata.a; do
  [ -f "$ICU_OUT/$_a" ] || die "missing expected artifact: $_a"
done
echo "ICU installed at $ICU_OUT (libicuuc.a / libicui18n.a / libicudata.a)"
echo "BUN_MACOS_ICU_ROOT=$ICU_OUT"