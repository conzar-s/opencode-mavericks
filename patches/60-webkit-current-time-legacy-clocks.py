#!/usr/bin/env python3
"""
60-webkit-current-time-legacy-clocks.py -- use 10.9 clock APIs in WTF.

CI run 46244042878 failed while building CurrentTime.cpp:

    error: use of undeclared identifier 'CLOCK_REALTIME'
    error: use of undeclared identifier 'mach_approximate_time'
    error: use of undeclared identifier 'mach_continuous_time'
    error: use of undeclared identifier 'mach_continuous_approximate_time'

clock_gettime()/CLOCK_REALTIME and the three continuous/approximate Mach
clocks all arrived in OS X 10.10/10.12; the 10.9 SDK declares none of them.
Use gettimeofday() for wall time and mach_absolute_time() for the three
monotonic-ish clocks when the deployment target is below 10.12. Modern macOS
keeps every original call site unchanged.

Idempotent; verifies its own invariants.
"""
import pathlib
import sys

MARKER = "Mavericks port: modern Mach clocks are 10.12+"

LEGACY_GATE = (
    "#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && "
    "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200"
)

OLD_INCLUDE = """#if OS(DARWIN)
#include <mach/mach_time.h>
#elif OS(WINDOWS)
#include <windows.h>
#include <math.h>
#include <stdint.h>
#include <time.h>
#else
#include <sys/time.h>
#include <time.h>
#endif
"""

NEW_INCLUDE = f"""#if OS(DARWIN)
#include <mach/mach_time.h>
#elif OS(WINDOWS)
#include <windows.h>
#include <math.h>
#include <stdint.h>
#include <time.h>
#else
#include <sys/time.h>
#include <time.h>
#endif

{LEGACY_GATE}
// Mavericks port: modern Mach clocks are 10.12+. Define the gate for every
// platform (-Wundef builds are strict) and add <sys/time.h> only where the
// gettimeofday fallback below actually needs it.
#define MAVERICKS_LEGACY_CLOCKS 1
#else
#define MAVERICKS_LEGACY_CLOCKS 0
#endif

#if OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS
#include <sys/time.h>
#endif
"""

OLD_WALL = """#else

Int128 currentTimeInNanoseconds()
{
    struct timespec ts { };
    clock_gettime(CLOCK_REALTIME, &ts);
    return (static_cast<Int128>(ts.tv_sec) * 1'000'000'000) + ts.tv_nsec;
}

static inline double currentTime()
{
    struct timespec ts { };
    clock_gettime(CLOCK_REALTIME, &ts);
    return static_cast<double>(ts.tv_sec) + ts.tv_nsec / 1'000'000'000.0;
}

#endif
"""

NEW_WALL = """#elif OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS

Int128 currentTimeInNanoseconds()
{
    struct timeval tv { };
    gettimeofday(&tv, nullptr);
    return (static_cast<Int128>(tv.tv_sec) * 1'000'000) + static_cast<Int128>(tv.tv_usec) * 1000;
}

static inline double currentTime()
{
    struct timeval tv { };
    gettimeofday(&tv, nullptr);
    return static_cast<double>(tv.tv_sec) + tv.tv_usec / 1'000'000.0;
}

#else

Int128 currentTimeInNanoseconds()
{
    struct timespec ts { };
    clock_gettime(CLOCK_REALTIME, &ts);
    return (static_cast<Int128>(ts.tv_sec) * 1'000'000'000) + ts.tv_nsec;
}

static inline double currentTime()
{
    struct timespec ts { };
    clock_gettime(CLOCK_REALTIME, &ts);
    return static_cast<double>(ts.tv_sec) + ts.tv_nsec / 1'000'000'000.0;
}

#endif
"""

APPROX_OLD = """#elif OS(DARWIN)
    return fromMachApproximateTime(mach_approximate_time());
"""

APPROX_NEW = """#elif OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS
    // Mavericks port: mach_approximate_time is 10.12+; mach_absolute_time is.
    return fromMachApproximateTime(mach_absolute_time());
#elif OS(DARWIN)
    return fromMachApproximateTime(mach_approximate_time());
"""

CONTINUOUS_OLD = """#if OS(DARWIN)
    return fromMachContinuousTime(mach_continuous_time());
"""

CONTINUOUS_NEW = """#if OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS
    // Mavericks port: mach_continuous_time is 10.12+; mach_absolute_time is.
    return fromMachContinuousTime(mach_absolute_time());
#elif OS(DARWIN)
    return fromMachContinuousTime(mach_continuous_time());
"""

CONTINUOUS_APPROX_OLD = """#if OS(DARWIN)
    return fromMachContinuousApproximateTime(mach_continuous_approximate_time());
"""

CONTINUOUS_APPROX_NEW = """#if OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS
    // Mavericks port: mach_continuous_approximate_time is 10.12+; mach_absolute_time is.
    return fromMachContinuousApproximateTime(mach_absolute_time());
#elif OS(DARWIN)
    return fromMachContinuousApproximateTime(mach_continuous_approximate_time());
"""

EDITS = (
    (OLD_INCLUDE, NEW_INCLUDE, "legacy clock gate"),
    (OLD_WALL, NEW_WALL, "wall clock fallback"),
    (APPROX_OLD, APPROX_NEW, "ApproximateTime::now"),
    (CONTINUOUS_OLD, CONTINUOUS_NEW, "ContinuousTime::now"),
    (CONTINUOUS_APPROX_OLD, CONTINUOUS_APPROX_NEW, "ContinuousApproximateTime::now"),
)

INVARIANTS = (
    MARKER,
    LEGACY_GATE,
    "#define MAVERICKS_LEGACY_CLOCKS 1",
    "#define MAVERICKS_LEGACY_CLOCKS 0",
    "gettimeofday(&tv, nullptr)",
    "#elif OS(DARWIN) && MAVERICKS_LEGACY_CLOCKS",
    "fromMachApproximateTime(mach_absolute_time())",
    "fromMachContinuousTime(mach_absolute_time())",
    "fromMachContinuousApproximateTime(mach_absolute_time())",
    "mach_approximate_time()",
    "mach_continuous_time()",
    "mach_continuous_approximate_time()",
)


def fail(msg):
    sys.stderr.write(f"60-webkit-current-time-legacy-clocks.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 60-webkit-current-time-legacy-clocks.py <webkit/Source/WTF/wtf/CurrentTime.cpp>")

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

    for old, new, label in EDITS:
        count = src.count(old)
        if count != 1:
            return fail(f"{p}: expected exactly one {label} anchor, found {count}")
        src = src.replace(old, new, 1)

    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{p}: postcondition failed: {needle!r} missing")

    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: 10.9 WTF uses gettimeofday/mach_absolute_time")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
