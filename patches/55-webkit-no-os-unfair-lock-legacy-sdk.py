#!/usr/bin/env python3
"""
55-webkit-no-os-unfair-lock-legacy-sdk.py — replace 10.12-only os_unfair_lock.

CI run 46234341291 failed with:

    Source/bmalloc/libpas/src/libpas/pas_lock.h:67:10:
      fatal error: 'os/lock.h' file not found

`os_unfair_lock` and <os/lock.h> were introduced in OS X 10.12. libpas uses
it unconditionally on Darwin, and the private SPI header path is unavailable
in the 10.9 SDK. Add a pthread_mutex implementation for deployment targets
below 10.12; the modern os_unfair_lock path is untouched.

Also make WTF's ENABLE_UNFAIR_LOCK feature check respect the same deployment
floor, so a stray newer header on the include path cannot re-enable it.

Idempotent; verifies both files.
"""
import pathlib
import sys

MARKER = "Mavericks port: os_unfair_lock is 10.12+"

PAS_LOCK_OLD = """PAS_END_EXTERN_C;

#if PAS_OS(DARWIN)

#if defined(__has_include) && __has_include(<os/lock_private.h>) && (defined(LIBPAS) || defined(PAS_BMALLOC))
"""

PAS_LOCK_NEW = """PAS_END_EXTERN_C;

// Mavericks port: os_unfair_lock is 10.12+. libpas needs a real lock on 10.9;
// pthread_mutex is available in every SDK we support and adds no hard imports
// beyond libSystem.
#ifndef PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200
#define PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK 0
#else
#define PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK 1
#endif
#endif

#if PAS_OS(DARWIN) && !PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK

#include <errno.h>
#include <pthread.h>

PAS_BEGIN_EXTERN_C;

struct pas_lock;
typedef struct pas_lock pas_lock;

struct pas_lock {
    pthread_mutex_t mutex;
    pthread_t owner;
    bool locked;
};

#define PAS_LOCK_INITIALIZER ((pas_lock){ .mutex = PTHREAD_MUTEX_INITIALIZER, .owner = 0, .locked = false })

static inline void pas_lock_construct(pas_lock* lock)
{
    *lock = PAS_LOCK_INITIALIZER;
}

static inline void pas_lock_construct_disabled(pas_lock* lock)
{
    pas_zero_memory(lock, sizeof(pas_lock));
}

static inline void pas_lock_lock(pas_lock* lock)
{
    int result;
    if (PAS_LOCK_VERBOSE)
        pas_log("Thread %p Locking lock %p\\n", pthread_self(), lock);
    pas_race_test_will_lock(lock);
    result = pthread_mutex_lock(&lock->mutex);
    PAS_ASSERT(!result);
    PAS_UNUSED_PARAM(result);
    lock->owner = pthread_self();
    lock->locked = true;
    pas_race_test_did_lock(lock);
}

static inline bool pas_lock_try_lock(pas_lock* lock)
{
    if (PAS_LOCK_VERBOSE)
        pas_log("Thread %p Trylocking lock %p\\n", pthread_self(), lock);
    int result = pthread_mutex_trylock(&lock->mutex);
    if (result == EBUSY)
        return false;
    PAS_ASSERT(!result);
    lock->owner = pthread_self();
    lock->locked = true;
    pas_race_test_did_try_lock(lock);
    return true;
}

static inline void pas_lock_unlock(pas_lock* lock)
{
    int result;
    if (PAS_LOCK_VERBOSE)
        pas_log("Thread %p Unlocking lock %p\\n", pthread_self(), lock);
    pas_race_test_will_unlock(lock);
    lock->locked = false;
    lock->owner = 0;
    result = pthread_mutex_unlock(&lock->mutex);
    PAS_ASSERT(!result);
    PAS_UNUSED_PARAM(result);
}

static inline void pas_lock_assert_held(pas_lock* lock)
{
    PAS_ASSERT(lock->locked);
    PAS_ASSERT(pthread_equal(lock->owner, pthread_self()));
}

static inline void pas_lock_testing_assert_held(pas_lock* lock)
{
    if (PAS_ENABLE_TESTING) {
        PAS_TESTING_ASSERT(lock->locked);
        PAS_TESTING_ASSERT(pthread_equal(lock->owner, pthread_self()));
    }
}

PAS_END_EXTERN_C;

#elif PAS_OS(DARWIN)

#if defined(__has_include) && __has_include(<os/lock_private.h>) && (defined(LIBPAS) || defined(PAS_BMALLOC))
"""

PLATFORM_ENABLE_OLD = """#if __has_include(<os/lock.h>) && !defined(ENABLE_UNFAIR_LOCK)
#define ENABLE_UNFAIR_LOCK 1
#endif
"""

PLATFORM_ENABLE_NEW = """// Mavericks port: os_unfair_lock is 10.12+. Do not let a stray newer header
// re-enable WTF's UnfairLock in a 10.9 deployment build.
#if __has_include(<os/lock.h>) && !defined(ENABLE_UNFAIR_LOCK) && !(PLATFORM(MAC) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200)
#define ENABLE_UNFAIR_LOCK 1
#endif
"""

INVARIANTS = {
    "pas_lock.h": (
        MARKER,
        "#define PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK 0",
        "#if PAS_OS(DARWIN) && !PAS_MAVERICKS_HAS_OS_UNFAIR_LOCK",
        "pthread_mutex_t mutex;",
        "#elif PAS_OS(DARWIN)",
    ),
    "PlatformEnableCocoa.h": (
        MARKER,
        "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200",
        "#define ENABLE_UNFAIR_LOCK 1",
    ),
}


def fail(msg):
    sys.stderr.write(f"55-webkit-no-os-unfair-lock-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 3:
        return fail(
            "usage: 55-webkit-no-os-unfair-lock-legacy-sdk.py "
            "<pas_lock.h> <PlatformEnableCocoa.h>"
        )

    paths = {"pas_lock.h": pathlib.Path(sys.argv[1]), "PlatformEnableCocoa.h": pathlib.Path(sys.argv[2])}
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

    for key, old, new in (
        ("pas_lock.h", PAS_LOCK_OLD, PAS_LOCK_NEW),
        ("PlatformEnableCocoa.h", PLATFORM_ENABLE_OLD, PLATFORM_ENABLE_NEW),
    ):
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
    print("patched 2 files: os_unfair_lock is 10.12+ only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
