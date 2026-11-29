#!/usr/bin/env python3
"""
47-opentui-no-avx.py -- remove OpenTUI's AVX2 libwebp path.

THE BUG THIS FIXES
==================
opentui 0.5.14 compiles `src/image-webp-avx2.c` for every x86_64 target:

    const webp_dispatch_flags = ... &.{ ..., "-DWEBP_HAVE_AVX2" })
    module.addCSourceFile(.{
        .file = b.path("src/image-webp-avx2.c"),
        ...
    });

That wrapper defines WEBP_USE_AVX2 itself and includes libwebp's
`lossless_avx2.c` inside a clang attribute targeting avx2. A rebuild that
otherwise has a correct 10.9 load-command floor therefore still contains
VEX/AVX instructions -- CI measured 445 of them -- and the Penryn T9300
target would SIGILL if that path were entered.

The AVX2 code is runtime-dispatched by libwebp's CPUID check, but this port's
gate deliberately refuses to ship AVX instructions at all: proving that every
future call site stays behind that check is harder than not compiling the
path. Image resizing keeps SSE2/SSE4.1 dispatch, both of which the T9300 has.

This patch removes:
  * `-DWEBP_HAVE_AVX2` from webp_dispatch_flags;
  * the `src/image-webp-avx2.c` translation unit;
  * the matching `#error` guard in `src/image-webp-config.c`, which otherwise
    rejects an x86_64 build that lacks the AVX2 macro.

It is a no-op on older layouts (0.4.x) that never had this path, and it fails
loudly on a partial/unexpected state instead of producing a binary whose AVX
gate would still be green by accident. Line endings are handled portably.
"""

import os
import re
import sys

NEW_FLAGS = '&.{ "-DWEBP_HAVE_SSE2", "-DWEBP_HAVE_SSE41" }'
SOURCE_MARKER = "src/image-webp-avx2.c"
FLAG_MARKER = "-DWEBP_HAVE_AVX2"

OLD_FLAGS_RE = re.compile(
    r'&\.\{ "-DWEBP_HAVE_SSE2", "-DWEBP_HAVE_SSE41", "-DWEBP_HAVE_AVX2" \}'
)
SOURCE_BLOCK_RE = re.compile(
    r'[ \t]*module\.addCSourceFile\(\.\{\r?\n'
    r'[ \t]*\.file = b\.path\("src/image-webp-avx2\.c"\),\r?\n'
    r'[ \t]*\.flags = webp_flags,\r?\n'
    r'[ \t]*\}\);\r?\n'
)
CONFIG_ERROR_RE = re.compile(
    r'#if !defined\(WEBP_HAVE_AVX2\)\r?\n'
    r'#error "x64 WebP builds must include AVX2 runtime dispatch"\r?\n'
    r'#endif\r?\n'
)


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def one(regex, text, what):
    found = regex.findall(text)
    if len(found) != 1:
        fail("expected exactly one %s, found %d" % (what, len(found)))
    return found[0]


def main():
    if len(sys.argv) != 2:
        fail("usage: 47-opentui-no-avx.py <opentui zig package dir>")
    pkg = sys.argv[1]

    build_path = os.path.join(pkg, "build.zig")
    config_path = os.path.join(pkg, "src", "image-webp-config.c")
    if not os.path.isfile(build_path):
        fail("%s not found" % build_path)

    build_text = read(build_path)
    config_text = read(config_path) if os.path.isfile(config_path) else ""

    build_has = FLAG_MARKER in build_text or SOURCE_MARKER in build_text
    config_has = "WEBP_HAVE_AVX2" in config_text

    if not build_has and not config_has:
        print("47-opentui-no-avx: already applied (no AVX2 webp path)")
        return 0

    if not build_has or not config_has:
        fail(
            "partial AVX2 webp state: build.zig has=%s, image-webp-config.c has=%s. "
            "Refusing to patch half a path; inspect this opentui version."
            % (build_has, config_has)
        )

    one(OLD_FLAGS_RE, build_text, "webp_dispatch_flags AVX2 spelling")
    one(SOURCE_BLOCK_RE, build_text, "image-webp-avx2.c source block")
    one(CONFIG_ERROR_RE, config_text, "image-webp-config.c AVX2 #error guard")

    new_build = OLD_FLAGS_RE.sub(NEW_FLAGS, build_text, count=1)
    new_build = SOURCE_BLOCK_RE.sub("", new_build, count=1)
    new_config = CONFIG_ERROR_RE.sub("", config_text, count=1)

    if FLAG_MARKER in new_build or SOURCE_MARKER in new_build:
        fail("self-verify failed: an AVX2 marker remains in build.zig")
    if "WEBP_HAVE_AVX2" in new_config:
        fail("self-verify failed: an AVX2 marker remains in image-webp-config.c")
    if "-DWEBP_HAVE_SSE41" not in new_build:
        fail("self-verify failed: SSE4.1 dispatch was removed along with AVX2")

    write(build_path, new_build)
    write(config_path, new_config)

    print("47-opentui-no-avx: removed libwebp AVX2 path (SSE2/SSE4.1 retained)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
