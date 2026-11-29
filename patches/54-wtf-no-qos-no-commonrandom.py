#!/usr/bin/env python3
"""
54-wtf-no-qos-no-commonrandom.py — finish the 10.10+ API purge in WTF.

After patches 52/53, a sparse scan of the pinned WebKit found two more places
that would break the 10.9 cross-build:

  * Source/WTF/wtf/PlatformHave.h enables HAVE_QOS_CLASSES for all COCOA,
    which pulls qos_class_t, pthread_get/set_qos_class_np, and
    pthread_attr_set_qos_class_np into Threading.cpp / ThreadingPOSIX.cpp.
  * Source/WTF/wtf/RandomDevice.cpp includes CommonRandom.h and calls
    CCRandomGenerateBytes unconditionally on Darwin.

Gate HAVE_QOS_CLASSES on the deployment target (WTF already has a portable QOS
enum fallback) and reuse a local /dev/urandom descriptor on 10.9. RandomDevice.h
has no m_fd member on Darwin, so the fallback cannot use the non-Darwin branch
as-is. The /dev/urandom read loop calls crashUnableToReadFromURandom(), which
upstream only defines for !OS(DARWIN), so the helper guard must be widened for
the legacy Darwin path (and the open failure uses its sibling helper).

Idempotent; verifies both files.
"""
import pathlib
import sys

MARKER = "Mavericks port: 10.10+ APIs"

PLATFORM_HAVE_OLD = """#if !defined(HAVE_QOS_CLASSES) && PLATFORM(COCOA)
#define HAVE_QOS_CLASSES 1
#endif
"""

PLATFORM_HAVE_NEW = """// Mavericks port: 10.10+ APIs. qos_class_t and the pthread QoS calls do not
// exist in the 10.9 SDK; stay on WTF's portable QOS enum path there.
#if !defined(HAVE_QOS_CLASSES) && PLATFORM(COCOA) && !(OS(DARWIN) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000)
#define HAVE_QOS_CLASSES 1
#endif
"""

RANDOM_INCLUDE_OLD = """#if OS(DARWIN)
#include <CommonCrypto/CommonCryptor.h>
#include <CommonCrypto/CommonRandom.h>
#endif
"""

RANDOM_INCLUDE_NEW = """// Mavericks port: 10.10+ APIs. CCRandomGenerateBytes and CommonRandom.h do
// not exist in the 10.9 SDK. RandomDevice.h has no m_fd member on Darwin, so
// the fallback below opens a local /dev/urandom descriptor instead.
#define WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM 0
#if OS(DARWIN)
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 101000
#include <CommonCrypto/CommonCryptor.h>
#include <CommonCrypto/CommonRandom.h>
#undef WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM
#define WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM 1
#else
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#endif
#endif
"""

RANDOM_HELPERS_OLD = """#if !OS(DARWIN) && !OS(FUCHSIA) && OS(UNIX)
NEVER_INLINE NO_RETURN_DUE_TO_CRASH static void crashUnableToOpenURandom()
"""

RANDOM_HELPERS_NEW = """// Mavericks port: the 10.9 /dev/urandom fallback below also needs these
// crash helpers, even though it runs on Darwin.
#if (!OS(DARWIN) || !WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM) && !OS(FUCHSIA) && OS(UNIX)
NEVER_INLINE NO_RETURN_DUE_TO_CRASH static void crashUnableToOpenURandom()
"""

RANDOM_BODY_OLD = """#if OS(DARWIN)
    RELEASE_ASSERT(!CCRandomGenerateBytes(buffer.data(), buffer.size()));
#elif OS(FUCHSIA)
    zx_cprng_draw(buffer.data(), buffer.size());
#elif OS(UNIX)
    ssize_t amountRead = 0;
    while (static_cast<size_t>(amountRead) < buffer.size()) {
        WTF_ALLOW_UNSAFE_BUFFER_USAGE_BEGIN
        ssize_t currentRead = read(m_fd, buffer.data() + amountRead, buffer.size() - amountRead);
        WTF_ALLOW_UNSAFE_BUFFER_USAGE_END
        // We need to check for both EAGAIN and EINTR since on some systems /dev/urandom
        // is blocking and on others it is non-blocking.
        if (currentRead == -1) {
            if (!(errno == EAGAIN || errno == EINTR))
                crashUnableToReadFromURandom();
        } else
            amountRead += currentRead;
    }
"""

RANDOM_BODY_NEW = """#if OS(DARWIN) && WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM
    RELEASE_ASSERT(!CCRandomGenerateBytes(buffer.data(), buffer.size()));
#elif OS(FUCHSIA)
    zx_cprng_draw(buffer.data(), buffer.size());
#elif OS(UNIX)
#if OS(DARWIN)
    // Legacy Darwin has no m_fd member; keep the descriptor local and static.
    static int urandomFD = -1;
    if (urandomFD < 0) {
        int ret;
        do {
            ret = open("/dev/urandom", O_RDONLY, 0);
        } while (ret == -1 && errno == EINTR);
        if (ret < 0)
            crashUnableToOpenURandom();
        urandomFD = ret;
    }
    int readFD = urandomFD;
#else
    int readFD = m_fd;
#endif
    ssize_t amountRead = 0;
    while (static_cast<size_t>(amountRead) < buffer.size()) {
        WTF_ALLOW_UNSAFE_BUFFER_USAGE_BEGIN
        ssize_t currentRead = read(readFD, buffer.data() + amountRead, buffer.size() - amountRead);
        WTF_ALLOW_UNSAFE_BUFFER_USAGE_END
        // We need to check for both EAGAIN and EINTR since on some systems /dev/urandom
        // is blocking and on others it is non-blocking.
        if (currentRead == -1) {
            if (!(errno == EAGAIN || errno == EINTR))
                crashUnableToReadFromURandom();
        } else
            amountRead += currentRead;
    }
"""

INVARIANTS = {
    "PlatformHave.h": (MARKER, "#define HAVE_QOS_CLASSES 1", "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000"),
    "RandomDevice.cpp": (
        MARKER,
        "#define WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM 0",
        "#define WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM 1",
        "#if OS(DARWIN) && WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM",
        "#if (!OS(DARWIN) || !WTF_MAVERICKS_HAS_COMMONCRYPTO_RANDOM) && !OS(FUCHSIA) && OS(UNIX)",
        'open("/dev/urandom", O_RDONLY, 0)',
        "crashUnableToOpenURandom();",
        "crashUnableToReadFromURandom();",
        "ssize_t currentRead = read(readFD,",
    ),
}


def fail(msg):
    sys.stderr.write(f"54-wtf-no-qos-no-commonrandom.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 3:
        return fail("usage: 54-wtf-no-qos-no-commonrandom.py <PlatformHave.h> <RandomDevice.cpp>")

    paths = {"PlatformHave.h": pathlib.Path(sys.argv[1]), "RandomDevice.cpp": pathlib.Path(sys.argv[2])}
    texts = {}
    for key, p in paths.items():
        if not p.is_file():
            return fail(f"{key}: no such file: {p}")
        texts[key] = p.read_text(encoding="utf-8")

    if all(MARKER in src for src in texts.values()):
        for key, needles in INVARIANTS.items():
            src = texts[key]
            if not all(needle in src for needle in needles):
                return fail(f"{key}: marker present but gate is incomplete")
        print("already patched: " + ", ".join(str(p) for p in paths.values()))
        return 0

    if any(MARKER in src for src in texts.values()):
        return fail("patch applied to only one file; restore the WebKit source and rerun")

    edits = (
        ("PlatformHave.h", PLATFORM_HAVE_OLD, PLATFORM_HAVE_NEW),
        ("RandomDevice.cpp", RANDOM_INCLUDE_OLD, RANDOM_INCLUDE_NEW),
        ("RandomDevice.cpp", RANDOM_HELPERS_OLD, RANDOM_HELPERS_NEW),
        ("RandomDevice.cpp", RANDOM_BODY_OLD, RANDOM_BODY_NEW),
    )
    for key, old, new in edits:
        src = texts[key]
        count = src.count(old)
        if count != 1:
            return fail(f"{key}: expected exactly one anchor, found {count}")
        texts[key] = src.replace(old, new, 1)

    for key, needles in INVARIANTS.items():
        src = texts[key]
        for needle in needles:
            if needle not in src:
                return fail(f"{key}: postcondition failed: {needle!r} missing")

    for key, p in paths.items():
        p.write_text(texts[key], encoding="utf-8")
    print("patched 2 files: WTF is free of 10.10+ QoS/CommonRandom calls on 10.9 (urandom helpers available)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
