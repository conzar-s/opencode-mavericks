#!/usr/bin/env python3
"""Lower the load-command deployment floor of Mach-O payloads.

This is deliberately a *load-command-only* change. It does not make a binary
that was compiled against newer APIs run on an older OS; that still has to be
settled by the ISA gates and by the target-side tests. What it fixes is the
hard dyld refusal that happens before any code can run: dyld will not load an
image whose minos is above the OS version.

The historical staged payloads in this fork were floored at 10.14. Reusing
them for the 10.9 port requires retagging their minos fields to 10.9. Every
byte outside those fields is left untouched, and the result is re-read and
verified before the tool exits.
"""
import argparse
import pathlib
import struct
import sys

LC_BUILD_VERSION = 0x32
LC_VERSION_MIN_MACOSX = 0x24
MH_MAGIC_64 = b"\xcf\xfa\xed\xfe"
MH_CIGAM_64 = b"\xce\xfa\xed\xfe"


def parse_floor(text):
    parts = [int(p) for p in text.split(".")]
    if not 1 <= len(parts) <= 3 or any(p < 0 or p > 255 for p in parts):
        raise ValueError("invalid macOS version: %r" % text)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0] << 16) | (parts[1] << 8) | parts[2], parts


def fmt(packed):
    return "%d.%d.%d" % (packed >> 16, (packed >> 8) & 0xFF, packed & 0xFF)


def version_offsets(data):
    """Return (offset, old_packed) for every minos field in a thin Mach-O 64."""
    if data[:4] not in (MH_MAGIC_64, MH_CIGAM_64):
        raise ValueError("not a 64-bit Mach-O (thin) file")
    endian = "<" if data[:4] == MH_MAGIC_64 else ">"
    ncmds = struct.unpack_from(endian + "I", data, 16)[0]
    off = 32
    found = []
    for _ in range(ncmds):
        if off + 8 > len(data):
            raise ValueError("truncated load command table")
        cmd, cmdsize = struct.unpack_from(endian + "II", data, off)
        if cmdsize < 8 or off + cmdsize > len(data):
            raise ValueError("invalid load command size %d" % cmdsize)
        if cmd == LC_BUILD_VERSION and cmdsize >= 20:
            # platform (+8), minos (+12), sdk (+16), ntools (+20)
            found.append((off + 12, struct.unpack_from(endian + "I", data, off + 12)[0], endian))
        elif cmd == LC_VERSION_MIN_MACOSX and cmdsize >= 16:
            # version (+8), sdk (+12). Reading +12 here silently reads the SDK.
            found.append((off + 8, struct.unpack_from(endian + "I", data, off + 8)[0], endian))
        off += cmdsize
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", required=True, help="deployment floor, e.g. 10.9")
    ap.add_argument("files", nargs="+", help="Mach-O payloads to retag in place")
    args = ap.parse_args()

    try:
        floor, _ = parse_floor(args.target)
    except ValueError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 2

    changed = 0
    for name in args.files:
        path = pathlib.Path(name)
        try:
            original = path.read_bytes()
            fields = version_offsets(original)
            if not fields:
                raise ValueError("no LC_BUILD_VERSION / LC_VERSION_MIN_MACOSX found")

            data = bytearray(original)
            for off, old, endian in fields:
                if old > floor:
                    struct.pack_into(endian + "I", data, off, floor)
                    changed += 1
                print("  %s: %s -> %s" % (path.name, fmt(old), fmt(min(old, floor))))

            if bytes(data) != original:
                path.write_bytes(bytes(data))

            # Read back from disk: a write that did not take is not a pass.
            written = path.read_bytes()
            after = version_offsets(written)
            if len(after) != len(fields):
                raise ValueError("load command count changed after write")
            if any(old > floor for _, old, _ in after):
                raise ValueError("written file still has a minos above the floor")
        except (OSError, ValueError, struct.error) as e:
            print("ERROR: %s: %s" % (path, e), file=sys.stderr)
            return 1

    print("OK: %d minos field(s) lowered to %s across %d file(s)" % (changed, args.target, len(args.files)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
