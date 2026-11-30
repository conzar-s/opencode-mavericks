#!/usr/bin/env bash
#
# Build a self-contained opencode CLI binary for an x86_64 Mac that runs
# OS X Mavericks 10.9 (e.g. a Penryn-era Mac with NO AVX).
#
# This is the Mavericks port of the sibling rebuild-opencode.sh (no-AVX) recipe:
#   - same source-built Bun embedded in the opencode standalone binary,
#   - same WebKit patch so the JSC Yarr regex JIT stays on SSE2 (no vmovq /
#     vmovddup SIGILL on AVX-less CPUs),
#   - PLUS: the whole tree links with `-mmacosx-version-min=10.9`
#     (LC_VERSION_MIN_MACOSX minos 10.9) so OS X 10.9 dyld will load it,
#   - PLUS: Bun's futex no longer hard-references any `__ulock_*` private
#     libSystem symbol. `__ulock_wait2` (macOS 11+), `__ulock_wait` and
#     `__ulock_wake` (macOS 10.12+) are all resolved at runtime and fall back
#     to a pthread/condvar implementation on 10.9. A hard reference would make
#     dyld refuse to launch the binary before any fallback code could run.
#
# SDK: Apple no longer serves the 10.9 SDK. We fetch the archived
# MacOSX10.9.sdk from the phracker Mac OS X SDK collection by default. Point
# MOJAVE_SDK at any extracted SDK (including a MacPorts MacOSX10.9.sdk
# install) to skip the download. The MacPorts `legacy-support` package can
# also supply wrapper headers/backported C functions if a dependency needs
# them; it is not required for the core path.
#
# Self-contained: run it from ANY (ideally new/empty) directory. It clones
# everything it needs next to the script (./bun, ./opencode, ./vendor/WebKit),
# patches, configures, builds, verifies, and packages dist/.../opencode into
# <dir>/dist/opencode-darwin-x64-mojave-baseline-local.zip.
#
# Host requirements (the BUILD machine — see README on why building ON 10.9
# itself is not feasible with these pinned 2026 toolchains):
#   - any recent macOS host, including arm64 (the OUTPUT is x86_64/10.9)
#   - git, cmake, ninja, xz, python3, nasm, a recent `bun` on PATH (build driver)
#   - Homebrew llvm@22  (or point BUN_TOOLCHAIN_LLVM at any clang/llvm 22+)
#   - a Rust nightly toolchain incl. its OWN cargo (rust-toolchain.toml pins
#     nightly-2026-09-15); the Homebrew stable cargo will NOT work
#   - network access (GitHub, npm, phracker SDK release)
#
# Overridable env:
#   BUN_REPO       dir of the bun repo (default: $WORK/bun)
#   OPENCODE_REPO  dir of the opencode repo (default: $WORK/opencode)
#   BUN_WEBKIT_PATH  optional shared WebKit source (default: $WORK/vendor/WebKit)
#   BUN_REV        bun revision to build (default: 26e7a4b369... = bun 1.4.3)
#   OPENCODE_REV   opencode revision/tag/branch (default: v1.18.32)
#   JOBS           ninja -j (default: $hw.ncpu)
#   BUN_TOOLCHAIN_LLVM/RUST/CARGO  toolchain overrides
#   MOJAVE_TARGET      deployment target (default 10.9; try 10.15 to debug)
#   MOJAVE_SDK_VERSION SDK to fetch from phracker (default 10.9)
#   MOJAVE_SDK_URL     tarball URL for the SDK (overrides the phracker default)
#   MOJAVE_SDK         exact pre-extracted SDK path (skips the download)
#   DRY_RUN=1      stop right after patching (validate steps 1-5 only)
#
# Tips: point the repo vars at existing checkouts to avoid cloning:
#   BUN_REPO=./bun OPENCODE_REPO=./opencode \
#   BUN_WEBKIT_PATH=./vendor/WebKit ./rebuild-mojave.sh
# (all source patches are idempotent — see patches/.)

set -euo pipefail

# ── where we live / what we build ──────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${WORKDIR:-$SCRIPT_DIR}"
BUN_REPO="${BUN_REPO:-$WORK/bun}"
OPENCODE_REPO="${OPENCODE_REPO:-$WORK/opencode}"
WK="${BUN_WEBKIT_PATH:-$WORK/vendor/WebKit}"
BUN_REV="${BUN_REV:-26e7a4b3690dce60d4dcd7f47a12b531deb00837}"
OPENCODE_REV="${OPENCODE_REV:-v1.18.32}"
JOBS="${JOBS:-$(sysctl -n hw.ncpu)}"
# Intel Homebrew lives in /usr/local; Apple Silicon Homebrew in /opt/homebrew.
# CI sets BUN_TOOLCHAIN_LLVM explicitly, but make the local default portable.
if [ -n "${BUN_TOOLCHAIN_LLVM:-}" ]; then
  LLVM="$BUN_TOOLCHAIN_LLVM"
elif [ -x /usr/local/opt/llvm@22/bin/clang ]; then
  LLVM=/usr/local/opt/llvm@22
else
  LLVM=/opt/homebrew/opt/llvm@22
fi
# rustup names Apple Silicon 'aarch64', while uname -m reports 'arm64'.
case "$(uname -m)" in
  arm64|aarch64) RUST_HOST=aarch64-apple-darwin ;;
  *)             RUST_HOST=x86_64-apple-darwin ;;
esac
RUST_TL="${BUN_TOOLCHAIN_RUST:-$HOME/.rustup/toolchains/nightly-2026-09-15-$RUST_HOST}"
CARGO="${BUN_TOOLCHAIN_CARGO:-$RUST_TL/bin/cargo}"
PATCHES="$SCRIPT_DIR/patches"

MOJAVE_TARGET="${MOJAVE_TARGET:-10.9}"
MOJAVE_SDK_VERSION="${MOJAVE_SDK_VERSION:-10.9}"
MOJAVE_SDK_URL="${MOJAVE_SDK_URL:-https://github.com/phracker/MacOSX-SDKs/releases/download/11.3/MacOSX${MOJAVE_SDK_VERSION}.sdk.tar.xz}"
SDK_DIR="$WORK/.sdks"
MOJAVE_SDK="${MOJAVE_SDK:-$SDK_DIR/MacOSX${MOJAVE_SDK_VERSION}.sdk}"
ZIP_OUT="$WORK/dist/opencode-darwin-x64-mojave-baseline-local.zip"

step() { printf "\n=== %s ===\n" "$*"; }
die() { printf "ERROR: %s\n" "$*" >&2; exit 1; }

# Hosted runners can hit GitHub's unauthenticated clone limits. CI supplies a
# token; use it for all GitHub git traffic and never block on a credential
# prompt. Local runs without a token simply stay anonymous.
export GIT_TERMINAL_PROMPT=0
_GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
if [ -n "$_GH_TOKEN" ]; then
  _GH_BASIC="$(printf 'x-access-token:%s' "$_GH_TOKEN" | base64 | tr -d '\n')"
  _GH_CFG_INDEX="${GIT_CONFIG_COUNT:-0}"
  export GIT_CONFIG_COUNT=$((_GH_CFG_INDEX + 1))
  export "GIT_CONFIG_KEY_${_GH_CFG_INDEX}=http.https://github.com/.extraheader"
  export "GIT_CONFIG_VALUE_${_GH_CFG_INDEX}=AUTHORIZATION: basic $_GH_BASIC"
  unset _GH_BASIC _GH_CFG_INDEX
fi
unset _GH_TOKEN

# Fetch one pinned commit with retries. Full clones are unnecessary here (and
# failed at ~50% in CI); bun's build only reads git HEAD, not tags.
git_fetch_pinned() {
  local repo="$1" rev="$2" url="$3" attempt
  if [ ! -d "$repo/.git" ]; then
    [ ! -e "$repo" ] || die "$repo exists but isn't a git checkout"
    mkdir -p "$(dirname "$repo")"
    git init -q "$repo"
    git -C "$repo" remote add origin "$url"
  fi
  for attempt in 1 2 3; do
    if git -C "$repo" fetch --depth 1 --no-tags origin "$rev"; then
      git -C "$repo" checkout --detach --force FETCH_HEAD
      return 0
    fi
    printf 'git fetch of %s failed (attempt %d/3); retrying...\n' "$rev" "$attempt" >&2
    sleep "$((attempt * 5))"
  done
  die "could not fetch $rev from $url after 3 attempts"
}

# Normalize an overridable dir var a caller may pass RELATIVE (the Tips block
# shows e.g. BUN_WEBKIT_PATH=./vendor/WebKit): resolve it
# against $WORK so it works from ANY CWD. This matters because the configure
# step re-exports BUN_WEBKIT_PATH to bun, and bun resolves a relative value
# against $BUN_REPO (its own CWD in <build.ts>), which mangles the path.
abs_to_work() {
  local v="${!1}"
  case "$v" in
    /*)  : ;;
    ~/*) v="$HOME/${v#~/}" ;;
    *)   v="$WORK/$v" ;;
  esac
  eval "$1=\"\$v\""
}

# Resolve any relative overrides now. $WORK itself may be relative only via
# WORKDIR; anchor it to SCRIPT_DIR first.
case "$WORK" in /*) : ;; *) WORK="$SCRIPT_DIR/$WORK" ;; esac
for _v in BUN_REPO OPENCODE_REPO MOJAVE_SDK; do
  abs_to_work "$_v"
done
if [ -n "${BUN_WEBKIT_PATH:-}" ]; then
  abs_to_work BUN_WEBKIT_PATH
  WK="$BUN_WEBKIT_PATH" # keep WK in sync with the normalized override
fi

# minos of a Mach-O: `vtool -show-build` (Xcode), else llvm-otool. 10.9 targets
# use LC_VERSION_MIN_MACOSX ("version 10.9"); newer targets use LC_BUILD_VERSION
# ("minos 10.9"). Both must be understood or every 10.9 gate reads as empty.
bin_minos() {
  local bin="$1" v
  if command -v vtool >/dev/null 2>&1; then
    v="$(vtool -show-build "$bin" 2>/dev/null | awk '/^ *minos/{print $2; exit} /^ *version/{print $2; exit}')"
  elif [ -x "$LLVM/bin/llvm-otool" ]; then
    v="$("$LLVM/bin/llvm-otool" -l "$bin" 2>/dev/null \
      | grep -A5 -E 'cmd LC_BUILD_VERSION|cmd LC_VERSION_MIN_MACOSX' \
      | awk '/^ *minos/{print $2; exit} /^ *version/{print $2; exit}')"
  fi
  printf '%s' "$v"
}

# Component-wise comparison; "10.9" is LOWER than "10.14" despite sorting later
# as a string. Accept when the binary's floor is not above the ceiling.
minos_le() {
  # An unreadable load command must never pass the gate.
  [ -n "$1" ] && [ -n "$2" ] \
    && [ "$(printf '%s\n%s\n' "$1" "$2" \
      | sort -t. -k1,1n -k2,2n -k3,3n | head -1)" = "$1" ]
}

# No post-10.9 libSystem symbol may be an undefined import: dyld resolves all
# of them at launch, before any runtime dlsym/fallback code can execute.
check_dyld_safe() {
  local bin="$1" sym undefs
  if ! undefs="$("$LLVM/bin/llvm-nm" -u "$bin" 2>/dev/null)"; then
    die "llvm-nm failed on $bin — cannot verify libSystem imports; refusing to guess"
  fi
  for sym in __ulock_wait2 __ulock_wait __ulock_wake \
             posix_spawn_file_actions_addchdir_np; do
    # -w avoids matching one private symbol as a substring of another.
    if printf '%s\n' "$undefs" | grep -w -- "$sym" >/dev/null; then
      die "$bin hard-references $sym — dyld would refuse to launch it on $MOJAVE_TARGET"
    fi
  done
  echo "OK: no hard post-$MOJAVE_TARGET libSystem imports in $bin"
}

# ── preflight (host tooling) ───────────────────────────────────────────────
step "Preflight"
for tool in git cmake ninja bun python3 xz nasm sysctl; do
  command -v "$tool" >/dev/null || die "missing required tool: $tool (install it first)"
done
[ -x "$LLVM/bin/clang" ]   || die "no clang at $LLVM/bin/clang (brew install llvm@22, or set BUN_TOOLCHAIN_LLVM)"
[ -x "$RUST_TL/bin/rustc" ] || die "no rust toolchain at $RUST_TL (install via rustup, or set BUN_TOOLCHAIN_RUST)"
[ -x "$CARGO" ]            || die "no cargo at $CARGO (must be the rustup NIGHTLY cargo; set BUN_TOOLCHAIN_CARGO)"
[ -d "$RUST_TL/lib/rustlib/src/rust/library" ] || die "no rust-src at $RUST_TL (run: rustup component add rust-src --toolchain nightly-2026-09-15)"
[ -d "$PATCHES" ]          || die "patches dir not found at $PATCHES (run script from the port folder)"
echo "work dir    : $WORK"
echo "bun         : $BUN_REPO @ $BUN_REV"
echo "opencode    : $OPENCODE_REPO @ $OPENCODE_REV"
echo "webkit      : $WK"
echo "macOS target: $MOJAVE_TARGET  (sdk: MacOSX${MOJAVE_SDK_VERSION}.sdk @ $MOJAVE_SDK)"
echo "jobs        : $JOBS"

# ───────────────────────────────────────────────────────────────────────────
# 1. bun source at BUN_REV (shallow fetch of the pinned commit, with retries)
# ───────────────────────────────────────────────────────────────────────────
step "bun source: $BUN_REPO"
if [ "$(git -C "$BUN_REPO" rev-parse HEAD 2>/dev/null || true)" != "$BUN_REV" ]; then
  echo "fetching oven-sh/bun @ $BUN_REV (shallow, up to 3 attempts)..."
  git_fetch_pinned "$BUN_REPO" "$BUN_REV" https://github.com/oven-sh/bun.git
fi
git -C "$BUN_REPO" log -1 --oneline

# ───────────────────────────────────────────────────────────────────────────
# 2. opencode source at OPENCODE_REV
# ───────────────────────────────────────────────────────────────────────────
step "opencode source: $OPENCODE_REPO"
if [ ! -d "$OPENCODE_REPO/.git" ]; then
  [ ! -e "$OPENCODE_REPO" ] || die "$OPENCODE_REPO exists but isn't a git checkout"
  mkdir -p "$(dirname "$OPENCODE_REPO")"
  echo "cloning anomalyco/opencode..."
  git clone https://github.com/anomalyco/opencode.git "$OPENCODE_REPO"
fi
# OPENCODE_REV may be a tag (`v1.18.32`) or a SHA. Resolve the target commit
# LOCALLY first (tag or SHA already in the object store) so a checkout already
# at the pinned rev needs NO network — the old HEAD-vs-"v1.18.32" comparison
# (SHA vs tag name) was always unequal, so it fetched + force-checked-out
# (wiping then re-applying the source patches) on every run.
OCP_TARGET="$(git -C "$OPENCODE_REPO" rev-parse --verify --quiet "$OPENCODE_REV^{commit}" 2>/dev/null || true)"
if [ -z "$OCP_TARGET" ]; then
  git -C "$OPENCODE_REPO" fetch origin "$OPENCODE_REV" 2>/dev/null \
    || git -C "$OPENCODE_REPO" fetch --tags origin
  OCP_TARGET="$(git -C "$OPENCODE_REPO" rev-parse --verify --quiet "origin/$OPENCODE_REV^{commit}" 2>/dev/null \
    || git -C "$OPENCODE_REPO" rev-parse --verify --quiet "$OPENCODE_REV^{commit}" 2>/dev/null || true)"
fi
[ -n "$OCP_TARGET" ] || die "could not resolve opencode rev $OPENCODE_REV (fetching it requires network)"
if [ "$(git -C "$OPENCODE_REPO" rev-parse --verify --quiet HEAD 2>/dev/null || true)" != "$OCP_TARGET" ]; then
  git -C "$OPENCODE_REPO" checkout --force "$OCP_TARGET"
fi
git -C "$OPENCODE_REPO" log -1 --oneline

# v1.18.x (default rev) still builds the classic `opencode` binary from
# packages/opencode (`opencode@1.18.x`); the newer packages/cli at that rev is a
# separate experiment (`lildax`). Pick the classic package when present.
if [ -d "$OPENCODE_REPO/packages/opencode" ]; then
  OCP="$OPENCODE_REPO/packages/opencode"
  OCPNAME=opencode
else
  OCP="$OPENCODE_REPO/packages/cli"
  OCPNAME=cli
fi
echo "opencode build dir : $OCP (dist prefix: $OCPNAME)"

# ───────────────────────────────────────────────────────────────────────────
# 3. WebKit source at the pinned commit
# ───────────────────────────────────────────────────────────────────────────
step "WebKit source: $WK"
PIN=$(grep -o 'WEBKIT_VERSION = "[^"]*"' "$BUN_REPO/scripts/build/deps/WebKit.ts" | cut -d'"' -f2)
PIN=${PIN#autobuild-}
[ -n "$PIN" ] || die "could not extract WEBKIT_VERSION from WebKit.ts"
echo "pinned commit: $PIN"

if [ ! -d "$WK/.git" ]; then
  if [ -e "$WK" ]; then
    die "$WK exists but is not a git checkout"
  fi
  echo "cloning oven-sh/WebKit (partial clone, blob:none; first run only)..."
  git clone --filter=blob:none --no-checkout https://github.com/oven-sh/WebKit.git "$WK"
fi

if [ "$(git -C "$WK" rev-parse HEAD 2>/dev/null || true)" != "$PIN" ]; then
  git -C "$WK" fetch --depth=1 origin "autobuild-$PIN" 2>/dev/null \
    || git -C "$WK" fetch origin "$PIN"
  git -C "$WK" checkout --detach FETCH_HEAD
fi
git -C "$WK" log -1 --oneline
# Partial-clone checkouts are created with --no-checkout: HEAD can already be at
# $PIN while the worktree is empty. Populate the worktree when the target file
# is absent.
if [ ! -f "$WK/Source/JavaScriptCore/assembler/MacroAssemblerX86_64.cpp" ]; then
  echo "worktree empty at pinned commit — populating (fetches all blobs, one-time)..."
  git -C "$WK" checkout --detach "$PIN"
fi

# ───────────────────────────────────────────────────────────────────────────
# 3b. macOS SDK — archived MacOSX10.9.sdk, x86_64, min 10.9
# ───────────────────────────────────────────────────────────────────────────
step "Acquire MacOSX${MOJAVE_SDK_VERSION}.sdk (targets $MOJAVE_TARGET)"
if [ -d "$MOJAVE_SDK/usr/include" ]; then
  echo "SDK already present: $MOJAVE_SDK"
elif [ -n "${MOJAVE_SDK_FORCE_DOWNLOAD:-}" ] || [ ! -d "$MOJAVE_SDK" ]; then
  STAGING="$SDK_DIR/.staging-${MOJAVE_SDK_VERSION}-$$"
  rm -rf "$STAGING"
  mkdir -p "$SDK_DIR" "$STAGING"
  echo "fetching MacOSX${MOJAVE_SDK_VERSION}.sdk from $MOJAVE_SDK_URL"
  curl -fL --retry 3 "$MOJAVE_SDK_URL" -o "$STAGING/sdk.tar.xz" \
    || die "SDK download failed; set MOJAVE_SDK=<path> to a pre-extracted SDK"
  tar -xJf "$STAGING/sdk.tar.xz" -C "$STAGING" \
    || die "could not extract $STAGING/sdk.tar.xz"

  EXTRACTED="$STAGING/MacOSX${MOJAVE_SDK_VERSION}.sdk"
  if [ ! -d "$EXTRACTED/usr/include" ]; then
    # Some SDK tarballs nest the directory under SDKs/. Search a shallow tree
    # rather than assuming the archive layout.
    EXTRACTED="$(find "$STAGING" -maxdepth 3 -type d \
      -name "MacOSX${MOJAVE_SDK_VERSION}.sdk" -print -quit)"
  fi
  [ -n "$EXTRACTED" ] && [ -d "$EXTRACTED/usr/include" ] \
    || die "SDK tarball did not contain a usable MacOSX${MOJAVE_SDK_VERSION}.sdk"

  rm -rf "$MOJAVE_SDK"
  mv "$EXTRACTED" "$MOJAVE_SDK"
  rm -rf "$STAGING"
fi
echo "SDK: $MOJAVE_SDK"
ls "$MOJAVE_SDK" >/dev/null

# WebKit's CMake reads SDKSettings.json unconditionally; the archived 10.9 SDK
# only ships SDKSettings.plist. Generate the sidecar if it is missing.
python3 "$SCRIPT_DIR/kit/sdksettings-json.py" "$MOJAVE_SDK" --arch x86_64

# Rust build scripts / proc-macros are HOST binaries even in a target build.
# Keep them on the unwrapped LLVM compilers; CC/CXX/clang++ below are
# x86_64/10.9 wrappers. CI sets these explicitly; a local run derives them
# from the real LLVM install before $LLVM is replaced by the wrapper root.
: "${BUN_HOST_CC:=$LLVM/bin/clang}"
: "${BUN_HOST_CXX:=$LLVM/bin/clang++}"
export BUN_HOST_CC BUN_HOST_CXX
echo "host clang   : $BUN_HOST_CC / $BUN_HOST_CXX"

# CI supplies x86_64-targeted clang wrappers. Create the same ones for direct
# local runs so clang++ also force-includes <machine/_types.h>: LLVM 22's libc++
# expects __darwin_mbstate_t from there before the old SDK's _mbstate_t.h.
if [ -f "$LLVM/bin/clang" ] \
   && head -1 "$LLVM/bin/clang" 2>/dev/null | grep -q '^#!/bin/sh$' \
   && grep -q -- '--target=x86_64-apple-macosx10.9' "$LLVM/bin/clang" 2>/dev/null; then
  echo "using existing x86_64 clang wrappers: $LLVM"
else
  REAL="$LLVM"
  WRAP_ROOT="$WORK/x86-toolchain"
  WRAP="$WRAP_ROOT/bin"
  mkdir -p "$WRAP"
  for tool in "$REAL"/bin/*; do
    [ -f "$tool" ] || [ -L "$tool" ] || continue
    name="$(basename "$tool")"
    [ "$name" = clang ] && continue
    [ "$name" = clang++ ] && continue
    ln -sf "$tool" "$WRAP/$name"
  done
  for name in clang clang++; do
    extra=""
    [ "$name" = clang++ ] && extra=' -include machine/_types.h'
    printf '%s\n' \
      '#!/bin/sh' \
      "exec \"$REAL/bin/$name\" --target=x86_64-apple-macosx10.9 -isysroot \"$MOJAVE_SDK\" -mmacosx-version-min=10.9$extra \"\$@\"" \
      > "$WRAP/$name"
    chmod +x "$WRAP/$name"
  done
  LLVM="$WRAP_ROOT"
  echo "created x86_64 clang wrappers: $LLVM"
fi

# ───────────────────────────────────────────────────────────────────────────
# 4. Patch WebKit so no-AVX Darwin x86_64 is supported (the reply-time SIGILL
#    on AVX-less Macs). patches/00-webkit-avx.py — see its docstring.
# ───────────────────────────────────────────────────────────────────────────
step "Patch WebKit (Darwin AVX hardcodes → real CPUID probe + legacy SDK compat)"
WKSRC="$WK/Source/JavaScriptCore/assembler/MacroAssemblerX86_64.cpp"
[ -f "$WKSRC" ] || die "MacroAssemblerX86_64.cpp not found at $WKSRC"
python3 "$PATCHES/00-webkit-avx.py" "$WKSRC"
# Older SDKs do not declare mach_vm_offset_t where MACH_VM_MAX_ADDRESS uses it
# (see the patch docstring) — without this, whole classes of TUs fail.
python3 "$PATCHES/01-webkit-sdk105-mach-vm.py" \
  "$WK/Source/WTF/wtf/Packed.h" \
  "$WK/Source/WTF/wtf/Platform.h" \
  "$WK/Source/bmalloc/bmalloc/BPlatform.h"
# <mach/vm_page_size.h> is newer than 10.9. This WebKit uses it only for
# vm_kernel_page_size on ARM, which the x86_64 build never calls.
python3 "$PATCHES/51-webkit-no-vm-page-size-header.py" \
  "$WK/Source/bmalloc/bmalloc/VMAllocate.h"
# CommonCrypto's random API and qos_class_t both arrived after 10.9. Keep
# bmalloc on its /dev/urandom seed path and drop the optional scavenger QoS
# calls instead of hard-importing symbols 10.9's dyld cannot resolve.
python3 "$PATCHES/52-webkit-no-commoncrypto-error-header.py" \
  "$WK/Source/bmalloc/bmalloc/CryptoRandom.cpp"
python3 "$PATCHES/53-webkit-no-qos-class-legacy-sdk.py" \
  "$WK/Source/bmalloc/bmalloc/bmalloc.h" \
  "$WK/Source/bmalloc/bmalloc/bmalloc.cpp" \
  "$WK/Source/bmalloc/libpas/src/libpas/pas_scavenger.h" \
  "$WK/Source/bmalloc/libpas/src/libpas/pas_scavenger.c"
# WTF enables HAVE_QOS_CLASSES for all COCOA and calls CCRandomGenerateBytes
# on all Darwin builds; both are 10.10+ APIs. Keep their portable fallbacks.
python3 "$PATCHES/54-wtf-no-qos-no-commonrandom.py" \
  "$WK/Source/WTF/wtf/PlatformHave.h" \
  "$WK/Source/WTF/wtf/RandomDevice.cpp"
# os_unfair_lock/<os/lock.h> are 10.12+. Keep libpas on pthread_mutex and
# stop WTF's feature probe from re-enabling UnfairLock in 10.9 builds.
python3 "$PATCHES/55-webkit-no-os-unfair-lock-legacy-sdk.py" \
  "$WK/Source/bmalloc/libpas/src/libpas/pas_lock.h" \
  "$WK/Source/WTF/wtf/PlatformEnableCocoa.h"
# Host `mig` preprocesses the 10.9 Mach defs as arm64 on an arm64 runner, but
# those defs only know i386/x86_64. Pass the configured cross arch explicitly.
python3 "$PATCHES/57-webkit-mig-x86-64-arch.py" \
  "$WK/Source/WTF/wtf/PlatformJSCOnly.cmake" \
  "$WK/Source/WTF/wtf/PlatformCocoa.cmake"
# CMAKE_SYSTEM_PROCESSOR is the host (arm64) on macos-latest. WebKit uses it
# to choose offlineasm's backend, so an x86_64 cross-build asked the offset
# extractor for ARM64 magic values and aborted. Prefer the explicit single
# CMAKE_OSX_ARCHITECTURES value for WTF_CPU_* detection.
python3 "$PATCHES/61-webkit-offlineasm-target-arch.py" \
  "$WK/Source/cmake/WebKitCommon.cmake"
# Recaulk (MIT) supplies our os/log.h shim and its disabled-logging C entry
# points; 10.9's SDK has no unified logging headers at all.
python3 "$PATCHES/62-recaulk-os-log.py" \
  "$WK" "$PATCHES"
# task_vm_info.phys_footprint arrived after 10.9; use resident_size there.
python3 "$PATCHES/58-webkit-no-phys-footprint-legacy-sdk.py" \
  "$WK/Source/WTF/wtf/AvailableMemory.cpp" \
  "$WK/Source/WTF/wtf/cocoa/MemoryFootprintCocoa.cpp" \
  "$WK/Source/WTF/wtf/cocoa/MemoryPressureHandlerCocoa.mm"
# WTF's wall clock used clock_gettime/CLOCK_REALTIME, and three now() methods
# used the 10.12+ continuous/approximate Mach clocks. Use gettimeofday and
# mach_absolute_time below those SDK floors; modern targets stay unchanged.
python3 "$PATCHES/60-webkit-current-time-legacy-clocks.py" \
  "$WK/Source/WTF/wtf/CurrentTime.cpp"
# CPUTimePOSIX used 10.12+'s clock_gettime/CLOCK_THREAD_CPUTIME_ID, and
# FileSystemPOSIX used 10.10+'s mkostemp. Use Mach thread_basic_info and
# mkstemp + FD_CLOEXEC on 10.9; modern targets keep the original fast paths.
python3 "$PATCHES/63-webkit-legacy-posix-thread-cpu-and-mkostemp.py" \
  "$WK/Source/WTF/wtf/posix/CPUTimePOSIX.cpp" \
  "$WK/Source/WTF/wtf/posix/FileSystemPOSIX.cpp"
# JSCOnly defaults ENABLE_API_TESTS=ON on non-Windows → gtest+TestWebKitAPI in
# the graph, and both trip bun's release-build <iostream> ban. bun links none
# of the test targets, so force the option off (see the patch docstring).
python3 "$PATCHES/02-webkit-jsconly-no-api-tests.py" \
  "$WK/Source/cmake/OptionsJSCOnly.cmake"
# CorpseExportsTrie.cpp uses EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER, which older
# SDK mach-o/loader.h files do not define (added in a newer SDK).
python3 "$PATCHES/03-webkit-sdk105-export-flags.py" \
  "$WK/Source/JavaScriptCore/corpse/CorpseExportsTrie.cpp"
# RemoteInspectorSocketPOSIX.cpp uses MSG_NOSIGNAL, absent from older SDK
# sys/socket.h; fall back to 0 (WebKit's own precedent).
python3 "$PATCHES/04-webkit-sdk105-msg-nosignal.py" \
  "$WK/Source/JavaScriptCore/inspector/remote/socket/posix/RemoteInspectorSocketPOSIX.cpp"
# JSC Intl/Temporal needs ICU-72+ symbols that an old system libicucore lacks;
# the jsc dev shell is build-only (opencode links Bun's own ICU), so allow
# unresolved symbols in the shell links.
python3 "$PATCHES/05-webkit-jsc-shell-icu.py" \
  "$WK/Source/JavaScriptCore/shell/CMakeLists.txt"
# -march=nehalem makes simdutf compile its scalar fallback kernel OUT, so
# runtime dispatch on an SSE4.1 CPU (Core 2 / Penryn) lands on
# unsupported_implementation -- validate_* false, every length 0, and
# to_well_formed_utf16 writing NOTHING, which is what made
# String.prototype.toWellFormed return uninitialized memory on the T9300.
# Patches 29-32 only rewire bun's own call sites; WTF's 35 sit underneath
# nearly every JSC string operation. Fix it in the library.
python3 "$PATCHES/33-webkit-simdutf-keep-fallback.py" \
  "$WK/Source/WTF/wtf/simdutf/simdutf_impl.cpp.h"

# ───────────────────────────────────────────────────────────────────────────
# 5. Patch opencode: build.ts self-embed + nullish-safe reference sort.
# ───────────────────────────────────────────────────────────────────────────
step "Patch opencode (build.ts OPENCODE_BUN_TARGET + nullish-safe sorts + vendor native overrides)"
OBSRC="$OCP/script/build.ts"
[ -f "$OBSRC" ] || die "build.ts not found at $OBSRC"
python3 "$PATCHES/10-opencode-build-target.py" "$OBSRC"
# Patch 11 resolves its own candidate paths from the repo root because the
# reference file moved between opencode revisions. Passing individual files
# here used an older interface and silently broke this stage on v2.
python3 "$PATCHES/11-opencode-nullish-sort.py" "$OPENCODE_REPO"

# The TUI's two native payloads. opencode embeds them as bunfs assets straight
# from npm, and both carry load-command floors newer than 10.9:
#   libopentui.dylib  minos 13.0  (upstream Zig target was left unpinned)
#   watcher.node      minos 10.15 (@parcel/watcher 2.5.1)
# dyld refuses to load either on Mavericks. For libopentui specifically this is NOT
# an AVX problem -- that library is baseline-era code with zero AVX
# instructions. (A *different* payload, fff, does have AVX-512; see patch 37
# below.) The "CPU lacks AVX support" line in the crash report is bun's crash
# handler annotating any crash on a non-AVX CPU, not a diagnosis. See patches/34
# for the full correction.
python3 "$PATCHES/35-opencode-vendor-native-overrides.py" "$OBSRC"

# libopentui: pin the deployment target in the upstream Zig build. Applied to
# the opentui checkout rebuild-libopentui.sh builds from. A no-op when that
# script has not been run, since it applies the same patch itself.
if [ -n "${OPENTUI_SRC:-}" ] && [ -f "$OPENTUI_SRC/packages/core/src/zig/build.zig" ]; then
  python3 "$PATCHES/34-opentui-macos-target-floor.py" \
    "$OPENTUI_SRC/packages/core/src/zig/build.zig"
fi

# fff: gate the native addon behind a real AVX-512 CPU probe.
#
# A third payload, and a genuine AVX-512 problem: @ff-labs/fff-bin-darwin-x64/
# libfff_c.dylib has 8,884 VEX instructions, 2,018 %zmm register references and
# opmask forms such as `kmovw %r9d, %k1` -- compiled for AVX-512, which a
# Penryn has neither of.
#
# It did NOT produce the SIGILL the target reported. That crash was SSE4.2, in
# the main executable, not AVX in a payload -- see patch 38. No fff payload was
# loaded in the crashing process at all. So this patch is a protection against a
# real latent fault, not a fix for an observed one, and it should be described
# that way: it has never been exercised on the target hardware.
#
# It escapes every existing check because @ff-labs/fff-bun's isAvailable()
# answers "can I dlopen this?", and dlopen does not execute code. So it returns
# true, opencode selects the fff layer, and the first real call raises SIGILL --
# a hardware trap, which no try/catch can intercept.
#
# The patch asks the CPU instead. Where AVX-512 is absent the addon is never
# loaded and opencode uses its ripgrep search path, the fallback it already has.
#
# $OBSRC is the build.ts FILE (patches 10 and 35 both edit that file), so it is
# not a base to hang a directory off. The fff sources live under $OPENCODE_REPO,
# the same base line 324 uses for packages/core. Appending to $OBSRC produced
# ".../script/build.ts/packages/core/src/filesystem", which does not exist.
python3 "$PATCHES/37-fff-avx512-cpu-gate.py" "$OPENCODE_REPO/packages/core/src/filesystem"

# ───────────────────────────────────────────────────────────────────────────
# 5c. Patch bun for the Mavericks target: build flags (config.ts) + futex
#     (Futex.rs) so OS X 10.9 can actually load and run the binary, plus
#     ICU-header include path + libc++ floor warning for old SDKs,
#     sqlite constants the old SDK header lacks, the bundled-ICU link,
#     runtime-resolved preadv/pwritev (macOS 11 syscalls), the spawn
#     cwd action (macOS 10.15-only syscall), and the scalar simdutf
#     fallbacks for pre-SSE4.2 CPUs (the no-AVX Macs this port targets) --
#     both the bun-simdutf.cpp endpoints and the direct simdutf:: call sites
#     in bun's C++ bindings (atob/btoa, Buffer base64+latin1+hex, buffer
#     .transcode, decodeURIComponent, TextEncoder/TextDecoder, toWellFormed,
#     X.509 parsing).
# ───────────────────────────────────────────────────────────────────────────
step "Patch bun (Mavericks flags + host Rust tools + ISA floor + runtime ulock fallbacks + ICU include + libc++ floor + sqlite + bundled ICU + preadv/pwritev + spawn cwd + simdutf fallback + SimdutfSafe call sites)"
python3 "$PATCHES/20-bun-macos-flags.py" "$BUN_REPO/scripts/build/config.ts"
# Cargo build scripts and proc-macros are host binaries; on an arm64 runner
# they must not be linked by the x86_64/10.9 clang wrappers.
python3 "$PATCHES/50-bun-rust-host-toolchain.py" \
  "$BUN_REPO/scripts/build/tools.ts" \
  "$BUN_REPO/scripts/build/rust.ts"
# libarchive's static config.h enabled 10.10-only *at APIs for every POSIX
# target; on 10.9 that is an undeclared function and a hard dyld import.
python3 "$PATCHES/56-bun-libarchive-no-at-apis-legacy-sdk.py" \
  "$BUN_REPO/scripts/build/deps/libarchive.ts"
# c-ares also got HAVE_CLOCK_GETTIME_MONOTONIC for every POSIX target. The
# 10.9 SDK declares neither clock_gettime nor CLOCK_MONOTONIC, so leave c-ares
# on its gettimeofday fallback instead of hard-importing a 10.10+ symbol.
python3 "$PATCHES/59-bun-cares-no-clock-gettime-legacy-sdk.py" \
  "$BUN_REPO/scripts/build/deps/cares.ts"
# BoringSSL selects getentropy() for macOS, but 10.9 does not have it. Register
# a post-fetch dependency patch that backs it with /dev/urandom on 10.9 only.
python3 "$PATCHES/64-bun-boringssl-legacy-getentropy.py" "$BUN_REPO"
# os_unfair_lock/<os/lock.h> are 10.12+; on 10.9 use Bun's 4-byte FutexImpl
# mutex for loop_data.h/Mutex.rs and emit bun_macos_legacy_lock in rust.ts.
python3 "$PATCHES/65-bun-legacy-apple-unfair-lock.py" \
  "$BUN_REPO/packages/bun-usockets/src/internal/loop_data.h" \
  "$BUN_REPO/src/threading/Mutex.rs" \
  "$BUN_REPO/src/uws_sys/InternalLoopData.rs" \
  "$BUN_REPO/scripts/build/rust.ts"
# IP_RECVTOS/IPV6_RECVTCLASS may be absent from the 10.9 SDK headers.
python3 "$PATCHES/66-bun-bsd-no-ip-recvtos-legacy-sdk.py" \
  "$BUN_REPO/packages/bun-usockets/src/bsd.c"
# kevent64 flags and mach_msg voucher field missing from 10.9 SDK.
python3 "$PATCHES/67-bun-kqueue-legacy-kevent64-flags.py" \
  "$BUN_REPO/packages/bun-usockets/src/eventing/epoll_kqueue.c"
python3 "$PATCHES/21-bun-futex-ulock-wait2.py" \
  "$BUN_REPO/src/sys/lib.rs" \
  "$BUN_REPO/src/threading/Futex.rs"
python3 "$PATCHES/22-bun-webkit-icu-include.py" \
  "$BUN_REPO/scripts/build/deps/webkit.ts"
python3 "$PATCHES/23-bun-flags-libcxx-floor.py" \
  "$BUN_REPO/scripts/build/flags.ts"
# 38 is the ISA floor, and it is the one that actually SIGILLed the target:
# -march=nehalem defined __SSE4_2__, so llhttp.c and picohttpparser.c compiled
# _mm_cmpestri into their HTTP header scan and the T9300 died on its first
# request. It self-verifies by recompiling both parsers at the new floor and
# asserting zero SSE4.2-class instructions, with a positive control at
# -march=nehalem so a blind census can never report itself as a pass.
python3 "$PATCHES/38-bun-march-floor-penryn.py" \
  "$BUN_REPO/scripts/build/flags.ts"
# WebKit's Apple CMake auto-enables two Swift prototype features when host
# swiftc supports them. JSCOnly does not use either, and arm64 Xcode swiftc
# cannot load a stdlib for a 10.9 SDK, so turn them off at the source.
python3 "$PATCHES/49-bun-webkit-no-swift.py" \
  "$BUN_REPO/scripts/build/deps/webkit.ts"
python3 "$PATCHES/24-bun-sqlite-consts.py" \
  "$BUN_REPO/src/jsc/bindings/sqlite/lazy_sqlite3.h"
python3 "$PATCHES/25-bun-darwin-bundled-icu.py" \
  "$BUN_REPO/scripts/build/bun.ts"
python3 "$PATCHES/26-bun-binary-expectations-icu.py" \
  "$BUN_REPO/scripts/build/binary-expectations.ts"
python3 "$PATCHES/27-bun-sys-preadv-pwritev.py" \
  "$BUN_REPO/src/sys/lib.rs"
python3 "$PATCHES/28-bun-spawn-addchdir-np.py" \
  "$BUN_REPO/src/spawn_sys/posix_spawn.rs"
python3 "$PATCHES/29-bun-simdutf-scalar-fallback.py" \
  "$BUN_REPO/src/simdutf_sys/bun-simdutf.cpp"
python3 "$PATCHES/30-bun-simdutf-cpp-surface.py" \
  "$BUN_REPO/src/simdutf_sys/bun-simdutf.cpp"
python3 "$PATCHES/31-bun-simdutfsafe-shim.py" \
  "$BUN_REPO/src/jsc/bindings/SimdutfSafe.h"
python3 "$PATCHES/32-bun-simdutfsafe-callers.py" "$BUN_REPO"

# Patches 30-32 are the ones most likely to be re-run or hand-edited, and a
# half-applied set is silent breakage: the shim exists but a call site still
# calls simdutf:: directly, which on the target CPU answers OTHER/false/0.
# So prove idempotency and tamper-refusal here, before anything is compiled.
if [ "${SKIP_PATCH_SELFTEST:-0}" != "1" ]; then
  step "Self-test patches 30/31/32 (idempotency + tamper refusal)"
  BUN_REPO="$BUN_REPO" python3 "$SCRIPT_DIR/verify-simdutf-patches.py" \
    || die "verify-simdutf-patches.py failed -- do not build from this tree"
fi

# DRY_RUN=1 stops after the patches for quick validation.
if [ "${DRY_RUN:-0}" = "1" ]; then
  echo "DRY_RUN: stopping after patches (WebKit AVX + opencode + bun Mavericks ready)"
  exit 0
fi

# ───────────────────────────────────────────────────────────────────────────
# 5e. Build the bundled static ICU (74.2). The system icucore on old macOS
#     cannot supply the ICU-72+ API surface the WebKit build (compiled
#     against unicode 74.2 headers) references, and an old SDK's own ICU is
#     too old even to link. So we build the ICU version the headers
#     describe, statically with data-in-library, and point bun at it.
# ───────────────────────────────────────────────────────────────────────────
step "Build bundled ICU 74.2 (system icucore lacks ICU-72+ symbols)"
MOJAVE_SDK="$MOJAVE_SDK" BUN_TOOLCHAIN_LLVM="$LLVM" \
  "$SCRIPT_DIR/build-icu-mojave.sh" || die "bundled ICU build failed"
ICU_ROOT="$WORK/.icu-74.2"

# ───────────────────────────────────────────────────────────────────────────
# 6. Configure bun with the local patched WebKit, an old SDK, target 10.9
# ───────────────────────────────────────────────────────────────────────────
step "Configure bun (--webkit=local, sdk=$MOJAVE_SDK_VERSION, minos=$MOJAVE_TARGET)"
cd "$BUN_REPO"
export BUN_TOOLCHAIN_LLVM="$LLVM"
export BUN_TOOLCHAIN_RUST="$RUST_TL"
export BUN_TOOLCHAIN_CARGO="$CARGO"
export BUN_WEBKIT_PATH="$WK"
export MACOSX_DEPLOYMENT_TARGET="$MOJAVE_TARGET"
export BUN_MIN_OSX_DEPLOYMENT_TARGET="$MOJAVE_TARGET"
export BUN_MACOS_ICU_ROOT="$ICU_ROOT"
# --arch=x64 is essential on an arm64 host: bun derives its target arch from
# the host by default, which selects ARM source lists and -mcpu=apple-m1 even
# though the clang wrappers force an x86_64 target. Make bun's own config
# agree with the wrappers and with patch 38's -march=penryn floor.
bun scripts/build.ts --profile=release --lto=off --webkit=local \
  --arch=x64 \
  --osx-deployment-target="$MOJAVE_TARGET" --macos-sdk="$MOJAVE_SDK" \
  --configure-only

# Refuse to compile a hand-edited or stale configuration: anything containing
# the ARM CPU flag while the wrappers target x86_64 will die in WebKit's CMake
# try-compile (clang: unsupported option '-mcpu=' for x86_64).
if grep -Fq -- '-mcpu=apple-m1' build/release/build.ninja; then
  die "configured build still contains -mcpu=apple-m1; bun must be configured with --arch=x64"
fi
if ! grep -Fq -- '-march=penryn' build/release/build.ninja; then
  die "configured build does not contain -march=penryn; the Penryn ISA floor was lost"
fi

# WebKit stamps its identity vars (CMAKE_OSX_SYSROOT, PORT, ...) in a
# `.webkit-config-stamp` OUTSIDE the cmake cache and refuses to proceed when a
# stamped value differs from the cache ("Delete the build directory and
# reconfigure"). `cmake --fresh` clears the cache but NOT the stamp, so a
# no-AVX checkout whose build/release was configured against the HOST SDK
# keeps failing. Drop the stale build dir when its stamped sysroot isn't ours.
WK_STAMP="$BUN_REPO/build/release/deps/WebKit/.webkit-config-stamp"
if [ -f "$WK_STAMP" ]; then
  STAMP_SYSROOT="$(grep '^CMAKE_OSX_SYSROOT=' "$WK_STAMP" | head -1 | cut -d= -f2-)"
  if [ "$STAMP_SYSROOT" != "$MOJAVE_SDK" ]; then
    echo "WebKit identity stamp SYSROOT differs ($STAMP_SYSROOT != $MOJAVE_SDK): removing stale build dir"
    rm -rf "$(dirname "$WK_STAMP")"
  fi
fi

step "Build bun (ninja -C build/release -j$JOBS)"
ninja -C build/release -j "$JOBS"

# ───────────────────────────────────────────────────────────────────────────
# 7. Verify the fix(es) are IN the linked binary
# ───────────────────────────────────────────────────────────────────────────
step "Verify bun embeds the patched WebKit + Mavericks target"
BP="$BUN_REPO/build/release/bun-profile"
if [ -f "$BP" ]; then
  ADDR=$("$LLVM/bin/llvm-nm" "$BP" | awk '/ [Tt] .*collectCPUFeatures/ && !addr { addr=$1 } END { if (addr) print "0x" addr }')
  if [ -n "$ADDR" ]; then
    "$LLVM/bin/llvm-objdump" -d --start-address="$ADDR" "$BP" > "$WORK/bun-verify.dis" 2>/dev/null
    if grep -q xgetbv "$WORK/bun-verify.dis"; then
      echo "OK: collectCPUFeatures uses xgetbv (real AVX probe) -> Darwin hardcode gone"
    else
      echo "WARNING: xgetbv not found in collectCPUFeatures — the fix may be missing!" >&2
    fi
  else
    echo "WARNING: collectCPUFeatures symbol not found; skipping binary check" >&2
  fi
  check_dyld_safe "$BP"
  # patch 29: the scalar simdutf fallback must be linked in. The one-time stub
  # probe (simdutf_is_stub) and the scalar base64 decoder keep standalone
  # symbols; the small validators inline into the simdutf__* wrappers.
  SCSYM=$("$LLVM/bin/llvm-nm" "$BP" 2>/dev/null | grep -c 'simdutf_is_stub\|scalar_base64_to_binary_safe' || true)
  if [ "$SCSYM" -ge 3 ]; then
    echo "OK: scalar simdutf fallback present in binary (simdutf_is_stub probe + scalar decoder, $SCSYM symbols)"
  else
    echo "ERROR: scalar simdutf fallback missing from binary ($SCSYM symbols) — patch 29 not linked; pre-SSE4.2 CPUs would hit the unsupported stub!" >&2
    exit 1
  fi
  # patch 29 smoke: base64 round-trip through the JS Buffer codec (exercises the
  # simdutf__base64_* wrappers; the fallback path itself is validated by the
  # differential harness and on the target hardware).
  if ! "$BP" -e 'const s="Hello, Mavericks!";const e=Buffer.from(s).toString("base64");if(Buffer.from(e,"base64").toString()!==s)throw new Error("base64 round-trip failed");process.stdout.write("b64:"+e+"\n")'; then
    echo "ERROR: bun base64 smoke test failed (see output above)" >&2
    exit 1
  fi
  # patch 33: simdutf's scalar fallback kernel must be COMPILED IN. The
  # implementation's ctor string only exists if the kernel was built; without it
  # a pre-SSE4.2 CPU resolves to unsupported_implementation, whose
  # to_well_formed_utf16 writes nothing and whose length functions return 0.
  FBDESC=$(strings -a "$BP" | grep -cF "Generic fallback implementation" || true)
  if [ "$FBDESC" -ge 1 ]; then
    echo "OK: simdutf scalar fallback kernel linked in ($FBDESC sites) — pre-SSE4.2 CPUs get a kernel, not the unsupported stub"
  else
    echo "ERROR: simdutf fallback kernel absent from the binary — the ISA floor compiled it out (patch 33 missing?). Do NOT blame a specific -march here: the floor is now -march=penryn (patch 38), which makes this MORE likely to be present, not less, so a failure here means patch 33 is genuinely not linked." >&2
    exit 1
  fi
  # ...and it must be REACHABLE, which no link check can see. SIMDUTF_FORCE_
  # IMPLEMENTATION is simdutf's own dispatch hook, so this runs the scalar path
  # on THIS build host — the same code the T9300 will select. toWellFormed is
  # the canary: the stub leaves the caller's buffer completely untouched.
  WF_GOOD=61efbfbd62
  WF_DEF=$("$BP" -e 'process.stdout.write("a\ud800b".toWellFormed())' | od -An -tx1 | tr -d ' \n')
  WF_FB=$(SIMDUTF_FORCE_IMPLEMENTATION=fallback "$BP" -e 'process.stdout.write("a\ud800b".toWellFormed())' | od -An -tx1 | tr -d ' \n')
  if [ "$WF_DEF" != "$WF_GOOD" ]; then
    echo "ERROR: toWellFormed is already wrong on the default path (got $WF_DEF, want $WF_GOOD)" >&2
    exit 1
  fi
  if [ "$WF_FB" != "$WF_GOOD" ]; then
    echo "ERROR: forcing simdutf's fallback implementation changes toWellFormed (got $WF_FB, want $WF_GOOD) — the kernel is not equivalent" >&2
    exit 1
  fi
  echo "OK: toWellFormed identical with SIMDUTF_FORCE_IMPLEMENTATION=fallback (scalar kernel reachable and correct)"
  # patches 30-32: every extern "C" endpoint the shim's inline wrappers call must
  # be linked. The list is derived from the shim itself, so it cannot drift; a
  # stale or mismatched object file would leave one undefined and the link would
  # already have failed, but checking it here names the culprit instead.
  # patches 30-32: every shim endpoint that a rewired call site actually reaches
  # must be linked. Both lists are derived from the sources (the 11 files patch 32
  # rewires), so they cannot drift. A missing one would already have failed the
  # link; checking here names the culprit instead of leaving a stale-object
  # mystery. Endpoints the shim declares but no call site uses are legitimately
  # dead-stripped, so they are not required.
  MISSING="$("$LLVM/bin/llvm-nm" "$BP" 2>/dev/null | python3 -c '
import pathlib, re, sys
root = pathlib.Path(sys.argv[1])

# Map each SimdutfSafe wrapper to the endpoint it calls. The mapping is NOT just a
# name prefix (binary_to_base64 forwards to simdutf__base64_encode, the endpoint
# patch 29 already had), so read it out of the wrappers themselves.
wrapper_to_endpoint = {}
name, chunk, depth, opened = None, [], 0, False
for line in (root / "src/jsc/bindings/SimdutfSafe.h").read_text().splitlines():
    if name is None:
        m = re.match(r"\s*inline\b.*?\b(\w+)\s*\(", line)
        if not m:
            continue
        name, chunk, depth, opened = m.group(1), [], 0, False
    chunk.append(line)
    depth += line.count("{") - line.count("}")
    if "{" in line:
        opened = True
    if opened and depth <= 0:
        for e in re.findall(r"\b(simdutf__\w+)\s*\(", "\n".join(chunk)):
            wrapper_to_endpoint[name] = e
        name = None

# The files patch 32 rewires, per its own pinned SITES map.
ns = {}
p32 = pathlib.Path(sys.argv[2])
exec(compile(p32.read_text().split("ROOT = pathlib.Path(sys.argv[1])")[0], "p32", "exec"), ns)
used, unknown = set(), set()
for rel in ns["SITES"]:
    for m in re.findall(r"\bSimdutfSafe::(\w+)\s*\(", (root / rel).read_text()):
        (used.add(wrapper_to_endpoint[m]) if m in wrapper_to_endpoint else unknown.add(m))

present = set(re.findall(r"_(simdutf__\w+)$", sys.stdin.read(), re.M))
if unknown:
    sys.stderr.write("ERROR: call sites use SimdutfSafe wrappers absent from the shim: %s\n"
                     % " ".join(sorted(unknown)))
print(len(used), " ".join(sorted(used - present)))
' "$BUN_REPO" "$PATCHES/32-bun-simdutfsafe-callers.py")"
  NSCAL=$(echo "$MISSING" | awk '{print $1}')
  MISSING=$(echo "$MISSING" | cut -d' ' -f2-)
  if [ -n "$MISSING" ]; then
    echo "ERROR: simdutf shim endpoints declared+called by SimdutfSafe.h but not linked:$MISSING" >&2
    exit 1
  fi
  echo "OK: all $NSCAL simdutf shim endpoints linked"
  # patches 30-32 behavioural check across every surface the shim backs.
  if ! "$BP" "$SCRIPT_DIR/selftest/smoke.mjs" > "$WORK/smoke.log" 2>&1; then
    echo "ERROR: bun simdutf smoke test failed:" >&2
    grep -E '^(FAIL|[0-9]+ SMOKE)' "$WORK/smoke.log" >&2 || tail -20 "$WORK/smoke.log" >&2
    exit 1
  fi
  echo "OK: $(grep -c '^ok' "$WORK/smoke.log") simdutf smoke checks passed"
  # Record the differential-corpus hash so a forced-scalar build can be compared
  # against this one (see FORCE_SCALAR_SELFTEST below).
  "$BP" "$SCRIPT_DIR/selftest/diffcorpus.mjs" | tee "$WORK/diffcorpus.log"
  MINOS="$(bin_minos "$BP")"
  echo "bun-profile minos: ${MINOS:-unknown} (want <= $MOJAVE_TARGET)"
  minos_le "$MINOS" "$MOJAVE_TARGET" \
    || echo "WARNING: minos check failed on bun-profile" >&2
fi
"$BUN_REPO/build/release/bun" --version

# ───────────────────────────────────────────────────────────────────────────
# 7b. Optional: prove the scalar fallback in situ.
#
#     On any AVX-capable build host simdutf's runtime dispatch finds a real
#     implementation, so simdutf_is_stub() is false and NONE of the scalar code
#     added by patches 29-32 executes. The only place it runs for real is the
#     target CPU. This step closes that gap: rebuild just bun-simdutf.cpp with
#     BUN_SIMDUTF_HARNESS_FORCE_SCALAR (which pins simdutf_is_stub() to true),
#     relink to a scratch binary, and require the 18 MB differential corpus to
#     hash identically to the shipping build.
#
#     The relink is driven by selftest/force-scalar-build.py rather than by
#     ninja, and that is load-bearing. Swapping the .o and re-running ninja
#     makes ninja consider the object stale and recompile it from source
#     *without* the define, so you get a byte-identical second copy of the
#     shipping binary and the "differential" test trivially passes. The helper
#     compiles from ninja's own recorded flags, links from ninja's own expanded
#     response file, and refuses to continue unless the object and the linked
#     binary both measurably differ from their baselines. It never writes to the
#     build tree, so there is nothing to restore.
#
#     Costs one recompile plus one link, so it is opt-in.
# ───────────────────────────────────────────────────────────────────────────
if [ "${FORCE_SCALAR_SELFTEST:-0}" = "1" ]; then
  step "Forced-scalar differential selftest (recompiles bun-simdutf.cpp, relinks once)"
  SCALAR_BIN="$WORK/bun-profile.scalar"

  python3 "$SCRIPT_DIR/selftest/force-scalar-build.py" \
    --build-dir "$BUN_REPO/build/release" --out "$SCALAR_BIN" \
    || die "forced-scalar build failed its own sanity gates -- see above"

  # Gate 3, asserted here too: the corpus is only meaningful if the scalar path
  # is genuinely the one running. Verify the shipped dispatch branch is gone
  # from the forced build's hot path rather than trusting the define alone.
  if "$LLVM/bin/llvm-objdump" \
        --disassemble-symbols='_simdutf__validate_ascii_with_errors' \
        --no-show-raw-insn "$SCALAR_BIN" 2>/dev/null \
      | grep -q 'simdutf_is_stub'; then
    echo "ERROR: the forced-scalar binary still branches on simdutf_is_stub()." >&2
    echo "       The scalar path is not actually being exercised; the corpus" >&2
    echo "       comparison below would be meaningless." >&2
    exit 1
  fi
  echo "OK: the forced binary's dispatch branch is gone (scalar path is live)"

  SHIP_HASH="$(grep CORPUS_FNV1A64 "$WORK/diffcorpus.log" | awk '{print $2}')"
  echo "shipping build    : $SHIP_HASH"
  "$SCALAR_BIN" "$SCRIPT_DIR/selftest/smoke.mjs" > "$WORK/smoke.scalar.log" 2>&1 \
    || { echo "ERROR: forced-scalar build failed the smoke test:" >&2; tail -20 "$WORK/smoke.scalar.log" >&2; exit 1; }
  echo "OK: $(grep -c '^ok' "$WORK/smoke.scalar.log") smoke checks pass with the scalar path forced"
  SCALAR_HASH="$("$SCALAR_BIN" "$SCRIPT_DIR/selftest/diffcorpus.mjs" | awk '/CORPUS_FNV1A64/{print $2}')"
  echo "forced-scalar     : $SCALAR_HASH"
  if [ -z "$SHIP_HASH" ]; then
    echo "ERROR: no shipping corpus hash was captured (see $WORK/diffcorpus.log)." >&2
    exit 1
  fi
  if [ "$SHIP_HASH" != "$SCALAR_HASH" ]; then
    echo "ERROR: forced-scalar corpus hash differs from the shipping build." >&2
    echo "       The scalar fallback does not reproduce simdutf exactly -- do not ship." >&2
    exit 1
  fi
  echo "OK: scalar and SIMD paths agree byte-for-byte over the differential corpus"
  echo "OK: the build tree was never modified; the shipping bun-profile is untouched"
fi

step "Census the ISA floor of the linked bun binary"
# The floor this port needs is SSE4.1: the target CPU is a Penryn, which has
# SSE4.1 and no SSE4.2. Patch 38 sets -march=penryn because -march=nehalem --
# chosen to keep AVX out, and it did -- is the first uarch with SSE4.2, so it
# silently set the floor two generations too high.
#
# That mattered because llhttp.c and picohttpparser.c gate their HTTP header
# scan on `#ifdef __SSE4_2__`: a compile-time check with no runtime CPU test.
# The T9300 therefore executed pcmpestri on its first HTTP request and died with
# SIGILL on the "HTTP Client" thread. $BP is unstripped, so every instruction
# above the floor can be attributed and checked for a dispatch guard -- which is
# the check the old AVX gate structurally could not perform on this binary.
python3 "$SCRIPT_DIR/kit/isa-census.py" --self-test \
  || die "isa-census.py failed its own controls; its verdict on the binary would be meaningless"
python3 "$SCRIPT_DIR/kit/isa-census.py" "$BP" \
  || die "bun-profile has instructions above the Penryn floor in code with no runtime CPU check. If the owning symbol really is dispatched, add its naming convention to DISPATCH_MARKERS in kit/isa-census.py WITH a justification -- do not remove the check."

# ───────────────────────────────────────────────────────────────────────────
# 8. Build opencode embedding that bun
# ───────────────────────────────────────────────────────────────────────────
step "Install opencode workspace deps"
cd "$OPENCODE_REPO"
bun install

step "Vendor native payloads (TUI entry points)"
# opencode embeds @opentui/core's libopentui.dylib and @parcel/watcher's
# watcher.node as bunfs assets. Both ship with a load-command floor above
# 10.9, so the TUI cannot start on Mavericks. Stage 10.9 versions of both and
# hand them to the build via the override hook installed by patch 35.
#
# Without these the build still succeeds and every non-TUI command still
# works -- only the TUI aborts. That is a real limitation, so it is reported
# loudly rather than left to be discovered on the target.
VSTAGE="$WORK/.staged"
mkdir -p "$VSTAGE"

# libopentui: produced by rebuild-libopentui.sh (clone + patch 34 + Zig build).
if [ -f "$VSTAGE/libopentui.dylib" ]; then
  export OPENCODE_LIBOPENTUI_OVERRIDE="$VSTAGE/libopentui.dylib"
  echo "  libopentui: $(bin_minos "$VSTAGE/libopentui.dylib") (from rebuild-libopentui.sh)"
else
  unset OPENCODE_LIBOPENTUI_OVERRIDE || true
  cat >&2 <<'WARN'

  WARNING: no staged libopentui.dylib -- the TUI will NOT start on 10.9.
    The npm payload declares minos 13.0 and dyld refuses to load it.
    Run ./rebuild-libopentui.sh (needs zig 0.16.0) to build one, then re-run
    this script. Every non-TUI command is unaffected.
WARN
fi

# watcher.node: no source in the npm tarball, and the native addon is
# byte-identical between 2.3.0 and 2.4.1 (minos 10.13) -- only 2.5.1 moved the
# floor to 10.15, with no FSEvents reason for it. So this relaxes the
# deployment tag rather than rebuilding. See patches/36 for what that does and
# does not prove; kit/post-cert-test.sh exercises the watcher on the target.
FOUND_W=0
for w in "$OPENCODE_REPO"/node_modules/.bun/@parcel+watcher-darwin-x64@*/node_modules/@parcel/watcher-darwin-x64/watcher.node; do
  [ -f "$w" ] || continue
  python3 "$PATCHES/36-parcel-watcher-minos-floor.py" "$w" "$MOJAVE_TARGET" >/dev/null
  FOUND_W=1
done
if [ "$FOUND_W" = "1" ]; then
  cp "$OPENCODE_REPO"/node_modules/.bun/@parcel+watcher-darwin-x64@*/node_modules/@parcel/watcher-darwin-x64/watcher.node "$VSTAGE/watcher.node"
  export OPENCODE_WATCHER_OVERRIDE="$VSTAGE/watcher.node"
  echo "  watcher:    $(bin_minos "$VSTAGE/watcher.node")"
else
  unset OPENCODE_WATCHER_OVERRIDE || true
  echo "  watcher:    not installed (run 'bun install' in $OPENCODE_REPO first)"
fi

step "Build opencode (single, baseline, embeds source-built bun, minos $MOJAVE_TARGET)"
OPENCODE_VERSION="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$OCP/package.json")"
echo "setting OPENCODE_VERSION=$OPENCODE_VERSION (real release version, not a 0.0.0-* preview)"
cd "$OCP"
OPENCODE_BUN_TARGET=bun-darwin-x64 OPENCODE_VERSION="$OPENCODE_VERSION" \
  MACOSX_DEPLOYMENT_TARGET="$MOJAVE_TARGET" \
  MOJAVE_TARGET="$MOJAVE_TARGET" \
  OPENCODE_LIBOPENTUI_OVERRIDE="${OPENCODE_LIBOPENTUI_OVERRIDE:-}" \
  OPENCODE_WATCHER_OVERRIDE="${OPENCODE_WATCHER_OVERRIDE:-}" \
  PATH="$BUN_REPO/build/release:$PATH" \
  bun run script/build.ts --single --baseline --skip-install

DIST="$OCP/dist/${OCPNAME}-darwin-x64-baseline/bin/opencode"
[ -f "$DIST" ] || die "opencode binary not produced at $DIST"
"$DIST" --version

# ───────────────────────────────────────────────────────────────────────────
# 9. Verify the final binary, then package
# ───────────────────────────────────────────────────────────────────────────
step "Verify final opencode binary"
MINOS="$(bin_minos "$DIST")"
echo "opencode minos: ${MINOS:-unknown} (want <= $MOJAVE_TARGET)"
minos_le "$MINOS" "$MOJAVE_TARGET" \
  || die "opencode binary minos is ${MINOS:-unknown}, above $MOJAVE_TARGET"
check_dyld_safe "$DIST"

step "Package"
cd "$OCP"
rm -f "$ZIP_OUT"
mkdir -p "$(dirname "$ZIP_OUT")"
zip -q -r -X "$ZIP_OUT" "dist/${OCPNAME}-darwin-x64-baseline"

echo
echo "DONE."
echo "  binary: $DIST"
echo "  zip:    $ZIP_OUT"
shasum -a 256 "$ZIP_OUT"