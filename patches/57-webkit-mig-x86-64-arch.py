#!/usr/bin/env python3
"""
57-webkit-mig-x86-64-arch.py — pass the cross target arch to MIG.

CI run 46237049710 failed while generating WTF's Mach exception stubs:

    /Applications/Xcode_26.6.app/.../usr/bin/mig ... -isysroot MacOSX10.9.sdk
    .../mach/machine/machine_types.defs:35:2: error: architecture not supported
    .../mach/machine/thread_state.h:35:2: error: architecture not supported

The runner's mig uses the host architecture (arm64) for its preprocessor
unless told otherwise. The 10.9 SDK's mach/machine defs only know i386 and
x86_64, so every generated type is missing and mig aborts with 74 errors.
WebKit's own Xcode rule already passes `-arch ${CURRENT_ARCH}`; the CMake rule
does not. Add the configured x86_64 architecture to both MIG invocations and
fail early if CMake has no single architecture to pass.

Idempotent; verifies both CMake files.
"""
import pathlib
import sys

MARKER = "Mavericks port: MIG must use the cross target arch"

FILES = {
    "PlatformJSCOnly.cmake": {
        "old_file": """    file(COPY mac/MachExceptions.defs DESTINATION ${WTF_DERIVED_SOURCES_DIR})
    add_custom_command(
""",
        "new_file": """    # Mavericks port: MIG must use the cross target arch. On an arm64 host it
    # otherwise preprocesses the 10.9 Mach defs as arm64, which only define
    # i386/x86_64 types, and every generated RPC type is rejected.
    if (NOT CMAKE_OSX_ARCHITECTURES)
        message(FATAL_ERROR "MIG generation needs a single CMAKE_OSX_ARCHITECTURES value")
    endif ()
    list(GET CMAKE_OSX_ARCHITECTURES 0 MAVERICKS_MIG_ARCH)
    file(COPY mac/MachExceptions.defs DESTINATION ${WTF_DERIVED_SOURCES_DIR})
    add_custom_command(
""",
        "old_cmd": "            -DMACH_EXC_SERVER_TASKIDTOKEN_STATE -isysroot ${CMAKE_OSX_SYSROOT}\n",
        "new_cmd": "            -DMACH_EXC_SERVER_TASKIDTOKEN_STATE -arch ${MAVERICKS_MIG_ARCH} -isysroot ${CMAKE_OSX_SYSROOT}\n",
    },
    "PlatformCocoa.cmake": {
        "old_file": """    file(COPY mac/MachExceptions.defs DESTINATION ${WTF_DERIVED_SOURCES_DIR})

    add_custom_command(
""",
        "new_file": """    # Mavericks port: MIG must use the cross target arch. On an arm64 host it
    # otherwise preprocesses the 10.9 Mach defs as arm64, which only define
    # i386/x86_64 types, and every generated RPC type is rejected.
    if (NOT CMAKE_OSX_ARCHITECTURES)
        message(FATAL_ERROR "MIG generation needs a single CMAKE_OSX_ARCHITECTURES value")
    endif ()
    list(GET CMAKE_OSX_ARCHITECTURES 0 MAVERICKS_MIG_ARCH)
    file(COPY mac/MachExceptions.defs DESTINATION ${WTF_DERIVED_SOURCES_DIR})

    add_custom_command(
""",
        "old_cmd": "            -DMACH_EXC_SERVER_TASKIDTOKEN_STATE -isysroot ${CMAKE_OSX_SYSROOT}\n",
        "new_cmd": "            -DMACH_EXC_SERVER_TASKIDTOKEN_STATE -arch ${MAVERICKS_MIG_ARCH} -isysroot ${CMAKE_OSX_SYSROOT}\n",
    },
}

INVARIANTS = (
    MARKER,
    "list(GET CMAKE_OSX_ARCHITECTURES 0 MAVERICKS_MIG_ARCH)",
    "-DMACH_EXC_SERVER_TASKIDTOKEN_STATE -arch ${MAVERICKS_MIG_ARCH} -isysroot ${CMAKE_OSX_SYSROOT}",
)


def fail(msg):
    sys.stderr.write(f"57-webkit-mig-x86-64-arch.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 3:
        return fail(
            "usage: 57-webkit-mig-x86-64-arch.py "
            "<PlatformJSCOnly.cmake> <PlatformCocoa.cmake>"
        )

    paths = {
        "PlatformJSCOnly.cmake": pathlib.Path(sys.argv[1]),
        "PlatformCocoa.cmake": pathlib.Path(sys.argv[2]),
    }
    texts = {}
    for key, p in paths.items():
        if not p.is_file():
            return fail(f"{key}: no such file: {p}")
        texts[key] = p.read_text(encoding="utf-8")

    if all(MARKER in src for src in texts.values()):
        for key, src in texts.items():
            for needle in INVARIANTS:
                if needle not in src:
                    return fail(f"{key}: marker present but invariant missing: {needle!r}")
        print("already patched: " + ", ".join(str(p) for p in paths.values()))
        return 0

    if any(MARKER in src for src in texts.values()):
        return fail("patch applied to only one CMake file; restore WebKit and rerun")

    for key, edits in FILES.items():
        src = texts[key]
        for label, old, new in (
            ("file anchor", edits["old_file"], edits["new_file"]),
            ("MIG command", edits["old_cmd"], edits["new_cmd"]),
        ):
            count = src.count(old)
            if count != 1:
                return fail(f"{key}: expected exactly one {label} anchor, found {count}")
            src = src.replace(old, new, 1)
        texts[key] = src

    for key, src in texts.items():
        for needle in INVARIANTS:
            if needle not in src:
                return fail(f"{key}: postcondition failed: {needle!r} missing")
        old_cmd = FILES[key]["old_cmd"].strip()
        if old_cmd in src:
            return fail(f"{key}: unpatched MIG command still present")

    for key, p in paths.items():
        p.write_text(texts[key], encoding="utf-8")
    print("patched 2 files: MIG now uses the configured x86_64 architecture")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
