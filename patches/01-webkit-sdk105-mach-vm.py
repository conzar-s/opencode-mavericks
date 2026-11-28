#!/usr/bin/env python3
"""
01-webkit-sdk105-mach-vm.py — make oven-sh/WebKit compile against an older SDK
(e.g. the MacOSX10.15.sdk fallback) for a macOS 10.9 deployment target
(LC_BUILD_VERSION minos 10.9).

With such an older SDK (e.g. 10.15), <mach/i386/vm_param.h> defines

    #define MACH_VM_MAX_ADDRESS  ((mach_vm_offset_t) VM_MAX_PAGE_ADDRESS)

but does not itself declare mach_vm_offset_t, and nothing else in WebKit's
include chain declares it either (newer SDKs pull it in transitively). Any TU
that expands EFFECTIVE_ADDRESS_WIDTH — via WTF_OS_CONSTANT_EFFECTIVE_ADDRESS_WIDTH
(PlatformHave.h:70) or BOS_EFFECTIVE_ADDRESS_WIDTH (BPlatform.h:335), e.g.
Packed.h, CompactPointerTuple.h, CodeOrigin.h, WTFConfig.cpp, or
WTFAssertions.cpp's direct MACH_VM_MAX_ADDRESS use — then fails to compile with
"use of undeclared identifier 'mach_vm_offset_t'".

Fix: declare the type (<mach/vm_types.h>) at the three choke points that
precede every relevant TU:

  - Source/WTF/wtf/Packed.h          (the only file that already includes
                                      <mach/vm_param.h> itself)
  - Source/WTF/wtf/Platform.h        included first by (virtually) every
                                      WTF/JSC TU
  - Source/bmalloc/bmalloc/BPlatform.h  included first by every bmalloc TU

Idempotent: applying twice is a no-op; the injected include is the invariant.
"""
import sys
import pathlib

def find_seq(lines, seq, start=0):
    n = len(seq)
    for i in range(start, len(lines) - n + 1):
        if lines[i:i + n] == seq:
            return i
    return -1

def already_has_vm_types(lines):
    return find_seq(lines, ['#include <mach/vm_types.h>']) >= 0

INCLUDE_BLOCK_WTF = [
    '#if OS(DARWIN)',
    '/* Mavericks port (older SDK, e.g. 10.15 fallback): mach/i386/vm_param.h defines MACH_VM_MAX_ADDRESS',
    ' * via mach_vm_offset_t, which newer SDKs declare transitively but 10.15 does',
    ' * not. EFFECTIVE_ADDRESS_WIDTH (PlatformHave.h), Packed.h and WTFAssertions.cpp',
    ' * expand MACH_VM_MAX_ADDRESS from arbitrary TUs, so declare the type here —',
    ' * this header precedes every WTF/JSC TU and already includes at its tail. */',
    '#include <mach/vm_types.h>',
    '#endif',
]

INCLUDE_BLOCK_BMALLOC = [
    '#if BOS(DARWIN)',
    '/* Mavericks port (older SDK, e.g. 10.15 fallback): mach/i386/vm_param.h defines MACH_VM_MAX_ADDRESS',
    ' * via mach_vm_offset_t, which newer SDKs declare transitively but 10.15 does',
    ' * not. BOS_EFFECTIVE_ADDRESS_WIDTH (BPlatform.h) expands MACH_VM_MAX_ADDRESS',
    ' * from arbitrary bmalloc TUs, so declare the type here — this header precedes',
    ' * every bmalloc TU. */',
    '#include <mach/vm_types.h>',
    '#endif',
]

PACKED_DARWIN_SEQ = [
    '#if OS(DARWIN)',
    '#include <mach/vm_param.h>',
    '#endif',
]

PACKED_PATCH_REPL = [
    '#if OS(DARWIN)',
    '#include <mach/vm_param.h>',
    '/* The older SDK (e.g. 10.15 fallback) mach/i386/vm_param.h defines MACH_VM_MAX_ADDRESS via',
    ' * mach_vm_offset_t, which newer SDKs declare transitively but the 10.15 SDK',
    ' * does not. EFFECTIVE_ADDRESS_WIDTH (PlatformHave.h) expands it here, so',
    ' * declare the type explicitly. */',
    '#include <mach/vm_types.h>',
    '#endif',
]

def patch_file(path):
    p = pathlib.Path(path)
    if not p.exists():
        sys.stderr.write(f"01-webkit-sdk105-mach-vm.py: missing {path}\n")
        return 2
    lines = p.read_text().splitlines()
    name = p.name

    if name == 'Packed.h':
        if already_has_vm_types(lines):
            sys.stdout.write(f"{path}: already patched — OK\n")
            return 0
        i = find_seq(lines, PACKED_DARWIN_SEQ)
        if i < 0:
            sys.stderr.write(f"{path}: expected darwin vm_param include block not found\n")
            return 2
        lines = lines[:i] + PACKED_PATCH_REPL + lines[i + len(PACKED_DARWIN_SEQ):]
        p.write_text('\n'.join(lines) + '\n')
        sys.stdout.write(f"{path}: patched (declare mach_vm_offset_t for an older SDK, e.g. 10.15 fallback)\n")
        return 0

    if name == 'Platform.h':
        block = INCLUDE_BLOCK_WTF
    elif name == 'BPlatform.h':
        block = INCLUDE_BLOCK_BMALLOC
    else:
        sys.stderr.write(f"01-webkit-sdk105-mach-vm.py: unexpected file {path}\n")
        return 2

    if already_has_vm_types(lines):
        sys.stdout.write(f"{path}: already patched — OK\n")
        return 0
    lines = lines + [''] + block
    p.write_text('\n'.join(lines) + '\n')
    sys.stdout.write(f"{path}: patched (declare mach_vm_offset_t for an older SDK, e.g. 10.15 fallback)\n")
    return 0

if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.stderr.write("usage: 01-webkit-sdk105-mach-vm.py <Packed.h> <Platform.h> <BPlatform.h>\n")
        sys.exit(2)
    rc = 0
    for arg in sys.argv[1:]:
        rc = patch_file(arg) or rc
    sys.exit(rc)