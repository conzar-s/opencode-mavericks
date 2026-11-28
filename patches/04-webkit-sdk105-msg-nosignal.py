#!/usr/bin/env python3
"""
04-webkit-sdk105-msg-nosignal.py — provide MSG_NOSIGNAL for an older SDK
(e.g. the 10.15 fallback) in JSC's remote-inspector socket transport.

RemoteInspectorSocketPOSIX.cpp calls ::recv/::send with MSG_NOSIGNAL. Darwin
only gained the flag in an SDK newer than 10.15 (sys/socket.h in the host SDK:
`#define MSG_NOSIGNAL 0x80000`), so against a 10.15 fallback SDK the TU fails
with "use of undeclared identifier 'MSG_NOSIGNAL'". WebKit already models the
fallback this way for other platforms — ConnectionUnix.cpp defines
`#define MSG_NOSIGNAL 0` — and 0 is the safe value here: the 10.9 kernel does
not recognize the 0x80000 bit, and passing an unrecognized flag risks EINVAL.

Fix: guarded fallback matching WebKit's own precedent. A no-op on platforms
where the header already defines the flag.

Idempotent: applying twice is a no-op; the guarded define is the invariant.
"""
import sys
import pathlib

ANCHOR = '#include <wtf/UniStdExtras.h>'

GUARD = [
    '#include <wtf/UniStdExtras.h>',
    '',
    '#ifndef MSG_NOSIGNAL',
    "/* Mavericks port (older SDK, e.g. 10.15 fallback): sys/socket.h predates MSG_NOSIGNAL (added in a",
    " * newer SDK). Match WebKit's own fallback (ConnectionUnix.cpp): 0, since",
    ' * the 10.9 kernel rejects the modern 0x80000 bit as an unknown flag. */',
    '#define MSG_NOSIGNAL 0',
    '#endif',
]


def find_seq(lines, seq):
    n = len(seq)
    for i in range(len(lines) - n + 1):
        if lines[i:i + n] == seq:
            return i
    return -1


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: 04-webkit-sdk105-msg-nosignal.py <RemoteInspectorSocketPOSIX.cpp>\n")
        return 2
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.stderr.write(f"04-webkit-sdk105-msg-nosignal.py: missing {path}\n")
        return 2
    lines = path.read_text().splitlines()

    if any('#define MSG_NOSIGNAL' in l for l in lines):
        sys.stdout.write(f"{path}: already patched — OK\n")
        return 0

    i = None
    for idx, l in enumerate(lines):
        if l.strip() == ANCHOR:
            i = idx
            break
    if i is None:
        sys.stderr.write(f"{path}: expected '#include <wtf/UniStdExtras.h>' not found\n")
        return 2

    lines = lines[:i] + GUARD + lines[i + 1:]
    path.write_text('\n'.join(lines) + '\n')
    sys.stdout.write(f"{path}: patched (fallback MSG_NOSIGNAL=0, WebKit precedent)\n")
    return 0


if __name__ == '__main__':
    sys.exit(main())