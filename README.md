# opencode-mavericks — a self-contained compatibility rewrite of OpenCode TUI for even older OS X

The goal of this fork is to bring opencode to older machines. It lowers the
deployment floor from macOS Ventura (13.0) to **OS X Mavericks (10.9)** and
removes the AVX requirement. The binary is built for the x86_64 Penryn floor:
SSE4.1 is required, SSE4.2/AVX/AVX2/AVX-512 are not.

The deliverable is one file:
`opencode-v2/packages/cli/dist/cli-darwin-x64-baseline/bin/opencode`.
It embeds a patched, source-built Bun runtime, all native payloads, and a
Mavericks-compatible SQLite. No Homebrew, npm install, separate dylibs or SDK is
needed on the target.

Hardware certification is still pending. CI builds and gates the binary; the
target-side checks in `kit/` still need to be run on real 10.9 hardware before
this is called certified.

## Installing the binary

Copy the single binary to `/usr/local/bin/opencode` and make sure it is in your
`PATH`.

Disable auto-update so a future upstream release cannot replace the port with
a binary that will not run on 10.9. Add `"update": "disable"` to
`~/.config/opencode/opencode.json` (merge it into an existing config; do not
overwrite your model/provider settings), or export:

```sh
OPENCODE_DISABLE_AUTOUPDATE=1
```

## Building with GitHub Actions

No local Mac is required. The `Build Mavericks binary` workflow runs on
`macos-latest` (currently arm64) and cross-compiles x86_64 using clang wrappers
that inject `--target=x86_64-apple-macosx10.9`, the archived 10.9 SDK, and
`-mmacosx-version-min=10.9`. Bun is configured with `--arch=x64` so its own
target flags and dependency source lists agree with those wrappers (otherwise
it emits `-mcpu=apple-m1`). Rosetta 2 is installed so the built x86_64 test
binaries can execute during the gates. The workflow also clones the pinned v2
source, installs every native payload variant, rebuilds OpenTUI at the 10.9
floor, and retags copies of the remaining payloads before the gates run.

```sh
gh workflow run build.yml -f sdk_version=10.9
gh run watch
```

Artifacts:

- `opencode-mavericks-<run-id>` — the finished zip and `sha256.txt`
- `opencode-mavericks-logs-<run-id>` — full build logs, uploaded even on failure

If you need to diagnose a toolchain/SDK failure, rerun with
`-f sdk_version=10.15`. That still targets 10.9; it only changes the SDK used
for headers and symbol checks.

Tags matching `v*` publish the zip and hashes to a GitHub release. A manual run
can set `publish_release=true` and optionally override `release_tag`.

## Building it yourself

### Host requirements

The build can run on a modern Intel **or Apple Silicon** Mac; the output is
always x86_64/10.9. Building on 10.9 itself is not practical with these pinned
2026 toolchains. You need:

- `git`, `cmake`, `ninja`, `xz`, `python3`, `nasm`, `zip`, `curl`, and `bun`
  on `PATH` (build driver; use `bun@1.4.2`, the version opencode v2 declares).
  `nasm` is required because x64 bun builds compile libjpeg-turbo's SIMD
  sources; its `-fmacho64` output is valid on both Intel and Apple Silicon
  hosts.
- LLVM/Clang 22+ (`BUN_TOOLCHAIN_LLVM`, or Homebrew `llvm@22` at
  `/usr/local/opt/llvm@22` on Intel / `/opt/homebrew/opt/llvm@22` on Apple
  Silicon)
- Rust nightly `nightly-2026-09-15` **with its own cargo**
  (`BUN_TOOLCHAIN_RUST` / `BUN_TOOLCHAIN_CARGO`), the
  `x86_64-apple-darwin` target, and `rust-src` (bun uses `-Zbuild-std`)
- Rosetta 2 on Apple Silicon hosts (the build runs x86_64 smoke tests)
- Zig 0.16.0 to rebuild the OpenTUI dylib (opentui 0.5.14 requires it);
  the workflow installs it, and the checked-in payload remains a fallback
- Network access: GitHub, npm, and the phracker SDK release. CI exports
  `GH_TOKEN` for source fetches; local runs may set `GH_TOKEN` / `GITHUB_TOKEN`
  if unauthenticated GitHub clones hit rate limits. Pinned bun and opencode
  commits are fetched shallowly with retries.

`rebuild-mojave.sh` downloads `MacOSX10.9.sdk` from
[phracker/MacOSX-SDKs](https://github.com/phracker/MacOSX-SDKs) automatically.
Set `MOJAVE_SDK=/path/to/MacOSX10.9.sdk` to use a pre-extracted SDK (for
example one installed by MacPorts) and skip the download.

The clang wrappers (created by CI, or by `rebuild-mojave.sh` for local runs)
pass `-include machine/_types.h` to `clang++`. LLVM 22's libc++ includes
`sys/_types/_mbstate_t.h` before the old SDK's `machine/_types.h`, where
`__darwin_mbstate_t` is defined; this is the same workaround MacPorts carries
for `llvm-22` on legacy macOS. Rust build scripts and proc-macros are host
binaries, so they use the unwrapped LLVM compilers from `BUN_HOST_CC` /
`BUN_HOST_CXX`; CI sets these automatically, and local runs default them to
`$BUN_TOOLCHAIN_LLVM/bin/clang{++}` before the wrappers are created.

WebKit's CMake also expects `SDKSettings.json`, which the archived 10.9 SDK
does not ship. `kit/sdksettings-json.py` generates a minimal sidecar from
`SDKSettings.plist` (with x86_64 first) without touching modern SDKs.

All scripts are idempotent and accept environment overrides; paths default to
directories inside this checkout (`./bun`, `./opencode`, `./opencode-v2`,
`./vendor/WebKit`). The internal `MOJAVE_*` names are historical identifiers
and still refer to this 10.9 port.

### Steps

```sh
# 1. Clone the pinned v2 source, correct one malformed upstream patch hunk,
#    then install ALL native payload variants. --os=* --cpu=* is required on
#    Apple Silicon hosts so the x86_64 files exist.
git clone https://github.com/anomalyco/opencode.git opencode-v2
git -C opencode-v2 checkout --detach 7e42a897bc6dbbba580392d779e47137038bcafb
python3 patches/46-opencode-photon-patch-context.py \
  "opencode-v2/patches/@silvia-odwyer%2Fphoton-node@0.3.4.patch"
(cd opencode-v2 && bun install --os='*' --cpu='*')

# 2. Rebuild the OpenTUI dylib at the 10.9 floor (needs Zig 0.16.0).
#    OPENTUI_SDK is a MODERN SDK used for headers only.
OPENTUI_SDK="$(xcrun --sdk macosx --show-sdk-path)" \
  OPENCODE_REPO="$PWD/opencode-v2" ./rebuild-libopentui.sh

# 3. Build the patched Bun runtime and static ICU 74.2 (this takes hours).
#    Output: ./bun/build/release/bun-profile and ./.sdks/MacOSX10.9.sdk
./rebuild-mojave.sh

# 4. Build v2 using that Bun. This copies the staged payloads into
#    .staged-10.9/, retags their load-command floor, applies the source
#    patches, and runs gates G1-G7. The checked-in .staged/ files are not
#    modified.
./rebuild-mojave-v2.sh

# 5. Package the target test kit (optional but recommended).
./build-bisect-kit.sh
```

To rebuild the OpenTUI payload from source by hand (typically only if you
change patches 34, 47, or 48), point `ZIG` at a 0.16.0 binary:

```sh
OPENTUI_SDK="$(xcrun --sdk macosx --show-sdk-path)" \
  OPENCODE_REPO="$PWD/opencode-v2" \
  ZIG="$PWD/zig-x86_64-macos-0.16.0/zig" ./rebuild-libopentui.sh
# Apple Silicon host (the Zig -Dtarget still selects x86_64):
OPENTUI_SDK="$(xcrun --sdk macosx --show-sdk-path)" \
  OPENCODE_REPO="$PWD/opencode-v2" \
  ZIG="$PWD/zig-aarch64-macos-0.16.0/zig" ./rebuild-libopentui.sh
```

`rebuild-libopentui.sh` deliberately uses a **modern** SDK for headers because
vendored miniaudio needs newer AudioToolbox declarations. Only the deployment
target is lowered to 10.9.

The export-parity gate permits one narrow difference: the vendor dylib exports
four C++ sized/aligned `operator delete` symbols from its newer libc++
(`__ZdlPvm`, `__ZdlPvmSt11align_val_t`, and the array forms). Zig's libc++ at
the 10.9 floor does not emit those definitions. Before allowing the difference,
the script verifies the rebuilt dylib does not import them as undefined symbols;
any other missing or extra export still fails the gate.

The other native payloads are checked in under `.staged/`. They are the
certified historical 10.14 set; `rebuild-mojave-v2.sh` copies them to
`.staged-10.9/` and uses `kit/retag-minos.py` to lower only the load-command
floor before gating them. Retagging alone does not prove API compatibility —
the target-side tests are still required.

| File | What it is | Relevant patches |
|---|---|---|
| `libopentui-0.5.14.dylib` | TUI renderer; rebuilt at 10.9 without AVX when Zig is available | 34, 35, 47, 48 |
| `libfff_c-0.10.5.dylib` | fuzzy file search, AVX-512 code gated off on Penryn | 37, 41, 42, 43, 44 |
| `watcher-2.5.1.node` | parcel watcher, deployment tag lowered to 10.9 | 36 |
| `opencode-pty-0.1.13` | pty helper, floor lowered and no SHA-NI | 39, 40 |
| `libsqlite3-3.53.4.dylib` | SQLite with `RETURNING`, floor lowered to 10.9 | 12 |

To rebuild the SQLite payload from Bun's in-tree amalgamation:

```sh
clang -arch x86_64 -shared -fPIC -mmacosx-version-min=10.9 \
  -isysroot .sdks/MacOSX10.9.sdk \
  -o .staged/libsqlite3-3.53.4.dylib \
  bun/src/jsc/bindings/sqlite/sqlite3.c
python3 kit/isa-census.py --require-no-shadowed .staged/libsqlite3-3.53.4.dylib
```

### MacPorts legacy support (optional fallback)

[MacPorts `legacy-support`](https://ports.macports.org/port/legacy-support/)
installs wrapper headers and backported C functions for old OS X releases. It
can help if a dependency fails on a missing legacy libc function:

```sh
sudo port install legacy-support
```

It is **not** required for the main path, and it does not replace the 10.9 SDK.
It also cannot fix Bun's private `__ulock_*` imports or libc++ deployment
issues; those are handled by patch 21 and the SDK/toolchain settings above. Its
`CommonRandom.h` wrapper is the direct precedent for patch 52, but its
prebuilt library is host-architecture (arm64 on `macos-latest`) and needs an
explicit insecure-CCRANDOM opt-in, so the build applies the `/dev/urandom`
fallback directly to WebKit's bmalloc and WTF call sites (patches 52 and 54)
instead. MacPorts does not ship `CommonCryptoError.h`, `qos_class_t`, or
`<sys/qos.h>` for 10.9; patches 53 and 54 gate those separately.

MacPorts also offers a [`MacOSX10.9.sdk`](https://ports.macports.org/port/MacOSX10.9.sdk/details)
port, but its restrictive/no-mirror license makes the phracker tarball the
simpler default.

[Recaulk](https://github.com/Mavergreen/recaulk) (originally from
[Wowfunhappy's Mavericks porting resources](https://github.com/Wowfunhappy/Mavericks-Porting-Resources))
is used **heavily** by this port. Huge props to Wowfunhappy and Amitai Schleier
for building and maintaining the 10.9 compatibility layer that made the missing
libc/framework surface tractable. Its MIT licence is reproduced in the
`RECAULK` file at the repository root.

The build vendors the relevant Recaulk headers and C files under
`patches/recaulk/` — currently the no-op `os/log.h` shim and its five
disabled-logging entry points, installed by patch 62 — and CI also downloads
Recaulk's `libRecaulkSystem.dylib` and ships it next to the `opencode` binary
so the target-side kit has the full binary backfill set available. Recaulk does
not replace the 10.9 SDK or the cross-build wrappers, and the embedded runtime
still avoids *hard* imports of the APIs the gates reject: where a vendored
dependency hits one of those APIs, the port keeps a direct in-tree fallback
(patches 56, 59 and 60 are recent examples) so the runtime stays self-contained
and the gates remain meaningful. The Recaulk dylib is an additional compatibility
tool for real 10.9 machines, not a way to bypass those gates.

## Gates

Every gate fails closed and is exercised against a known-bad control before it
is trusted. A gate never prints success for an input it did not actually check.

| Gate | What it proves |
|---|---|
| G1 | `kit/isa-census.py` passes its own positive/negative and mutation controls |
| G2 | the embedded Bun runtime has `minos` ≤ 10.9 and no instructions above the Penryn floor outside runtime-dispatched code |
| G3 | all five staged payloads satisfy the same ceiling and a stricter "no island-shadowed remainder" rule |
| G4 | the finished binary contains the gated Bun revision and passes the ISA census |
| G5 | the SQLite selector uses 3.53.4 in a positive control and is rejected in a negative control |
| G6 | the built binary actually dlopens its extracted SQLite and passes its startup `RETURNING` check |
| G7 | the stamped version matches `package.json` and is ≥ 1.18.0; the old preview stamp is rejected |

`kit/isa-census.py` is the instrument that caught the SSE4.2 `SIGILL` that all
earlier AVX checks missed (`pcmpestri` in HTTP header parsing).

## Verifying on the target

Copy the kit to the Mavericks machine and run:

```sh
shasum -a 256 ./opencode
./post-cert-test.sh ./opencode
./tui-test.sh ./opencode
```

Compare the hash with the `sha256.txt` from the CI run that produced the
binary. `post-cert-test.sh` covers version/help, config, file operations,
session bookkeeping, API reads and writes, export, and a shell command.
`tui-test.sh` checks the exact failing endpoint (`/api/fs/list`) and then drives
the TUI through a real pty, requiring a painted frame with a banner and prompt.
The pty harness is embedded in the script, so no separate Python file is
needed. `SKIPPED: no python3` is a skip, not a pass.

`kit/ill-report.sh`, `kit/isa-census.py --self-test`, `kit/mutate-once.py`,
`verify-simdutf-patches.py` and `selftest/` are the diagnostic instruments used
during development; they are kept so results can be reproduced rather than
taken on trust.

## Repository layout

```
.github/workflows/build.yml    cross-compiles and gates the binary on macos-latest
rebuild-mojave.sh              builds the patched Bun runtime + ICU, packages v1 (historical)
rebuild-mojave-v2.sh           builds the v2 deliverable and runs G1-G7
rebuild-libopentui.sh          rebuilds the OpenTUI dylib for 10.9
build-icu-mojave.sh            builds static ICU 74.2
build-bisect-kit.sh            assembles mojave-bisect-kit.tar.gz
patches/                       idempotent, self-verifying source patches (00-67), plus vendored Recaulk shims in patches/recaulk/
kit/retag-minos.py             lowers load-command floors on payload copies
kit/                           gates and target-side test scripts
selftest/                      diagnostic instruments
.staged/                       prebuilt, gated historical native payloads
.staged-10.9/                  retagged copies gated before the v2 build
dist/                          build output (release binaries are uploaded separately)
```

Patches 00-05 adapt WebKit to older SDKs and keep its regex JIT on SSE2;
20-28 adapt Bun (deployment flags, runtime-resolved futex/libSystem calls, ICU,
SQLite constants, bundled ICU); 29-33 restore simdutf's scalar fallback for
pre-SSE4.2 CPUs; 34-36 fix the TUI's native payload floors; 37-44 keep fff, the
pty helper and their vendored dependencies on Penryn-safe instruction sets;
10-12 and 35 adapt the OpenCode v2 build and select the embedded SQLite; 45
names the build `opencode-legacy` in the TUI and adds the rewrite credit; 46-48
fix vendored patch context and remove AVX from the TUI payloads; 49 disables
WebKit's unused Swift prototype features, whose host-swiftc probe cannot work
against the 10.9 SDK; 50 keeps Cargo host artifacts on the host compiler (the
x86_64 wrapper broke arm64 build-script links); 51 gates WebKit's ARM-only
`mach/vm_page_size.h` include, which the 10.9 SDK does not ship; 52 routes
bmalloc's ARC4 seed through `/dev/urandom` instead of the 10.10-only
`CCRandomGenerateBytes`; 53 gates `qos_class_t`/`<sys/qos.h>` and the
scavenger's QoS calls out of the 10.9 path; and 54 disables WTF's
`HAVE_QOS_CLASSES` feature and gives its random device a local `/dev/urandom`
descriptor on 10.9; 55 replaces libpas's 10.12-only `os_unfair_lock` with
`pthread_mutex` and keeps WTF's `ENABLE_UNFAIR_LOCK` probe from re-enabling it;
56 keeps libarchive on portable path fallbacks instead of 10.10-only `*at`
APIs; 57 passes the configured x86_64 architecture to `mig`, whose host probe
otherwise rejects the 10.9 Mach type defs; 58 replaces the post-10.9
`task_vm_info.phys_footprint` field with `resident_size` at WTF's three
footprint call sites; 59 drops c-ares' `HAVE_CLOCK_GETTIME_MONOTONIC` define for
10.9 so it uses its `gettimeofday` fallback; 60 routes WTF's wall clock
through `gettimeofday` and its continuous/approximate clocks through
`mach_absolute_time` on 10.9; 61 makes WebKit pick its WTF_CPU_* backend
from `CMAKE_OSX_ARCHITECTURES` instead of the arm64 host processor, so the
offlineasm offset extractor gets the x86_64 backend on `macos-latest`; 62
installs Recaulk's MIT-licensed `os/log.h` shim and disabled-logging C entry
points into WTF, since the 10.9 SDK has no unified-logging headers at all; and
63 replaces 10.12+'s `clock_gettime(CLOCK_THREAD_CPUTIME_ID)` with Mach
`thread_basic_info` and 10.10+'s `mkostemp` with `mkstemp` + `FD_CLOEXEC` in
WTF's POSIX helpers; 64 registers a post-fetch BoringSSL patch that backs
its macOS `getentropy()` assumption with `/dev/urandom` on 10.9; 65
replaces 10.12+ `os_unfair_lock`/`<os/lock.h>` in Bun's usockets loop and
Mutex.rs with the existing 4-byte futex/`uint32_t` implementation on 10.9,
emitting `bun_macos_legacy_lock` from the Rust build; 66 guards
`IP_RECVTOS`/`IPV6_RECVTCLASS` ECN sockopts when the 10.9 SDK lacks them; and
67 defines missing `KEVENT_FLAG_*` values, uses a zero-timeout immediate drain
poll, and omits `msgh_voucher_port` for the 10.9 Mach message header. None add
a hard post-10.9 import.

## Historical hashes (Mojave 10.14 artefacts, not the 10.9 release)

These hashes describe the older 10.14 build kept for historical reference. Do
not use them to verify a Mavericks binary.

| Artefact | Size (bytes) | SHA-256 |
|---|---:|---|
| `bin/opencode` | 238,187,208 | `4c651e0400a4a5810aa22cb1af50f755b1caa79765aaa84cb1e96d56537ccc86` |
| `opencode-darwin-x64-mojave-baseline-local.zip` | 95,939,654 | `4275a2e2d992d9093d8ddb531c9e64daec9e15b4e20860aba47f1d361d94782f` |
| `mojave-bisect-kit.tar.gz` | 181,342,027 | `86535fceb3e77d651dea9a3c3f92110a50e6cabcc89c7882eb9d2cca0f6569f2` |

The embedded Bun in that historical build was a source-built
`1.4.3-canary.1+26e7a4b36` with SHA-256
`d330a7f7736987490f54e6622eacee2914c4ac6fdbbac07d87ab6a2793efd811`.

## Credits

OpenCode originally by [Anomaly](https://github.com/anomalyco).
Compatibility rewrite to Mojave by [SaraPPC](https://sarascafe.lenowo.org).
Compatibility rewrite to Mavericks by [Conzer](https://github.com/conzar-s).

## Upstream

This repository contains patches and build tooling only. Bun, WebKit, OpenCode,
OpenTUI, fff and the other dependencies remain under their own licenses and
copyright; their source trees are fetched by the build scripts and are not
redistributed here.
