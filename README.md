# opencode-mavericks - a self-contained compatibility rewrite of OpenCode TUI for even older OS X

The goal of this project is to bring opencode to older machines. It lowers the floor for minimum OS from macOS Ventura (13.0) to OS X Mavericks (10.9). 
It also removes the requirement for the host CPU to have AVX and SSE4.1+. 

It has been tested on [insert when i complete this]

The deliverable is one file: `dist/opencode-darwin-x64-baseline/bin/opencode`.
It embeds a patched, source-built Bun runtime, all native payloads, and a
Mavericks-compatible SQLite. No Homebrew, npm install, separate dylibs or SDK is
needed on the target.

## Installing the binary

Copy the single binary to `/usr/local/bin/opencode` and make sure its in your PATH. 

Disable auto-update so a future upstream release cannot replace the port with
a binary that will not run on 10.9. Add `"update": "disable"` to
`~/.config/opencode/opencode.json` (merge it into an existing config; do not
overwrite your model/provider settings), or export
`OPENCODE_DISABLE_AUTOUPDATE=1`.

## Building it yourself

### Host requirements

The build runs on an Intel Mac with a **modern** macOS; the *output* runs on
10.9. Building on Mojave itself is not practical with these pinned toolchains.
You need:

- `git`, `cmake`, `ninja`, `xz`, `python3`, `zip`, `curl`, and a recent `bun`
  on `PATH` (used as the build driver)
- LLVM/Clang 22+ (`BUN_TOOLCHAIN_LLVM`, or a toolchain at
  `/usr/local/opt/llvm@22`)
- Rust nightly `nightly-2026-09-15` **with its own cargo**
  (`BUN_TOOLCHAIN_RUST` / `BUN_TOOLCHAIN_CARGO`)
- Zig 0.15.2 for the OpenTUI library (0.16 removed build APIs it needs)
- Network access: GitHub, npm, and Apple's software-update CDN

`rebuild-mojave.sh` downloads `MacOSX10.15.sdk` automatically. Apple no longer
serves the 10.9 SDK officially; 10.15 is the oldest available one, but we can use https://github.com/phracker/MacOSX-SDKs to get the 10.9 SDK!

All scripts are idempotent and accept environment overrides; paths default to
directories inside this checkout (`./bun`, `./opencode`, `./opencode-v2`,
`./vendor/WebKit`).

### Steps
note these are outdated and dont work yet and will need to be updated
```sh
# 1. Build the patched Bun runtime and the static ICU 74.2 (this takes hours).
#    The output is ./bun/build/release/bun-profile and ./.sdks/MacOSX10.15.sdk.
./rebuild-mojave.sh

# 2. Clone the pinned v2 source.
git clone https://github.com/anomalyco/opencode.git opencode-v2
git -C opencode-v2 checkout --detach 7e42a897bc6dbbba580392d779e47137038bcafb

# 3. Build v2 using that Bun. Applies the source patches, stages the payloads,
#    and runs gates G1-G7. Output: opencode-v2/packages/cli/dist/*/bin/opencode
./rebuild-mojave-v2.sh

# 4. Package the target test kit (optional but recommended).
./build-bisect-kit.sh
```

To rebuild the OpenTUI payload from source (needed only if you change patch 34):

```sh
curl -sL -o zig.tar.xz \
  https://ziglang.org/download/0.15.2/zig-x86_64-macos-0.15.2.tar.xz
tar xf zig.tar.xz
ZIG="$PWD/zig-x86_64-macos-0.15.2/zig" ./rebuild-libopentui.sh
```

The other native payloads are checked in under `.staged/`:

| File | What it is | Relevant patches |
|---|---|---|
| `libopentui-0.5.14.dylib` | TUI renderer, floored to 10.9 | 34, 35 |
| `libfff_c-0.10.5.dylib` | fuzzy file search, Penryn-only codegen | 37, 41, 42, 43, 44 |
| `watcher-2.5.1.node` | parcel watcher, deployment tag lowered | 36 |
| `opencode-pty-0.1.13` | pty helper, 10.9 floor and no SHA-NI | 39, 40 |
| `libsqlite3-3.53.4.dylib` | SQLite with `RETURNING`, built for 10.14 | 12 |

To rebuild the SQLite payload from Bun's in-tree amalgamation:

```sh
clang -arch x86_64 -shared -fPIC -mmacosx-version-min=10.14 \
  -isysroot .sdks/MacOSX10.15.sdk \
  -o .staged/libsqlite3-3.53.4.dylib \
  bun/src/jsc/bindings/sqlite/sqlite3.c
python3 kit/isa-census.py --require-no-shadowed .staged/libsqlite3-3.53.4.dylib
```

### Gates

Every gate fails closed and is exercised against a known-bad control before it
is trusted. A gate never prints success for an input it did not actually check.

| Gate | What it proves |
|---|---|
| G1 | `kit/isa-census.py` passes its own positive/negative and mutation controls |
| G2 | the embedded Bun runtime has `minos` 10.9 and no instructions above the Penryn floor outside runtime-dispatched code |
| G3 | all five staged payloads satisfy the same ceiling and a stricter "no island-shadowed remainder" rule |
| G4 | the finished binary contains the gated Bun revision and passes the ISA census |
| G5 | the SQLite selector uses 3.53.4 in a positive control and is rejected in a negative control |
| G6 | the built binary actually dlopens its extracted SQLite and passes its startup `RETURNING` check |
| G7 | the stamped version matches `package.json` and is ≥ 1.18.0; the old preview stamp is rejected |

`kit/isa-census.py` is the instrument that caught the SSE4.2 `SIGILL` that all
earlier AVX checks missed (`pcmpestri` in HTTP header parsing).

## Verifying on the target

Copy the kit to the Mojave machine and run:

```sh
shasum -a 256 ./opencode     # 4c651e0400a4a5810aa22cb1af50f755b1caa79765aaa84cb1e96d56537ccc86
./post-cert-test.sh ./opencode
./tui-test.sh ./opencode
```

`post-cert-test.sh` covers version/help, config, file operations, session
bookkeeping, API reads and writes, export, and a shell command. `tui-test.sh`
checks the exact failing endpoint (`/api/fs/list`) and then drives the TUI
through a real pty, requiring a painted frame with a banner and prompt. The pty
harness is embedded in the script, so no separate Python file is needed.
`SKIPPED: no python3` is a skip, not a pass.

`kit/ill-report.sh`, `kit/isa-census.py --self-test`, `kit/mutate-once.py`,
`verify-simdutf-patches.py` and `selftest/` are the diagnostic instruments used
during development; they are kept so results can be reproduced rather than
taken on trust.

## Repository layout

```
rebuild-mojave.sh          builds the patched Bun runtime + ICU, packages v1 (historical)
rebuild-mojave-v2.sh       builds the v2 deliverable and runs G1-G7
rebuild-libopentui.sh      rebuilds the OpenTUI dylib for 10.14
build-icu-mojave.sh        builds static ICU 74.2
build-bisect-kit.sh        assembles mojave-bisect-kit.tar.gz
patches/                   idempotent, self-verifying source patches (00-45)
kit/                       gates and target-side test scripts
selftest/                  diagnostic instruments
.staged/                   prebuilt, gated native payloads
dist/                      build output (release binaries are uploaded separately)
```

Patches 00-05 adapt WebKit to the 10.15 SDK and keep its regex JIT on SSE2;
20-28 adapt Bun (deployment flags, futex fallbacks, ICU, SQLite constants,
runtime-resolved libSystem calls); 29-33 restore simdutf's scalar fallback for
pre-SSE4.2 CPUs; 34-36 fix the TUI's native payload floors; 37-44 keep fff, the
pty helper and their vendored dependencies on Penryn-safe instruction sets;
10-12 and 35 adapt the OpenCode v2 build and select the embedded SQLite; 45
names the build opencode-legacy in the TUI and adds the rewrite credit.

## Release artefact hashes

| Artefact | Size (bytes) | SHA-256 |
|---|---:|---|
| `bin/opencode` | 238,187,208 | `4c651e0400a4a5810aa22cb1af50f755b1caa79765aaa84cb1e96d56537ccc86` |
| `opencode-darwin-x64-mojave-baseline-local.zip` | 95,939,654 | `4275a2e2d992d9093d8ddb531c9e64daec9e15b4e20860aba47f1d361d94782f` |
| `mojave-bisect-kit.tar.gz` | 181,342,027 | `86535fceb3e77d651dea9a3c3f92110a50e6cabcc89c7882eb9d2cca0f6569f2` |

The embedded Bun is a source-built `1.4.3-canary.1+26e7a4b36` with SHA-256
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
