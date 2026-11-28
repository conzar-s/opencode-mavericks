#!/usr/bin/env python3
"""
22-bun-webkit-icu-include.py — let bun's own C++ find ICU headers with an
older SDK (e.g. the 10.15 fallback).

bun's cxxflags pull in the WebKit *public* headers (deps/WebKit/<X>/Headers via
deps/webkit.ts `provides.includes`), and those WTF/JSC headers do
`#include <unicode/utypes.h>` (ICU). On a new host SDK, the header resolves
through the SDK's implicit `/usr/include` (macOS SDKs ship an ICU there). An
older SDK (e.g. 10.15 fallback) has NO `/usr/include/unicode` at all, so bun's
PCH and TUs fail with
`'unicode/utypes.h' file not found`.

WebKit's own configure (FindICU.cmake, APPLE branch) forces
ICU_INCLUDE_DIRS = <buildDir>/ICU/Headers and compiles every JSC/WTF TU
against that generated copy of the ICU headers. So the exact right include dir
for bun to mirror is that same generated `deps/WebKit/ICU/Headers` — the
headers match what the static JSC/WTF archives were built against.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = 'resolve(buildDir, "ICU", "Headers"),'
if MARKER in src:
    sys.stdout.write("deps/webkit.ts: already patched — OK\n")
    sys.exit(0)

ANCHOR = """      // ABSOLUTE — resolved here because they're in the build dir, not src.
      buildDir,
"""
if src.count(ANCHOR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one anchor for the local includes array; found {src.count(ANCHOR)}\n"
    )
    sys.exit(1)

REPLACEMENT = """      // ABSOLUTE — resolved here because they're in the build dir, not src.
      buildDir,
      // Mavericks port: an older SDK (e.g. 10.15 fallback) ships no /usr/include/unicode, so the
      // WTF/JSC headers bun includes would miss <unicode/utypes.h>. WebKit's
      // configure generates the ICU headers it compiles against into
      // <buildDir>/ICU/Headers (FindICU.cmake, APPLE branch) — mirror that.
      resolve(buildDir, "ICU", "Headers"),
"""
src = src.replace(ANCHOR, REPLACEMENT)
p.write_text(src)
sys.stdout.write("deps/webkit.ts: patched (ICU headers include path)\n")
sys.exit(0)