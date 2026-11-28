#!/usr/bin/env python3
"""
23-bun-flags-libcxx-floor.py — keep bun's warning-as-errors build happy on a
< 11.0 deployment target.

bun's unix release flags end with a bare `-Werror` (flags.ts, "Warnings-as-
errors (unix)" record). LLVM's libc++ vendors a `#warning "The selected
platform is no longer supported by libc++."` (__configuration/availability.h)
that fires whenever MAC_OS_X_VERSION_MIN_REQUIRED < 110000 — i.e. any Mavericks-
era target. The message is advisory: libc++ 22 still compiles and links for
10.9 fine (WebKit's own build emits the same warning benignly). Under bun's
bare -Werror it becomes fatal on every C++ TU, so downgrade just that one
diagnostic group, after -Werror so it wins.

Verified behavior (clang, llvm@22): `-Werror -Wno-error=#warnings` keeps the
`#warning` a warning and compiles.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = '"-Wno-error=#warnings",'
if MARKER in src:
    sys.stdout.write("flags.ts: already patched — OK\n")
    sys.exit(0)

ANCHOR = """      "-Wno-character-conversion",
      "-Werror",
    ],
"""
if src.count(ANCHOR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one anchor for the unix warn-as-error record; found {src.count(ANCHOR)}\n"
    )
    sys.exit(1)

REPLACEMENT = """      "-Wno-character-conversion",
      "-Werror",
      // Mavericks port (deployment target < 11.0): libc++ emits an advisory
      // #warning "The selected platform is no longer supported by libc++" when
      // MAC_OS_X_VERSION_MIN_REQUIRED < 110000; the bare -Werror above would
      // make it fatal on every TU. It is cosmetic — libc++ still works for
      // 10.9 targets — so downgrade just that diagnostic, after -Werror.
      "-Wno-error=#warnings",
    ],
"""
src = src.replace(ANCHOR, REPLACEMENT)
p.write_text(src)
sys.stdout.write("flags.ts: patched (-Wno-error=#warnings after -Werror)\n")
sys.exit(0)