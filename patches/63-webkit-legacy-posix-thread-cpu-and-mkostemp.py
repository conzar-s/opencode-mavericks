#!/usr/bin/env python3
"""
63-webkit-legacy-posix-thread-cpu-and-mkostemp.py -- keep WTF POSIX helpers 10.9-safe.

CI run 46256985513 failed while building WebKit against MacOSX10.9.sdk:

    Source/WTF/wtf/posix/CPUTimePOSIX.cpp:50:29: error: use of undeclared
      identifier 'CLOCK_THREAD_CPUTIME_ID'
    Source/WTF/wtf/posix/FileSystemPOSIX.cpp:191:37: error: use of undeclared
      identifier 'mkostemp'; did you mean 'mkstemps'?

10.9 has neither clock_gettime/CLOCK_THREAD_CPUTIME_ID nor mkostemp. Both are
compile-time failures, and declaring the missing symbols would only turn them
into hard dyld imports, so this patch uses APIs the 10.9 SDK actually has:

  * CPUTime::forCurrentThread() uses thread_info(THREAD_BASIC_INFO) on Darwin
    deployment targets below 10.12. Its user_time + system_time are the same
    per-thread CPU time clock_gettime(CLOCK_THREAD_CPUTIME_ID) would return.
  * openTemporaryFile() uses mkstemp() and sets FD_CLOEXEC itself below 10.10,
    matching mkostemp(path, O_CLOEXEC)'s observable behaviour.

Modern targets keep the original code paths. Idempotent; verifies itself.
"""
import pathlib
import sys

CPU_MARKER = "Mavericks port: clock_gettime thread CPU time is 10.12+"
FS_MARKER = "Mavericks port: mkostemp is 10.10+"

CPU_GATE = (
    "#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && "
    "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200"
)
FS_GATE = (
    "#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && "
    "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000"
)

CPU_OLD_INCLUDE = """#include <sys/resource.h>
#include <time.h>
"""
CPU_NEW_INCLUDE = f"""#include <sys/resource.h>
#include <time.h>

{CPU_GATE}
// Mavericks port: clock_gettime thread CPU time is 10.12+. Mach's
// thread_basic_info gives per-thread user+system CPU time on 10.9; unlike
// declaring the missing symbol, this creates no hard post-10.9 import.
#include <mach/mach.h>
#define MAVERICKS_LEGACY_THREAD_CPU_TIME 1
#else
#define MAVERICKS_LEGACY_THREAD_CPU_TIME 0
#endif
"""

CPU_OLD_FUNC = """Seconds CPUTime::forCurrentThread()
{
    struct timespec ts { };
    int ret = clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    RELEASE_ASSERT(!ret);
    return Seconds(ts.tv_sec) + Seconds::fromNanoseconds(ts.tv_nsec);
}
"""
CPU_NEW_FUNC = """Seconds CPUTime::forCurrentThread()
{
#if MAVERICKS_LEGACY_THREAD_CPU_TIME
    thread_basic_info_data_t info { };
    mach_msg_type_number_t count = THREAD_BASIC_INFO_COUNT;
    mach_port_t thread = mach_thread_self();
    kern_return_t ret = thread_info(thread, THREAD_BASIC_INFO, reinterpret_cast<thread_info_t>(&info), &count);
    mach_port_deallocate(mach_task_self(), thread);
    RELEASE_ASSERT(ret == KERN_SUCCESS);
    auto microseconds = (static_cast<long long>(info.user_time.seconds) + static_cast<long long>(info.system_time.seconds)) * 1000000
        + info.user_time.microseconds + info.system_time.microseconds;
    return Seconds::fromMicroseconds(microseconds);
#else
    struct timespec ts { };
    int ret = clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    RELEASE_ASSERT(!ret);
    return Seconds(ts.tv_sec) + Seconds::fromNanoseconds(ts.tv_nsec);
#endif
}
"""

FS_OLD_INCLUDE = """#include <wtf/text/WTFString.h>

#if USE(GLIB)
"""
FS_NEW_INCLUDE = f"""#include <wtf/text/WTFString.h>

{FS_GATE}
// Mavericks port: mkostemp is 10.10+. mkstemp plus FD_CLOEXEC gives us the
// same close-on-exec temporary file without a hard post-10.9 import.
#define MAVERICKS_LEGACY_MKOSTEMP 1
static int mavericksMkostemp(char* path)
{{
    int fd = mkstemp(path);
    if (fd < 0)
        return fd;
    int flags = fcntl(fd, F_GETFD);
    if (flags < 0 || fcntl(fd, F_SETFD, flags | FD_CLOEXEC) < 0) {{
        close(fd);
        return -1;
    }}
    return fd;
}}
#else
#define MAVERICKS_LEGACY_MKOSTEMP 0
#endif

#if USE(GLIB)
"""

FS_OLD_CALL = "    auto handle = FileHandle::adopt(mkostemp(buffer.mutableSpan().data(), O_CLOEXEC));\n"
FS_NEW_CALL = """#if MAVERICKS_LEGACY_MKOSTEMP
    auto handle = FileHandle::adopt(mavericksMkostemp(buffer.mutableSpan().data()));
#else
    auto handle = FileHandle::adopt(mkostemp(buffer.mutableSpan().data(), O_CLOEXEC));
#endif
"""

CPU_INVARIANTS = (
    CPU_MARKER,
    CPU_GATE,
    "#include <mach/mach.h>",
    "#define MAVERICKS_LEGACY_THREAD_CPU_TIME 1",
    "#define MAVERICKS_LEGACY_THREAD_CPU_TIME 0",
    "thread_info(thread, THREAD_BASIC_INFO, reinterpret_cast<thread_info_t>(&info), &count)",
    "mach_port_deallocate(mach_task_self(), thread)",
    "#if MAVERICKS_LEGACY_THREAD_CPU_TIME",
    "clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts)",
)

FS_INVARIANTS = (
    FS_MARKER,
    FS_GATE,
    "#define MAVERICKS_LEGACY_MKOSTEMP 1",
    "#define MAVERICKS_LEGACY_MKOSTEMP 0",
    "static int mavericksMkostemp(char* path)",
    "int fd = mkstemp(path)",
    "fcntl(fd, F_SETFD, flags | FD_CLOEXEC)",
    "#if MAVERICKS_LEGACY_MKOSTEMP",
    "auto handle = FileHandle::adopt(mavericksMkostemp(buffer.mutableSpan().data()))",
    "mkostemp(buffer.mutableSpan().data(), O_CLOEXEC)",
)


def fail(msg):
    sys.stderr.write(f"63-webkit-legacy-posix-thread-cpu-and-mkostemp.py: {msg}\n")
    return 2


def check(path, invariants):
    src = path.read_text(encoding="utf-8")
    for needle in invariants:
        if needle not in src:
            return fail(f"{path}: marker present but invariant missing: {needle!r}")
    print(f"already patched: {path}")
    return 0


def apply(path, edits, invariants, label):
    src = path.read_text(encoding="utf-8")
    for old, new, name in edits:
        count = src.count(old)
        if count != 1:
            return fail(f"{path}: expected exactly one {name} anchor, found {count}")
        src = src.replace(old, new, 1)
    for needle in invariants:
        if needle not in src:
            return fail(f"{path}: postcondition failed: {needle!r} missing")
    path.write_text(src, encoding="utf-8")
    print(f"patched {path}: {label}")
    return 0


def main():
    if len(sys.argv) != 3:
        return fail("usage: 63-webkit-legacy-posix-thread-cpu-and-mkostemp.py "
                    "<CPUTimePOSIX.cpp> <FileSystemPOSIX.cpp>")

    cpu = pathlib.Path(sys.argv[1])
    fs = pathlib.Path(sys.argv[2])
    for p in (cpu, fs):
        if not p.is_file():
            return fail(f"no such file: {p}")

    cpu_marked = CPU_MARKER in cpu.read_text(encoding="utf-8")
    fs_marked = FS_MARKER in fs.read_text(encoding="utf-8")
    if cpu_marked or fs_marked:
        if not (cpu_marked and fs_marked):
            return fail("patch applied to only one file; restore WebKit and rerun")
        rc = check(cpu, CPU_INVARIANTS)
        if rc:
            return rc
        return check(fs, FS_INVARIANTS)

    rc = apply(cpu, (
        (CPU_OLD_INCLUDE, CPU_NEW_INCLUDE, "Mach thread-info include"),
        (CPU_OLD_FUNC, CPU_NEW_FUNC, "CPUTime::forCurrentThread"),
    ), CPU_INVARIANTS, "10.9 uses thread_basic_info for per-thread CPU time")
    if rc:
        return rc
    return apply(fs, (
        (FS_OLD_INCLUDE, FS_NEW_INCLUDE, "mkstemp helper"),
        (FS_OLD_CALL, FS_NEW_CALL, "mkostemp call site"),
    ), FS_INVARIANTS, "10.9 uses mkstemp + FD_CLOEXEC")


if __name__ == "__main__":
    raise SystemExit(main())
