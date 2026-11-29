#!/usr/bin/env python3
"""
58-webkit-no-phys-footprint-legacy-sdk.py — avoid 10.10+ task_vm_info field.

CI run 46241101016 failed with:

    Source/WTF/wtf/AvailableMemory.cpp:209:54:
      error: no member named 'phys_footprint' in 'task_vm_info'

`task_vm_info.phys_footprint` was added after OS X 10.9. The 10.9 SDK's
task_vm_info does have `resident_size` and `internal`, so gate the three WTF
footprint call sites to those fields for deployment targets below 10.10. Modern
targets keep phys_footprint unchanged.

Idempotent; verifies all three edited files.
"""
import pathlib
import sys

MARKER = "Mavericks port: task_vm_info.phys_footprint is 10.10+"

LEGACY_GATE = (
    "#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && "
    "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000"
)

AVAILABLE_OLD = """    size_t memoryFootprint = 0;
    if (KERN_SUCCESS == task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)(&vmInfo), &vmSize))
        memoryFootprint = static_cast<size_t>(vmInfo.phys_footprint);
"""

AVAILABLE_NEW = f"""    size_t memoryFootprint = 0;
    if (KERN_SUCCESS == task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)(&vmInfo), &vmSize)) {{
{LEGACY_GATE}
        // Mavericks port: task_vm_info.phys_footprint is 10.10+. The 10.9 SDK
        // still supplies resident_size in the same struct.
        memoryFootprint = static_cast<size_t>(vmInfo.resident_size);
#else
        memoryFootprint = static_cast<size_t>(vmInfo.phys_footprint);
#endif
    }}
"""

FOOTPRINT_OLD = """    return static_cast<size_t>(vmInfo.phys_footprint);
"""

FOOTPRINT_NEW = f"""{LEGACY_GATE}
    // Mavericks port: task_vm_info.phys_footprint is 10.10+; use resident_size.
    return static_cast<size_t>(vmInfo.resident_size);
#else
    return static_cast<size_t>(vmInfo.phys_footprint);
#endif
"""

PRESSURE_OLD = """    return MemoryUsage {static_cast<size_t>(vmInfo.internal), static_cast<size_t>(vmInfo.phys_footprint)};
"""

PRESSURE_NEW = f"""{LEGACY_GATE}
    // Mavericks port: task_vm_info.phys_footprint is 10.10+; use resident_size.
    return MemoryUsage {{static_cast<size_t>(vmInfo.internal), static_cast<size_t>(vmInfo.resident_size)}};
#else
    return MemoryUsage {{static_cast<size_t>(vmInfo.internal), static_cast<size_t>(vmInfo.phys_footprint)}};
#endif
"""

EDITS = {
    "AvailableMemory.cpp": ((AVAILABLE_OLD, AVAILABLE_NEW),),
    "MemoryFootprintCocoa.cpp": ((FOOTPRINT_OLD, FOOTPRINT_NEW),),
    "MemoryPressureHandlerCocoa.mm": ((PRESSURE_OLD, PRESSURE_NEW),),
}

INVARIANTS = {
    "AvailableMemory.cpp": (
        MARKER,
        "vmInfo.resident_size",
        "vmInfo.phys_footprint",
        LEGACY_GATE,
    ),
    "MemoryFootprintCocoa.cpp": (
        MARKER,
        "vmInfo.resident_size",
        "vmInfo.phys_footprint",
        LEGACY_GATE,
    ),
    "MemoryPressureHandlerCocoa.mm": (
        MARKER,
        "vmInfo.resident_size",
        "vmInfo.phys_footprint",
        LEGACY_GATE,
    ),
}


def fail(msg):
    sys.stderr.write(f"58-webkit-no-phys-footprint-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 4:
        return fail(
            "usage: 58-webkit-no-phys-footprint-legacy-sdk.py "
            "<AvailableMemory.cpp> <MemoryFootprintCocoa.cpp> "
            "<MemoryPressureHandlerCocoa.mm>"
        )

    paths = dict(zip(INVARIANTS.keys(), sys.argv[1:]))
    texts = {}
    for key, value in paths.items():
        p = pathlib.Path(value)
        if not p.is_file():
            return fail(f"{key}: no such file: {p}")
        texts[key] = (p, p.read_text(encoding="utf-8"))

    if all(MARKER in src for _, src in texts.values()):
        for key, needles in INVARIANTS.items():
            src = texts[key][1]
            for needle in needles:
                if needle not in src:
                    return fail(f"{key}: marker present but invariant missing: {needle!r}")
        print("already patched: " + ", ".join(str(p) for p in paths.values()))
        return 0

    if any(MARKER in src for _, src in texts.values()):
        return fail("patch applied to only some files; restore WebKit and rerun")

    for key, pairs in EDITS.items():
        p, src = texts[key]
        for old, new in pairs:
            count = src.count(old)
            if count != 1:
                return fail(f"{key}: expected exactly one anchor, found {count} in {p}")
            src = src.replace(old, new, 1)
        texts[key] = (p, src)

    for key, needles in INVARIANTS.items():
        p, src = texts[key]
        for needle in needles:
            if needle not in src:
                return fail(f"{key}: postcondition failed: {needle!r} missing in {p}")

    for key, (p, src) in texts.items():
        p.write_text(src, encoding="utf-8")
    print("patched 3 files: phys_footprint is 10.10+ only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
