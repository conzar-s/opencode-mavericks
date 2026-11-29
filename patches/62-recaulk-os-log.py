#!/usr/bin/env python3
"""
62-recaulk-os-log.py — install Recaulk's os/log shim into WebKit.

The 10.9 SDK has no <os/log.h>, but WTF's OSLogPrintStream (and several JSC
call sites) include it unconditionally on Darwin. Earlier patches hid most
10.10+ APIs behind deployment-target gates; for os/log we instead bring in the
relevant Recaulk files, vendored under patches/recaulk/ (MIT, see RECAULK):

  * include/os/log.h — Recaulk's no-op unified-logging declarations
  * src/os_log*.c    — Recaulk's disabled-logging entry points

The patch copies them into WTF's darwin directory, points OSLogPrintStream.h at
the vendored header, and compiles the C shims into WTF on Apple builds. The
shims deliberately do no logging; they only let modern call sites link and run
on 10.9, which is Recaulk's stated design.

Idempotent; verifies the header, the CMake source list, and all copied files.
"""
import pathlib
import shutil
import sys

MARKER = "Mavericks port: Recaulk os/log shim"

HEADER_OLD = "#include <os/log.h>\n"
HEADER_NEW = """// Mavericks port: Recaulk os/log shim (MIT; see RECAULK).
#include "recaulk/os/log.h"
"""

CMAKE_OLD = """elseif (APPLE)
    list(APPEND WTF_SOURCES
        darwin/OSLogPrintStream.mm
    )
"""
CMAKE_NEW = """elseif (APPLE)
    list(APPEND WTF_SOURCES
        darwin/OSLogPrintStream.mm
        # Mavericks port: Recaulk os/log shim (MIT; see RECAULK).
        darwin/recaulk/os_log.c
        darwin/recaulk/os_log_default.c
        darwin/recaulk/os_log_error_impl.c
        darwin/recaulk/os_log_impl.c
        darwin/recaulk/os_log_type_enabled.c
    )
"""

CSOURCES = (
    "os_log.c",
    "os_log_default.c",
    "os_log_error_impl.c",
    "os_log_impl.c",
    "os_log_type_enabled.c",
)


def fail(msg):
    sys.stderr.write(f"62-recaulk-os-log.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 3:
        return fail("usage: 62-recaulk-os-log.py <WebKit-root> <patches-root>")

    wk = pathlib.Path(sys.argv[1])
    patches = pathlib.Path(sys.argv[2])
    vendor = patches / "recaulk"
    header_src = vendor / "include" / "os" / "log.h"
    header_dst = wk / "Source/WTF/wtf/darwin/recaulk/os/log.h"
    c_dst = wk / "Source/WTF/wtf/darwin/recaulk"
    header_path = wk / "Source/WTF/wtf/darwin/OSLogPrintStream.h"
    cmake_path = wk / "Source/WTF/wtf/CMakeLists.txt"

    for p in (header_src, header_path, cmake_path):
        if not p.is_file():
            return fail(f"no such file: {p}")
    for name in CSOURCES:
        if not (vendor / "src" / name).is_file():
            return fail(f"missing vendored Recaulk source: {name}")

    header_text = header_path.read_text(encoding="utf-8")
    cmake_text = cmake_path.read_text(encoding="utf-8")

    if MARKER in header_text and MARKER in cmake_text:
        if not header_dst.is_file():
            return fail("marker present but vendored os/log.h is missing")
        for name in CSOURCES:
            if not (c_dst / name).is_file():
                return fail(f"marker present but vendored {name} is missing")
        print("already patched: Recaulk os/log shim installed")
        return 0

    if (MARKER in header_text) != (MARKER in cmake_text):
        return fail("Recaulk shim applied to only one file; restore WebKit and rerun")

    edits = ((header_path, HEADER_OLD, HEADER_NEW), (cmake_path, CMAKE_OLD, CMAKE_NEW))
    for path, old, new in edits:
        count = path.read_text(encoding="utf-8").count(old)
        if count != 1:
            return fail(f"{path}: expected exactly one anchor, found {count}")

    header_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(header_src, header_dst)
    c_dst.mkdir(parents=True, exist_ok=True)
    for name in CSOURCES:
        shutil.copyfile(vendor / "src" / name, c_dst / name)

    for path, old, new in edits:
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    if MARKER not in header_path.read_text(encoding="utf-8"):
        return fail("postcondition failed: OSLogPrintStream.h has no marker")
    if MARKER not in cmake_path.read_text(encoding="utf-8"):
        return fail("postcondition failed: CMakeLists.txt has no marker")
    if all((c_dst / name).is_file() for name in CSOURCES) and header_dst.is_file():
        print("patched WebKit: Recaulk os/log shim installed (1 header, 5 C files)")
        return 0
    return fail("postcondition failed: vendored files missing")


if __name__ == "__main__":
    raise SystemExit(main())
