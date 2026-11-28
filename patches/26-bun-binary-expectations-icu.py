#!/usr/bin/env python3
"""
26-bun-binary-expectations-icu.py — drop the expected system-icu import when a
bundled ICU is linked.

verify-binary.ts checks the FINAL Mach-O's load commands through
binary-expectations.ts. The darwin expectations pin an EXACT set of system
imports, including /usr/lib/libicucore.A.dylib. When the Mavericks recipe links
the bundled static ICU instead (patch 25, BUN_MACOS_ICU_ROOT set), the binary
has no icucore load command at all — the check would warn on every build.
Make the icucore expectation conditional on the same env var so the bundled
image is described honestly (its ICU symbols now live in the __TEXT data).

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "...(process.env.BUN_MACOS_ICU_ROOT ? [] : [\"/usr/lib/libicucore.A.dylib\"]),"
if MARKER in src:
    sys.stdout.write("binary-expectations.ts: already patched — OK\n")
    sys.exit(0)

ANCHOR = """            "/usr/lib/libSystem.B.dylib",
            "/usr/lib/libc++.1.dylib",
            "/usr/lib/libicucore.A.dylib",
            "/usr/lib/libresolv.9.dylib",
"""
if src.count(ANCHOR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one darwin neededLibs anchor; found {src.count(ANCHOR)}\n"
    )
    sys.exit(1)

REPLACEMENT = """            "/usr/lib/libSystem.B.dylib",
            "/usr/lib/libc++.1.dylib",
            ...(process.env.BUN_MACOS_ICU_ROOT ? [] : ["/usr/lib/libicucore.A.dylib"]),
            "/usr/lib/libresolv.9.dylib",
"""
src = src.replace(ANCHOR, REPLACEMENT)
p.write_text(src)
sys.stdout.write("binary-expectations.ts: patched (conditional icucore import)\\n")
sys.exit(0)