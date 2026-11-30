#!/usr/bin/env python3
"""
67-bun-kqueue-legacy-kevent64-flags.py -- 10.9 SDK kevent64/mach msg compat.

CI run 46326505563 failed in packages/bun-usockets/src/eventing/epoll_kqueue.c:

    error: use of undeclared identifier 'KEVENT_FLAG_IMMEDIATE'
    error: use of undeclared identifier 'KEVENT_FLAG_ERROR_EVENTS'
    error: field designator 'msgh_voucher_port' does not refer to any field in
           type 'mach_msg_header_t'

KEVENT_FLAG_IMMEDIATE/KEVENT_FLAG_ERROR_EVENTS were added after 10.9. Define
them to 0 when missing; callers already handle -1/errno paths, and a zero
timeout gives the non-blocking behavior needed for the immediate drain poll.
msgh_voucher_port was added in 10.10; omit it on older deployment targets.

No new hard dyld imports. Idempotent; verifies itself.
"""
import pathlib
import sys

MARKER = "Mavericks port: 10.9 SDK lacks KEVENT_FLAG_*/msgh_voucher_port"

OLD_FLAGS_ANCHOR = """#ifdef LIBUS_USE_EPOLL

struct us_loop_t *us_create_loop(void *hint, void (*wakeup_cb)(struct us_loop_t *loop), void (*pre_cb)(struct us_loop_t *loop), void (*post_cb)(struct us_loop_t *loop), unsigned int ext_size) {
"""

NEW_FLAGS_ANCHOR = f"""#ifdef LIBUS_USE_EPOLL

/* {MARKER}. KEVENT_FLAG_IMMEDIATE/ERROR_EVENTS arrived after 10.9;
 * defining to 0 keeps kevent64 calls compiling. Immediate polls use an
 * explicit zero timeout instead of relying on the flag. */
#ifndef KEVENT_FLAG_IMMEDIATE
#define KEVENT_FLAG_IMMEDIATE 0
#endif
#ifndef KEVENT_FLAG_ERROR_EVENTS
#define KEVENT_FLAG_ERROR_EVENTS 0
#endif

struct us_loop_t *us_create_loop(void *hint, void (*wakeup_cb)(struct us_loop_t *loop), void (*pre_cb)(struct us_loop_t *loop), void (*post_cb)(struct us_loop_t *loop), unsigned int ext_size) {{
"""

# Simpler: insert defines in the kqueue/non-epoll common area. But the file
# compiles on Linux too (epoll). Better put defines under !LIBUS_USE_EPOLL.
# Let's use a different anchor.

OLD_DRAIN = """        do {
            loop->num_ready_polls = kevent64(loop->fd, NULL, 0, loop->ready_polls, LIBUS_MAX_READY_POLLS, KEVENT_FLAG_IMMEDIATE, NULL);
        } while (IS_EINTR(loop->num_ready_polls));"""

NEW_DRAIN = """#ifndef KEVENT_FLAG_IMMEDIATE
#define KEVENT_FLAG_IMMEDIATE 0
#endif
        {
            static const struct timespec us_immediate_ts = {0, 0};
            do {
                loop->num_ready_polls = kevent64(loop->fd, NULL, 0, loop->ready_polls, LIBUS_MAX_READY_POLLS, KEVENT_FLAG_IMMEDIATE, &us_immediate_ts);
            } while (IS_EINTR(loop->num_ready_polls));
        }"""

OLD_MACH = """    mach_msg_header_t msg = {
        .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0),
        .msgh_size = sizeof(mach_msg_header_t),
        .msgh_remote_port = internal_cb->port,
        .msgh_local_port = MACH_PORT_NULL,
        .msgh_voucher_port = 0,
        .msgh_id = 0,
    };"""

NEW_MACH = f"""    mach_msg_header_t msg = {{
        .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0),
        .msgh_size = sizeof(mach_msg_header_t),
        .msgh_remote_port = internal_cb->port,
        .msgh_local_port = MACH_PORT_NULL,
#if !defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) || __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 101000
        .msgh_voucher_port = 0, /* {MARKER} */
#endif
        .msgh_id = 0,
    }};"""

# Insert flag defines once at file scope for kqueue builds (all kqueue code
# in this file is guarded by many #ifdef LIBUS_USE_EPOLL / #else blocks).
OLD_TOP = """#ifndef WIN32
/* Cannot include this one on Windows */
#include <unistd.h>
#include <stdint.h>
#include <errno.h>
#include <string.h> // memset
#include <mimalloc.h>
#endif

void us_loop_run_bun_tick(struct us_loop_t *loop, const struct timespec* timeout, uint64_t now_ns);"""

NEW_TOP = f"""#ifndef WIN32
/* Cannot include this one on Windows */
#include <unistd.h>
#include <stdint.h>
#include <errno.h>
#include <string.h> // memset
#include <mimalloc.h>
#endif

/* {MARKER}. */
#if !defined(LIBUS_USE_EPOLL)
#ifndef KEVENT_FLAG_IMMEDIATE
#define KEVENT_FLAG_IMMEDIATE 0
#endif
#ifndef KEVENT_FLAG_ERROR_EVENTS
#define KEVENT_FLAG_ERROR_EVENTS 0
#endif
#endif

void us_loop_run_bun_tick(struct us_loop_t *loop, const struct timespec* timeout, uint64_t now_ns);"""

INVARIANTS = (
    MARKER,
    "#ifndef KEVENT_FLAG_IMMEDIATE",
    "#ifndef KEVENT_FLAG_ERROR_EVENTS",
    "us_immediate_ts",
    "KEVENT_FLAG_IMMEDIATE, &us_immediate_ts",
    "msgh_voucher_port = 0, /* " + MARKER + " */",
)


def fail(msg):
    sys.stderr.write(f"67-bun-kqueue-legacy-kevent64-flags.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 67-bun-kqueue-legacy-kevent64-flags.py <epoll_kqueue.c>")

    path = pathlib.Path(sys.argv[1])
    if not path.is_file():
        return fail(f"no such file: {path}")

    src = path.read_text(encoding="utf-8")
    if MARKER in src:
        for needle in INVARIANTS:
            if needle not in src:
                return fail(f"{path}: marker present but invariant missing: {needle!r}")
        print(f"already patched: {path}")
        return 0

    edits = [
        (OLD_TOP, NEW_TOP, "kqueue flag defines"),
        (OLD_DRAIN, NEW_DRAIN, "immediate drain poll"),
        (OLD_MACH, NEW_MACH, "mach_msg msgh_voucher_port"),
    ]
    for old, new, name in edits:
        count = src.count(old)
        if count != 1:
            return fail(f"{path}: expected exactly one {name} anchor, found {count}")
        src = src.replace(old, new, 1)

    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{path}: postcondition failed: {needle!r}")
    path.write_text(src, encoding="utf-8")
    print(f"patched {path}: 10.9 kevent64 flags/msgh_voucher_port compat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
