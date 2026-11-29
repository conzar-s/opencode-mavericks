#!/usr/bin/env python3
"""
50-bun-rust-host-toolchain.py — keep Rust host artifacts off the x86_64 wrapper.

THE BUG THIS FIXES (CI run 46226354392):

On `macos-latest` (arm64) the Mavericks build sets CC/CXX/clang wrappers that
force `--target=x86_64-apple-macosx10.9` and an x86_64-only 10.9 SDK. That is
correct for the bun target, but Cargo also compiles HOST build scripts and
proc-macros for aarch64. bun's generated `.cargo/config.toml` picks the host
linker from `cfg.hostCxx`, which falls back to `cfg.cxx` on a non-MSVC build —
so an aarch64 `build_script_build` was linked with the x86_64 wrapper:

    clang++: warning: overriding '-mmacosx-version-min=11.0.0' option with
      '--target=x86_64-apple-macosx10.9'
    ld: warning: ignoring file MacOSX10.9.sdk/usr/lib/libSystem.dylib:
      fat file missing arch 'arm64'
    ld: symbol(s) not found for architecture arm64
    error: could not compile `compiler_builtins` (build script)
    error: could not compile `libc` (build script)

The fix has three parts:

  1. `tools.ts`: `BUN_HOST_CC` / `BUN_HOST_CXX`, when set, win over the target
     wrappers. The workflow/local script point them at the unwrapped LLVM
     clang/clang++. Discovery is also no longer conditional on MSVC cross
     builds.
  2. `rust.ts`: Cargo's `CC`/`CXX` env now uses the host compilers. cc-rs uses
     those variables for BOTH host and target C, so on a macOS arch cross we
     add `--target`, `-isysroot` and `-mmacosx-version-min` via the
     target-specific `CFLAGS_<triple>` / `CXXFLAGS_<triple>` variables.
  3. `CARGO_TARGET_X86_64_APPLE_DARWIN_LINKER` is deliberately left as
     `cfg.cxx` (the wrapper): target links must still be x86_64/10.9.

Idempotent; refuses to guess if the upstream source shape changes.
"""
import pathlib
import sys

MARKER = "Mavericks port: host cargo artifacts use the host compiler"

TOOLS_OLD = """  let hostCc: string | undefined;
  let hostCxx: string | undefined;
  if (msvcTarget && os !== "windows") {
    hostCc = findLlvmTool("clang", paths, os, { checkVersion: false, required: true })?.path;
    hostCxx = findLlvmTool("clang++", paths, os, { checkVersion: false, required: true })?.path;
  }
"""

TOOLS_NEW = """  // Mavericks port: host cargo artifacts use the host compiler. On an Apple
  // Silicon runner building x86_64/10.9, cc/cxx are the x86_64 wrappers, but
  // build scripts and proc-macros are arm64 executables and must stay arm64.
  // Prefer the explicit unwrapped tools when the caller supplies them.
  let hostCc: string | undefined = process.env.BUN_HOST_CC;
  let hostCxx: string | undefined = process.env.BUN_HOST_CXX;
  if (hostCc === undefined || hostCxx === undefined) {
    if (hostCc === undefined) {
      hostCc = findLlvmTool("clang", paths, os, { checkVersion: false, required: true })?.path;
    }
    if (hostCxx === undefined) {
      hostCxx = findLlvmTool("clang++", paths, os, { checkVersion: false, required: true })?.path;
    }
  }
"""

RUST_ENV_OLD = """    CC: cfg.cc,
    CXX: cfg.cxx,
    AR: cfg.ar,
"""

RUST_ENV_NEW = """    // Mavericks port: host cargo artifacts use the host compiler, not the
    // x86_64/10.9 wrapper. cc-rs compiles target C with CC/CXX too, so the
    // target's --target/-isysroot/minos flags are supplied below through
    // CFLAGS_<triple> and CXXFLAGS_<triple>. The per-target linker stays
    // cfg.cxx deliberately: target links must remain x86_64/10.9.
    CC: cfg.hostCc,
    CXX: cfg.hostCxx,
    AR: cfg.ar,
"""

RUST_CROSS_ANCHOR = """  if (cfg.darwin && cfg.host.os !== "darwin") {
    if (cfg.osxDeploymentTarget !== undefined) env.MACOSX_DEPLOYMENT_TARGET = cfg.osxDeploymentTarget;
    if (cfg.osxSysroot !== undefined && cfg.crossTarget !== undefined && cfg.osxDeploymentTarget !== undefined) {
      env.SDKROOT = cfg.osxSysroot;
      const sdkFlags = `--target=${cfg.crossTarget} -isysroot ${cfg.osxSysroot} -mmacosx-version-min=${cfg.osxDeploymentTarget}`;
      const tripleEnv = triple.replace(/-/g, "_");
      env[`CFLAGS_${tripleEnv}`] = sdkFlags;
      env[`CXXFLAGS_${tripleEnv}`] = sdkFlags;
    }
  }
"""

RUST_CROSS_INSERT = """  // Mavericks port: on a macOS host compiling the other arch, CC/CXX above
  // are the HOST compilers (host build scripts need them). Give cc-rs the
  // target flags explicitly so any target C/C++ it compiles is still x86_64
  // with a 10.9 minos. Inert on a native-arch build.
  if (cfg.darwin && cfg.host.os === "darwin" && cfg.arch !== cfg.host.arch) {
    if (cfg.osxSysroot !== undefined && cfg.crossTarget !== undefined && cfg.osxDeploymentTarget !== undefined) {
      const targetEnv = triple.replace(/-/g, "_");
      const targetFlags = `--target=${cfg.crossTarget} -isysroot ${cfg.osxSysroot} -mmacosx-version-min=${cfg.osxDeploymentTarget}`;
      env[`CFLAGS_${targetEnv}`] = targetFlags;
      env[`CXXFLAGS_${targetEnv}`] = `${targetFlags} -include machine/_types.h`;
    }
  }
"""


def fail(msg):
    sys.stderr.write(f"50-bun-rust-host-toolchain.py: {msg}\n")
    return 2


def patch(path, old, new, invariants):
    p = pathlib.Path(path)
    if not p.is_file():
        return fail(f"no such file: {p}")
    src = p.read_text(encoding="utf-8")
    if MARKER in src:
        if all(s in src for s in invariants):
            print(f"already patched: {p}")
            return 0
        return fail(f"{p}: marker present but an invariant is missing")
    if src.count(old) != 1:
        return fail(f"{p}: expected exactly one anchor, found {src.count(old)}")
    src = src.replace(old, new, 1)
    for needle in invariants:
        if needle not in src:
            return fail(f"{p}: postcondition missing after patch: {needle!r}")
    p.write_text(src, encoding="utf-8")
    print(f"patched {p}")
    return 0


def main():
    if len(sys.argv) != 3:
        return fail("usage: 50-bun-rust-host-toolchain.py <tools.ts> <rust.ts>")

    tools_inv = (
        "Mavericks port: host cargo artifacts use the host compiler",
        "process.env.BUN_HOST_CC",
        "process.env.BUN_HOST_CXX",
    )
    rust_inv = (
        "CC: cfg.hostCc,",
        "CXX: cfg.hostCxx,",
        'CARGO_TARGET_${triple.toUpperCase().replace(/-/g, "_")}_LINKER',
    )
    rc = patch(sys.argv[1], TOOLS_OLD, TOOLS_NEW, tools_inv)
    rc = patch(sys.argv[2], RUST_ENV_OLD, RUST_ENV_NEW, rust_inv) or rc
    if rc == 0:
        rust_path = pathlib.Path(sys.argv[2])
        src = rust_path.read_text(encoding="utf-8")
        if RUST_CROSS_INSERT in src:
            print("already patched: darwin arch-cross cc-rs flags")
        elif src.count(RUST_CROSS_ANCHOR) != 1:
            return fail(f"{rust_path}: expected exactly one darwin cross-flags anchor")
        else:
            rust_path.write_text(
                src.replace(RUST_CROSS_ANCHOR, RUST_CROSS_ANCHOR + RUST_CROSS_INSERT, 1),
                encoding="utf-8",
            )
            print(f"patched {rust_path}: darwin arch-cross cc-rs flags")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
