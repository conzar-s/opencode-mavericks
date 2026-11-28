#!/usr/bin/env python3
"""
02-webkit-jsconly-no-api-tests.py — keep oven-sh/WebKit's JSCOnly cmake from
adding gtest + TestWebKitAPI to the build graph on macOS.

This fork's Source/cmake/OptionsJSCOnly.cmake defaults ENABLE_API_TESTS to ON
for every non-Windows platform, so a macOS x64 JSCOnly configure always builds
ThirdParty/gtest and Tools/TestWebKitAPI. Those targets include <iostream>
(gtest-port.h, gtest.cc), and bun's release-build include-path hook
(Source/WTF/wtf/bun/BannedIncludes, active for USE_BUN_JSC_ADDITIONS=ON) makes
every such include a hard #error:

    "<iostream> is banned in Bun WebKit release builds: it forces
     std::ios_base::Init and the full std::locale facet set to run before main
     in every bun process."

So with the driver's default options the WebKit sub-build cannot complete on
macOS. bun never links gtest/TestWebKitAPI (its targets are the JSC|WTF|bmalloc
static libs only), and bun's own android configure passes ENABLE_API_TESTS=OFF
for the same reason. Force the option off so the graph loses the test targets.

Idempotent: applying twice is a no-op; the rewritten block is the invariant.
"""
import sys
import pathlib

ORIG_SEQ = [
    'if (WIN32)',
    '    set(ENABLE_API_TESTS OFF)',
    'else ()',
    '    set(ENABLE_API_TESTS ON)',
    'endif ()',
]

NEW_SEQ = [
    'if (WIN32)',
    '    set(ENABLE_API_TESTS OFF)',
    'else ()',
    '    # Mojave port: ON would build gtest + TestWebKitAPI, which trip the',
    '    # release-build BannedIncludes <iostream> ban. bun links none of them;',
    "    # enforce OFF on every platform (matches bun's own android configure).",
    '    set(ENABLE_API_TESTS OFF)',
    'endif ()',
]


def find_seq(lines, seq):
    n = len(seq)
    for i in range(len(lines) - n + 1):
        if lines[i:i + n] == seq:
            return i
    return -1


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: 02-webkit-jsconly-no-api-tests.py <OptionsJSCOnly.cmake>\n")
        return 2
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.stderr.write(f"02-webkit-jsconly-no-api-tests.py: missing {path}\n")
        return 2
    lines = path.read_text().splitlines()

    if find_seq(lines, NEW_SEQ) >= 0:
        sys.stdout.write(f"{path}: already patched — OK\n")
        return 0

    i = find_seq(lines, ORIG_SEQ)
    if i < 0:
        sys.stderr.write(f"{path}: expected the WIN32/else ENABLE_API_TESTS block not found\n")
        return 2

    lines = lines[:i] + NEW_SEQ + lines[i + len(ORIG_SEQ):]
    path.write_text('\n'.join(lines) + '\n')
    sys.stdout.write(f"{path}: patched (ENABLE_API_TESTS forced OFF — no gtest/TestWebKitAPI)\n")
    return 0


if __name__ == '__main__':
    sys.exit(main())