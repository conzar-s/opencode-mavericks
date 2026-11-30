#!/usr/bin/env python3
"""
66-bun-bsd-no-ip-recvtos-legacy-sdk.py -- guard ECN/TOS sockopts missing on 10.9.

CI run 46320691029 failed with:

    ../../packages/bun-usockets/src/bsd.c:1636:40: error: use of undeclared
      identifier 'IP_RECVTOS'

IP_RECVTOS/IPV6_RECVTCLASS are not present in the OS X 10.9 SDK headers. The
code only uses them to request ECN/TOS ancillary data on UDP sockets; when the
SDK lacks them, skip the setsockopt call. This is compile-time guarding only -
no hard dyld imports. Modern SDKs still compile the original calls.

Idempotent; verifies itself.
"""
import pathlib
import sys

MARKER = "Mavericks port: 10.9 SDK lacks IP_RECVTOS/IPV6_RECVTCLASS"

OLD = """    /* These are used for getting the ECN */
    if (setsockopt(fd, IPPROTO_IPV6, IPV6_RECVTCLASS, &enabled, sizeof(enabled)) == -1) {
        if (errno == ENOPROTOOPT || errno == EINVAL) {
            setsockopt(fd, IPPROTO_IP, IP_RECVTOS, &enabled, sizeof(enabled));
        }
    }
"""

NEW = f"""    /* These are used for getting the ECN */
    /* {MARKER} */
#if defined(IPV6_RECVTCLASS)
    if (setsockopt(fd, IPPROTO_IPV6, IPV6_RECVTCLASS, &enabled, sizeof(enabled)) == -1) {{
        if (errno == ENOPROTOOPT || errno == EINVAL) {{
#if defined(IP_RECVTOS)
            setsockopt(fd, IPPROTO_IP, IP_RECVTOS, &enabled, sizeof(enabled));
#else
            (void)enabled;
#endif
        }}
    }}
#elif defined(IP_RECVTOS)
    setsockopt(fd, IPPROTO_IP, IP_RECVTOS, &enabled, sizeof(enabled));
#else
    (void)enabled;
#endif
"""

INVARIANTS = (
    MARKER,
    "#if defined(IPV6_RECVTCLASS)",
    "#if defined(IP_RECVTOS)",
    "setsockopt(fd, IPPROTO_IPV6, IPV6_RECVTCLASS, &enabled, sizeof(enabled))",
    "setsockopt(fd, IPPROTO_IP, IP_RECVTOS, &enabled, sizeof(enabled))",
)


def fail(msg):
    sys.stderr.write(f"66-bun-bsd-no-ip-recvtos-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 66-bun-bsd-no-ip-recvtos-legacy-sdk.py <bsd.c>")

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

    count = src.count(OLD)
    if count != 1:
        return fail(f"{path}: expected exactly one ECN setsockopt anchor, found {count}")

    src = src.replace(OLD, NEW, 1)
    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{path}: postcondition failed: {needle!r}")
    path.write_text(src, encoding="utf-8")
    print(f"patched {path}: guarded IP_RECVTOS/IPV6_RECVTCLASS for 10.9 SDK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
