#!/usr/bin/env python3
"""
61-webkit-offlineasm-target-arch.py -- pick WebKit's CPU from the Darwin target.

CI run 46246194343 failed with:

    generate_offset_extractor.rb ... LLIntDesiredOffsets.h ARM64 normal
    OffsetExtractor: No magic values found. Skipping offsets extractor file generation.

The runner is arm64, so CMake reports CMAKE_SYSTEM_PROCESSOR=arm64 even though
CMAKE_OSX_ARCHITECTURES=x86_64 for the cross-build. WebKit turns that host
value into WTF_CPU_ARM64, and JavaScriptCore then asks the offlineasm generator
for an ARM64 backend while compiling the whole JSC for x86_64. The generator
finds no ARM64 magic values in the settings extractor and exits 1.

When exactly one Apple architecture is requested, prefer it over the host
processor for WebKit's WTF_CPU_* detection. Native arm64 and x86_64 builds keep
the same answer they had before; only an explicit cross-architecture build
changes. Modern macOS is unaffected.

Idempotent; verifies its own invariants.
"""
import pathlib
import sys

MARKER = "Mavericks port: prefer CMAKE_OSX_ARCHITECTURES over the host CPU"

OLD = """    # Use MSVC_CXX_ARCHITECTURE_ID instead of CMAKE_SYSTEM_PROCESSOR when defined,
    # since the later one just resolves to the host processor on Windows.
    if (MSVC_CXX_ARCHITECTURE_ID)
        string(TOLOWER ${MSVC_CXX_ARCHITECTURE_ID} LOWERCASE_CMAKE_SYSTEM_PROCESSOR)
    else ()
        string(TOLOWER ${CMAKE_SYSTEM_PROCESSOR} LOWERCASE_CMAKE_SYSTEM_PROCESSOR)
    endif ()
"""

NEW = """    # Mavericks port: prefer CMAKE_OSX_ARCHITECTURES over the host CPU.
    # On an arm64 runner CMAKE_SYSTEM_PROCESSOR is arm64 even for an x86_64
    # cross-build, and WebKit uses it to choose backend tools (offlineasm,
    # MIG). A single explicit Apple architecture is the target; a universal
    # build keeps the old host-derived default.
    if (APPLE AND CMAKE_OSX_ARCHITECTURES AND NOT CMAKE_OSX_ARCHITECTURES MATCHES ";")
        string(TOLOWER "${CMAKE_OSX_ARCHITECTURES}" LOWERCASE_CMAKE_SYSTEM_PROCESSOR)
    elseif (MSVC_CXX_ARCHITECTURE_ID)
        string(TOLOWER ${MSVC_CXX_ARCHITECTURE_ID} LOWERCASE_CMAKE_SYSTEM_PROCESSOR)
    else ()
        string(TOLOWER ${CMAKE_SYSTEM_PROCESSOR} LOWERCASE_CMAKE_SYSTEM_PROCESSOR)
    endif ()
"""

INVARIANTS = (
    MARKER,
    "if (APPLE AND CMAKE_OSX_ARCHITECTURES AND NOT CMAKE_OSX_ARCHITECTURES MATCHES \";\")",
    'string(TOLOWER "${CMAKE_OSX_ARCHITECTURES}" LOWERCASE_CMAKE_SYSTEM_PROCESSOR)',
    "elseif (MSVC_CXX_ARCHITECTURE_ID)",
    "string(TOLOWER ${CMAKE_SYSTEM_PROCESSOR} LOWERCASE_CMAKE_SYSTEM_PROCESSOR)",
)


def fail(msg):
    sys.stderr.write(f"61-webkit-offlineasm-target-arch.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 61-webkit-offlineasm-target-arch.py <webkit/Source/cmake/WebKitCommon.cmake>")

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

    count = src.count(OLD)
    if count != 1:
        return fail(f"{p}: expected exactly one host-CPU detection anchor, found {count}")

    src = src.replace(OLD, NEW, 1)
    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{p}: postcondition failed: {needle!r} missing")

    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: offlineasm follows the requested Darwin arch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
