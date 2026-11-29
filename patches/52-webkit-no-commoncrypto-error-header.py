#!/usr/bin/env python3
"""
52-webkit-no-commoncrypto-error-header.py — build bmalloc's RNG against the 10.9 SDK.

CI run 46230508096 failed in Source/bmalloc/bmalloc/CryptoRandom.cpp with:

    fatal error: 'CommonCrypto/CommonCryptoError.h' file not found

The pinned WebKit includes <CommonCrypto/CommonCryptoError.h> and
<CommonCrypto/CommonRandom.h> unconditionally on Darwin and calls
`CCRandomGenerateBytes`. Both the error header and the random API arrived
after OS X 10.9. The same file already has a complete `/dev/urandom` ARC4 seed
path for non-Darwin platforms, so use that path on 10.9 too.

MacPorts `legacy-support` is the literal package for this problem: it supplies
a <CommonCrypto/CommonRandom.h> wrapper with a `/dev/urandom`-style fallback.
It is not used here because its prebuilt library is host-architecture (arm64
on macos-latest) and its header needs an explicit insecure-CCRANDOM opt-in;
neither would help an x86_64/10.9 cross-build. This patch applies the same
precedent directly to the one WebKit call site.

Idempotent; verifies both the include gate and the RNG branch.
"""
import pathlib
import sys

MARKER = "Mavericks port: CCRandomGenerateBytes is 10.10+"

OLD_INCLUDES = """#if !BOS(DARWIN) && !BOS(WINDOWS)
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#endif

#if BOS(DARWIN)
#include <CommonCrypto/CommonCryptoError.h>
#include <CommonCrypto/CommonRandom.h>
#endif
"""

NEW_INCLUDES = """#if !BOS(DARWIN) && !BOS(WINDOWS)
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#endif

// Mavericks port: CCRandomGenerateBytes is 10.10+. Gate CommonCrypto's random
// headers on the deployment target and reuse the /dev/urandom ARC4 seed path
// below on 10.9.
#define BMALLOC_HAS_COMMONCRYPTO_RANDOM 0
#if BOS(DARWIN)
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 101000
#include <CommonCrypto/CommonCryptoError.h>
#include <CommonCrypto/CommonRandom.h>
#undef BMALLOC_HAS_COMMONCRYPTO_RANDOM
#define BMALLOC_HAS_COMMONCRYPTO_RANDOM 1
#else
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#endif
#endif
"""

OLD_STIR = """#if BOS(DARWIN)
    RELEASE_BASSERT(!CCRandomGenerateBytes(randomness, length));
#elif BOS(WINDOWS)
"""

NEW_STIR = """#if BMALLOC_HAS_COMMONCRYPTO_RANDOM
    RELEASE_BASSERT(!CCRandomGenerateBytes(randomness, length));
#elif BOS(WINDOWS)
"""


def fail(msg):
    sys.stderr.write(f"52-webkit-no-commoncrypto-error-header.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 52-webkit-no-commoncrypto-error-header.py <WebKit/Source/bmalloc/bmalloc/CryptoRandom.cpp>")

    p = pathlib.Path(sys.argv[1])
    if not p.is_file():
        return fail(f"no such file: {p}")
    src = p.read_text(encoding="utf-8")

    if MARKER in src:
        expected = (
            "#define BMALLOC_HAS_COMMONCRYPTO_RANDOM 0",
            "#define BMALLOC_HAS_COMMONCRYPTO_RANDOM 1",
            "#if BMALLOC_HAS_COMMONCRYPTO_RANDOM",
            "#include <CommonCrypto/CommonCryptoError.h>",
            "#include <CommonCrypto/CommonRandom.h>",
        )
        if all(src.count(needle) == 1 for needle in expected) and OLD_STIR not in src:
            print(f"already patched: {p}")
            return 0
        return fail(f"{p}: marker present but gate is incomplete")

    if src.count(OLD_INCLUDES) != 1:
        return fail(f"{p}: expected exactly one CommonCrypto include block, found {src.count(OLD_INCLUDES)}")
    if src.count(OLD_STIR) != 1:
        return fail(f"{p}: expected exactly one CCRandomGenerateBytes branch, found {src.count(OLD_STIR)}")

    src = src.replace(OLD_INCLUDES, NEW_INCLUDES, 1)
    src = src.replace(OLD_STIR, NEW_STIR, 1)

    if src.count("#include <CommonCrypto/CommonCryptoError.h>") != 1:
        return fail(f"{p}: postcondition failed: CommonCryptoError include count")
    if src.count("RELEASE_BASSERT(!CCRandomGenerateBytes(randomness, length));") != 1:
        return fail(f"{p}: postcondition failed: CCRandomGenerateBytes call count")
    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: CommonCrypto RNG is 10.10+ only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
