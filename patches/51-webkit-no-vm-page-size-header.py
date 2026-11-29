#!/usr/bin/env python3
"""
51-webkit-no-vm-page-size-header.py — stop bmalloc requiring a header the
10.9 SDK does not ship.

CI run 46226354392 failed in three bmalloc TUs with:

    Source/bmalloc/bmalloc/VMAllocate.h:49:10: fatal error:
      'mach/vm_page_size.h' file not found

Apple added <mach/vm_page_size.h> after 10.9. In this pinned WebKit the header
is needed for exactly one symbol: `vm_kernel_page_size`, returned only from
`vmPageSizePhysical()` on ARM. The x86_64 build takes the sysconf branch and
never uses it. Gate the include on the same ARM condition as its only use so
the x86_64/10.9 cross-build no longer needs a header that does not exist in
the deployment SDK.

Idempotent; verifies the include and the ARM-only use stay paired.
"""
import pathlib
import sys

MARKER = "Mavericks port: 10.9 SDK has no vm_page_size.h"

OLD = """#if BOS(DARWIN)
#include <mach/mach.h>
#include <mach/vm_page_size.h>
#endif
"""

NEW = """#if BOS(DARWIN)
#include <mach/mach.h>
// Mavericks port: 10.9 SDK has no vm_page_size.h. Its only use in this file
// is vm_kernel_page_size on ARM; x86_64 uses sysconf instead. Keep the
// include gated on the exact same condition as that use.
#if BCPU(ARM64) || BCPU(ARM)
#include <mach/vm_page_size.h>
#endif
#endif
"""

USE = "#if BOS(DARWIN) && (BCPU(ARM64) || BCPU(ARM))\n    return vm_kernel_page_size;"


def fail(msg):
    sys.stderr.write(f"51-webkit-no-vm-page-size-header.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 51-webkit-no-vm-page-size-header.py <WebKit/Source/bmalloc/bmalloc/VMAllocate.h>")

    p = pathlib.Path(sys.argv[1])
    if not p.is_file():
        return fail(f"no such file: {p}")
    src = p.read_text(encoding="utf-8")
    if USE not in src:
        return fail(f"{p}: expected ARM-only vm_kernel_page_size use not found; update the patch")
    if MARKER in src:
        if src.count("#include <mach/vm_page_size.h>") == 1 and src.count("#if BCPU(ARM64) || BCPU(ARM)") == 1:
            print(f"already patched: {p}")
            return 0
        return fail(f"{p}: marker present but include gate is missing")

    if src.count(OLD) != 1:
        return fail(f"{p}: expected exactly one Mach include block, found {src.count(OLD)}")

    src = src.replace(OLD, NEW, 1)
    if src.count("#include <mach/vm_page_size.h>") != 1:
        return fail(f"{p}: postcondition failed: vm_page_size include count")
    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: vm_page_size.h is ARM-only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
