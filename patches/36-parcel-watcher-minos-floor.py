#!/usr/bin/env python3
"""
36-parcel-watcher-minos-floor.py — lower @parcel/watcher's deployment floor.

THE PROBLEM
===========
The TUI has two vendor native payloads, and after patches 34+35 the first is
handled properly. The second is @parcel/watcher-darwin-x64's watcher.node:

    LC_BUILD_VERSION  platform 1  minos 10.15  sdk 14.5

The opencode binary embeds it as a bunfs asset, so on 10.9 dyld refuses it.
(The other vendor payload, libopentui.dylib, originally had minos 13.0;
dyld refuses that one on Mavericks too.)
Unlike libopentui this one does NOT abort the process: packages/core's
filesystem/watcher.ts loads it inside try/catch and returns undefined on
failure, and the service then no-ops. So the TUI runs, with file watching
silently disabled. The kit gate still refuses to package the binary, because a
binary containing a payload dyld will reject is not a deliverable.

WHY A TAG REWRITE INSTEAD OF A REBUILD
======================================
Rebuilding is possible (@parcel/watcher is C++ with a binding.gyp) but it
means standing up node-gyp and a full native rebuild of a package opencode
deliberately pins. The evidence says none of that is warranted:

  - 2.3.0 and 2.4.1 ship a BYTE-IDENTICAL watcher.node (sha a07caf5cc916),
    declaring LC_VERSION_MIN_MACOSX 10.13.
  - 2.5.1 ships a different addon (sha 5fc72d98675a) that only moved the
    floor to 10.15.

So the native code between those releases is not what forced 10.15, and the
addon is a FSEvents wrapper whose entire API surface -- FSEventStream*,
CFRunLoop*, CFArray/CFString, and the $INODE64 stdio variants -- predates 10.9
as well. There is no plausible reason for a 10.15 dependency.

WHAT THIS DOES AND DOES NOT PROVE
================================
It proves the load command now reads 10.9.0 and that nothing else in the file
changed (same size, same bytes outside the version field).

It does NOT prove the addon has no 10.15-only symbol dependency. That check is
not available here: there is no 10.9 SDK on this host, so there is no way to
enumerate 10.15-introduced exports, and the symbols this addon wants are
libSystem/libc++/NAPI, not SDK headers. Rather than assert something
unverifiable, the uncertainty is pushed to where it can be settled: the kit
gains a file-watch probe (kit/post-cert-test.sh) that exercises a real
subscribe/create/modify/unsubscribe cycle on the T9300 and reports whether the
native backend actually loaded. If the rewrite were wrong, the failure mode is
a caught dlopen error and a no-op watcher -- no crash, and a visible FAIL in
the kit rather than a silent degradation.

Load-command layout, because getting this wrong is silent: a 64-bit Mach-O
header is 32 bytes (mach_header_64 has a trailing reserved word; 28 is the
32-bit header), ncmds is at +16, commands start at +32, and within
LC_BUILD_VERSION (0x32) / LC_VERSION_MIN_MACOSX (0x24) the order is platform,
minos, sdk, ntools -- so minos is at +12, not +8. +8 is platform, always 1,
which decodes as 0.0.1 and always compares as harmless, so the mistake yields
a gate that always passes.
"""

import os
import shutil
import struct
import sys

LC_BUILD_VERSION = 0x32
LC_VERSION_MIN_MACOSX = 0x24
MH_MAGIC_64 = 0xFEEDFACF


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def find_minos(buf):
    """Return (offset_of_minos_field, packed_minos) or (None, None)."""
    if len(buf) < 32 or struct.unpack("<I", buf[0:4])[0] != MH_MAGIC_64:
        return None, None
    ncmds = struct.unpack("<I", buf[16:20])[0]
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(buf):
            return None, None
        cmd, cmdsize = struct.unpack("<II", buf[off : off + 8])
        if cmdsize < 8 or off + cmdsize > len(buf):
            return None, None
        if cmd in (LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX):
            return off + 12, struct.unpack("<I", buf[off + 12 : off + 16])[0]
        off += cmdsize
    return None, None


def fmt(packed):
    return "%d.%d.%d" % (packed >> 16, (packed >> 8) & 0xFF, packed & 0xFF)


def parse_floor(text):
    parts = [int(x) for x in text.split(".")] + [0, 0]
    return (parts[0] << 16) | (parts[1] << 8) | parts[2]


def main():
    if len(sys.argv) < 2:
        fail("usage: 36-parcel-watcher-minos-floor.py <watcher.node> [floor]")
    path = sys.argv[1]
    floor = parse_floor(sys.argv[2] if len(sys.argv) > 2 else os.environ.get("MOJAVE_TARGET", "10.9"))

    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "rb") as fh:
        original = fh.read()

    offset, minos = find_minos(original)
    if offset is None:
        fail(
            "%s has no LC_BUILD_VERSION/LC_VERSION_MIN_MACOSX, or is not a 64-bit\n"
            "Mach-O. Refusing to modify a file whose load commands I cannot read --\n"
            "a blind byte poke here could corrupt the header." % path
        )

    before = fmt(minos)
    if minos <= floor:
        print("36-parcel-watcher-minos-floor: already at or below the floor (minos %s)" % before)
        return 0

    patched = bytearray(original)
    struct.pack_into("<I", patched, offset, floor)
    if len(patched) != len(original):
        fail("internal: size changed; this must be an in-place field edit")
    if bytes(patched[:offset]) != original[:offset] or bytes(patched[offset + 4 :]) != original[offset + 4 :]:
        fail("internal: bytes outside the minos field changed")

    backup = path + ".orig"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)

    with open(path, "wb") as fh:
        fh.write(patched)

    # Self-verify from disk, not from the buffer we just wrote.
    with open(path, "rb") as fh:
        reread = fh.read()
    r_offset, r_minos = find_minos(reread)
    if r_offset != offset:
        fail("self-verify failed: minos field moved (offset %s -> %s)" % (offset, r_offset))
    if r_minos != floor:
        fail("self-verify failed: minos reads %s, expected %s" % (fmt(r_minos), fmt(floor)))
    if len(reread) != len(original):
        fail("self-verify failed: file size changed")

    print("36-parcel-watcher-minos-floor: minos %s -> %s" % (before, fmt(floor)))
    print("  backup: %s" % backup)
    return 0


if __name__ == "__main__":
    sys.exit(main())
