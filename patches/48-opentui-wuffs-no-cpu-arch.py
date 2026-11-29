#!/usr/bin/env python3
"""
48-opentui-wuffs-no-cpu-arch.py -- disable Wuffs' CPU-specific backends.

THE BUG THIS FIXES
==================
After patch 47 removed libwebp's AVX2 translation unit, the rebuilt 10.9
dylib still contained 56 AVX instructions. The strict gate named the owner:

    000000000007f320 <_wuffs_crc32__ieee_hasher__up_x86_avx2>

`image-shim.c` includes the generated `wuffs-v0.3.c`, which compiles an
AVX2 CRC32 backend for every x86 family build:

    WUFFS_BASE__MAYBE_ATTRIBUTE_TARGET("pclmul,popcnt,sse4.2,avx2")
    wuffs_crc32__ieee_hasher__up_x86_avx2(...)

and its initializer selects that function when `have_x86_avx2()` is true.
That backend is safe on an AVX2 machine, but this port refuses to ship AVX
instructions to a Penryn T9300 at all. Wuffs also has an x86_sse42 backend;
Penryn has SSE4.1 but not SSE4.2, PCLMUL or POPCNT, so keeping that backend
would leave another above-floor path that a `v`-prefixed AVX scan cannot see.

Wuffs provides exactly the right switch: defining
`WUFFS_CONFIG__AVOID_CPU_ARCH` before including `wuffs-v0.3.c` skips all
CPU-specific code and keeps the portable scalar fallback. PNG/GIF decoding
loses SIMD acceleration, which is an acceptable trade for a TUI that must
start on a 2008 laptop.

This patch is a no-op on layouts that never included Wuffs (0.4.x).
"""

import os
import re
import sys

MARKER = "#define WUFFS_CONFIG__AVOID_CPU_ARCH"
ANCHOR_RE = re.compile(r"(#define WUFFS_IMPLEMENTATION)(\r?\n)")


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def main():
    if len(sys.argv) != 2:
        fail("usage: 48-opentui-wuffs-no-cpu-arch.py <opentui zig package dir>")
    path = os.path.join(sys.argv[1], "src", "image-shim.c")

    if not os.path.isfile(path):
        print("48-opentui-wuffs-no-cpu-arch: no image-shim.c at this version; skipping")
        return 0

    text = read(path)
    if MARKER in text:
        print("48-opentui-wuffs-no-cpu-arch: already applied")
        return 0

    match = ANCHOR_RE.search(text)
    if not match:
        fail("could not find WUFFS_IMPLEMENTATION in %s; update the anchor" % path)

    nl = match.group(2)
    insert = (
        match.group(0)
        + "// T9300 has no AVX2 or SSE4.2; keep only Wuffs' scalar fallback.%s" % nl
        + MARKER
        + nl
    )
    new_text = text[: match.start()] + insert + text[match.end() :]

    if new_text.count(MARKER) != 1:
        fail("self-verify failed: expected exactly one AVOID_CPU_ARCH define")
    if "vendor/wuffs/wuffs-v0.3.c" not in new_text:
        fail("self-verify failed: the Wuffs include is no longer present")

    write(path, new_text)
    print("48-opentui-wuffs-no-cpu-arch: disabled Wuffs CPU-specific backends")
    return 0


if __name__ == "__main__":
    sys.exit(main())
