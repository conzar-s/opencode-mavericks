#!/usr/bin/env python3
"""
59-bun-cares-no-clock-gettime-legacy-sdk.py -- keep c-ares on 10.9 APIs.

CI run 46244042878 failed with:

    ../../vendor/cares/src/lib/util/ares_timeval.c:64:7:
      error: call to undeclared function 'clock_gettime';
      ISO C99 and later do not support implicit function declarations
    ../../vendor/cares/src/lib/util/ares_timeval.c:64:21:
      error: use of undeclared identifier 'CLOCK_MONOTONIC'

Bun writes c-ares' private ares_config.h for every POSIX target and defines
HAVE_CLOCK_GETTIME_MONOTONIC unconditionally. clock_gettime() and
CLOCK_MONOTONIC arrived in OS X 10.10, so the 10.9 SDK declares neither.
Merely adding declarations would turn the compile error into a hard dyld
import, so drop that one config define for deployment targets below 10.10.
c-ares then uses its existing HAVE_GETTIMEOFDAY fallback, which 10.9 has.
Modern macOS, Linux and FreeBSD keep the monotonic fast path unchanged.

Idempotent; verifies its own invariants.
"""
import pathlib
import sys

MARKER = "Mavericks port: macOS 10.9 has no clock_gettime"

OLD_CONFIG = """function configH(cfg: Config): string {
  let platform: string;
"""

NEW_CONFIG = """function configH(cfg: Config): string {
  // Mavericks port: macOS 10.9 has no clock_gettime/CLOCK_MONOTONIC. Bun's
  // static ares_config.h used to define HAVE_CLOCK_GETTIME_MONOTONIC for every
  // POSIX target, which made c-ares emit calls the 10.9 SDK cannot declare
  // and dyld cannot resolve. Keep its gettimeofday fallback for 10.9 only.
  const osxParts = (cfg.osxDeploymentTarget ?? "").split(".").map(Number);
  const legacyMacOS = cfg.darwin && (osxParts[0] < 10 || (osxParts[0] === 10 && osxParts[1] < 10));
  const legacyPOSIX = POSIX.replace("#define HAVE_CLOCK_GETTIME_MONOTONIC 1\\n", "");

  let platform: string;
"""

OLD_DARWIN = """  } else if (cfg.darwin) {
    platform = `${POSIX}\\n${DARWIN}`;
"""

NEW_DARWIN = """  } else if (cfg.darwin) {
    platform = `${legacyMacOS ? legacyPOSIX : POSIX}\\n${DARWIN}`;
"""

INVARIANTS = (
    MARKER,
    "const osxParts = (cfg.osxDeploymentTarget ?? \"\").split(\".\").map(Number);",
    "const legacyMacOS = cfg.darwin",
    'POSIX.replace("#define HAVE_CLOCK_GETTIME_MONOTONIC 1\\n", "")',
    "platform = `${legacyMacOS ? legacyPOSIX : POSIX}\\n${DARWIN}`;",
    '"HAVE_CLOCK_GETTIME_MONOTONIC"',
    '"HAVE_GETTIMEOFDAY"',
)


def fail(msg):
    sys.stderr.write(f"59-bun-cares-no-clock-gettime-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 59-bun-cares-no-clock-gettime-legacy-sdk.py <bun/scripts/build/deps/cares.ts>")

    p = pathlib.Path(sys.argv[1])
    if not p.is_file():
        return fail(f"no such file: {p}")

    src = p.read_text(encoding="utf-8")
    if MARKER in src:
        for needle in INVARIANTS:
            if needle not in src:
                return fail(f"{p}: marker present but invariant missing: {needle!r}")
        print(f"already patched: {p}")
        return 0

    for old, new, label in (
        (OLD_CONFIG, NEW_CONFIG, "configH preamble"),
        (OLD_DARWIN, NEW_DARWIN, "darwin platform selection"),
    ):
        count = src.count(old)
        if count != 1:
            return fail(f"{p}: expected exactly one {label} anchor, found {count}")
        src = src.replace(old, new, 1)

    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{p}: postcondition failed: {needle!r} missing")

    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: 10.9 c-ares uses gettimeofday")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
