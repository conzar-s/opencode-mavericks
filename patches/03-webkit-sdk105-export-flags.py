#!/usr/bin/env python3
"""
03-webkit-sdk105-export-flags.py — define EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER
for an older SDK (e.g. the MacOSX10.15.sdk fallback) in JSC's Corpse
exports-trie tool.

CorpseExportsTrie.cpp parses dyld exports tries and references
EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER (0x20) from <mach-o/loader.h>. That
constant was added to SDK headers after older SDKs such as 10.15 — the 10.15
mach-o/loader.h defines the flags up to EXPORT_SYMBOL_FLAGS_STUB_AND_RESOLVER
(0x10) but not STATIC_RESOLVER — so the TU fails to compile with
"use of undeclared identifier 'EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER'". (Its only
other use is a gtest, which our patch 02 removes from the build graph.)

Fix: fall back to the documented 0x20 value when the header doesn't provide it.
The define is guarded, so builds against newer SDKs are unaffected.

Idempotent: applying twice is a no-op; the guarded define is the invariant.
"""
import sys
import pathlib

ANCHOR = '#include <mach-o/loader.h>'

GUARD = [
    '#include <mach-o/loader.h>',
    '#ifndef EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER',
    '/* Mavericks port (older SDK, e.g. 10.15 fallback): this constant was added to mach-o/loader.h in a',
    ' * newer SDK; 0x20 is the value from that header. */',
    '#define EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER 0x20',
    '#endif',
]


def find_seq(lines, seq):
    n = len(seq)
    for i in range(len(lines) - n + 1):
        if lines[i:i + n] == seq:
            return i
    return -1


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: 03-webkit-sdk105-export-flags.py <CorpseExportsTrie.cpp>\n")
        return 2
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.stderr.write(f"03-webkit-sdk105-export-flags.py: missing {path}\n")
        return 2
    lines = path.read_text().splitlines()

    if any('#define EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER' in l for l in lines):
        sys.stdout.write(f"{path}: already patched — OK\n")
        return 0

    i = None
    for idx, l in enumerate(lines):
        if l.strip() == ANCHOR:
            i = idx
            break
    if i is None:
        sys.stderr.write(f"{path}: expected '#include <mach-o/loader.h>' not found\n")
        return 2

    lines = lines[:i] + GUARD + lines[i + 1:]
    path.write_text('\n'.join(lines) + '\n')
    sys.stdout.write(f"{path}: patched (fallback EXPORT_SYMBOL_FLAGS_STATIC_RESOLVER=0x20)\n")
    return 0


if __name__ == '__main__':
    sys.exit(main())