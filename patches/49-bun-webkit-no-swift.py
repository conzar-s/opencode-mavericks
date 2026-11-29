#!/usr/bin/env python3
"""
49-bun-webkit-no-swift.py — stop WebKit's CMake from probing host swiftc.

WebKit's CMakeLists only calls enable_language(Swift) when SWIFT_REQUIRED is
ON. WebKitFeatures.cmake sets that from two prototype features:

    ENABLE_SWIFT_DEMO_URI_SCHEME
    ENABLE_BACK_FORWARD_LIST_SWIFT

On an Apple host those default ON whenever the host swiftc supports Swift 6.3
C++ interop. That is wrong for this build in two ways:

  * PORT=JSCOnly / target=jsc does not use either prototype feature, and
  * the detected compiler is the arm64 Xcode swiftc. Given -sdk MacOSX10.9.sdk
    it fails before compiling anything with:

        <unknown>:0: error: unable to load standard library for target
        'arm64-apple-macosx26.0'

There is no x86_64 Swift stdlib for a 10.9 SDK on an arm64 runner, and no
reason to look for one: these features are WebCore/API demo code, not JSC.
Passing both options as OFF makes SWIFT_REQUIRED OFF, so CMake never enables
Swift and never runs the broken cross-target compiler test.

Idempotent; refuses to guess if the expected bun source shape changes.
"""
import pathlib
import sys

MARKER = 'Mojave port: JSCOnly needs no Swift'
ANCHOR = '      ENABLE_STATIC_JSC: "ON",\n'
INSERT = '''      // Mojave port: JSCOnly needs no Swift, and arm64 Xcode swiftc cannot
      // compile against a 10.9 SDK. Leaving either prototype feature enabled
      // makes WebKit CMake probe host swiftc and fail before C++ starts.
      ENABLE_SWIFT_DEMO_URI_SCHEME: "OFF",
      ENABLE_BACK_FORWARD_LIST_SWIFT: "OFF",
'''
INVARIANTS = (
    'ENABLE_STATIC_JSC: "ON",',
    'PORT: "JSCOnly",',
    'ENABLE_SWIFT_DEMO_URI_SCHEME: "OFF",',
    'ENABLE_BACK_FORWARD_LIST_SWIFT: "OFF",',
)


def fail(msg):
    sys.stderr.write(f"49-bun-webkit-no-swift.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 49-bun-webkit-no-swift.py <bun/scripts/build/deps/webkit.ts>")

    p = pathlib.Path(sys.argv[1])
    if not p.is_file():
        return fail(f"no such file: {p}")

    src = p.read_text(encoding="utf-8")
    if MARKER in src:
        if all(s in src for s in INVARIANTS):
            print(f"already patched: {p}")
            return 0
        return fail(f"{p}: marker present but a Swift option is missing")

    if src.count(ANCHOR) != 1:
        return fail(f"{p}: expected exactly one {ANCHOR!r} anchor, found {src.count(ANCHOR)}")

    src = src.replace(ANCHOR, ANCHOR + INSERT, 1)
    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{p}: postcondition missing after patch: {needle!r}")

    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: Swift prototype features disabled for the 10.9 cross-build")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
