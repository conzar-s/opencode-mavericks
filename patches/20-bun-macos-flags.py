#!/usr/bin/env python3
"""
20-bun-macos-flags.py — make bun's native macOS build configure-able for a
Mavericks (10.9) deployment target.

Upstream bun 1.4.x assumes macOS 13+ on macOS:
  * MIN_OSX_DEPLOYMENT_TARGET = "13.0" is a const (used as the CI floor and
    as the auto-detected target), and detectMacosSdk() throws when the
    installed SDK is older than it — so a host building for Mavericks with
    an older SDK could never even configure.
  * resolveConfig() only honors --macos-sdk / MACOS_SDK_PATH when cross
    compiling from a non-darwin host; native darwin builds always use the
    Xcode-installed SDK as -isysroot, so you could not link against an old
    SDK while building on a modern host.

This patch:
  * makes the floor overridable via BUN_MIN_OSX_DEPLOYMENT_TARGET (default
    keeps upstream's "13.0"),
  * when that env var is set, detectMacosSdk() clamps down to the floor
    instead of throwing (so an old-SDK host can configure),
  * adds a native-darwin hunk: an explicit --macos-sdk now overrides
    osxSysroot on the darwin path too (same resolution logic the cross
    branch already uses).

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()
applied = 0

# A) Overridable floor.
OLD_FLOOR = 'const MIN_OSX_DEPLOYMENT_TARGET = "13.0";'
NEW_FLOOR = (
    "// Minimum macOS SDK version we support. Backports that target older macOS\n"
    "// (e.g. Mavericks 10.9) relax this via BUN_MIN_OSX_DEPLOYMENT_TARGET;\n"
    "// upstream default stays 13.0.\n"
    'const MIN_OSX_DEPLOYMENT_TARGET = process.env.BUN_MIN_OSX_DEPLOYMENT_TARGET ?? "13.0";'
)
if "BUN_MIN_OSX_DEPLOYMENT_TARGET" in src:
    if src.count('process.env.BUN_MIN_OSX_DEPLOYMENT_TARGET ?? "13.0"') == 1:
        print("floor: already patched — OK")
    else:
        print("ERROR: floor partially patched", file=sys.stderr)
        sys.exit(1)
else:
    if src.count(OLD_FLOOR) != 1:
        print(f"ERROR: expected exactly one floor anchor; found {src.count(OLD_FLOOR)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_FLOOR, NEW_FLOOR)
    applied += 1

# B) Old-SDK host: clamp instead of throwing when the user opted in.
OLD_FLOOR_CHECK = """  // Floor at minimum
  if (compareVersionStrings(osxDeploymentTarget, MIN_OSX_DEPLOYMENT_TARGET) < 0) {
    throw new BuildError(
      `macOS SDK ${osxDeploymentTarget} is older than minimum supported ${MIN_OSX_DEPLOYMENT_TARGET}`,
      { hint: "Update Xcode or Xcode Command Line Tools" },
    );
  }"""
NEW_FLOOR_CHECK = """  // Floor at minimum. BUN_MIN_OSX_DEPLOYMENT_TARGET (see the floor const)
  // relaxes this: an old-SDK host then clamps up to the floor instead of
  // erroring, so a Mavericks-era toolchain can still configure.
  if (compareVersionStrings(osxDeploymentTarget, MIN_OSX_DEPLOYMENT_TARGET) < 0) {
    if (process.env.BUN_MIN_OSX_DEPLOYMENT_TARGET === undefined) {
      throw new BuildError(
        `macOS SDK ${osxDeploymentTarget} is older than minimum supported ${MIN_OSX_DEPLOYMENT_TARGET}`,
        { hint: "Update Xcode or Xcode Command Line Tools" },
      );
    }
    osxDeploymentTarget = MIN_OSX_DEPLOYMENT_TARGET;
  }"""
if "an old-SDK host then clamps up to the floor" in src:
    print("floor check: already patched — OK")
else:
    if src.count(OLD_FLOOR_CHECK) != 1:
        print(f"ERROR: expected exactly one floor-check anchor; found {src.count(OLD_FLOOR_CHECK)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_FLOOR_CHECK, NEW_FLOOR_CHECK)
    applied += 1

# C) Native darwin: honor an explicit --macos-sdk for the sysroot.
OLD_NATIVE = """  if (darwin && host.os === "darwin") {
    ({ osxDeploymentTarget, osxSysroot } = detectMacosSdk(ci));
    if (partial.osxDeploymentTarget !== undefined) osxDeploymentTarget = partial.osxDeploymentTarget;
  }"""
NEW_NATIVE = """  if (darwin && host.os === "darwin") {
    ({ osxDeploymentTarget, osxSysroot } = detectMacosSdk(ci));
    if (partial.osxDeploymentTarget !== undefined) osxDeploymentTarget = partial.osxDeploymentTarget;
    // Native darwin builds normally use the Xcode-installed SDK. Allow an
    // explicit --macos-sdk to switch to an older SDK (Mavericks backports may
    // link against a 10.15 fallback while targeting 10.9) — same resolution the
    // cross branch uses below.
    if (partial.macosSdk !== undefined) {
      osxSysroot = resolveMacosSdkPath(partial.macosSdk, cacheDir, cwd);
    }
  }"""
if "Allow an\n    // explicit --macos-sdk" in src or "Allow an explicit --macos-sdk" in src:
    print("native sysroot: already patched — OK")
else:
    if src.count(OLD_NATIVE) != 1:
        print(f"ERROR: expected exactly one native-darwin anchor; found {src.count(OLD_NATIVE)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_NATIVE, NEW_NATIVE)
    applied += 1

p.write_text(src)
print("patched OK (hunks applied: %d)" % applied)