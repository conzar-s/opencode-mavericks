#!/usr/bin/env python3
"""
53-webkit-no-qos-class-legacy-sdk.py — remove 10.10-only QoS APIs from bmalloc.

CI run 46230508096 failed after patch 52 with:

    Source/bmalloc/bmalloc/bmalloc.h:312:41: error: unknown type name 'qos_class_t'

`qos_class_t`, <sys/qos.h>, `pthread_set_qos_class_self_np`, and
`QOS_CLASS_USER_INITIATED` all postdate OS X 10.9. WebKit only uses them to
optionally raise the libpas scavenger thread's QoS. Gate them on the deployment
target and pass a plain unsigned int token through bmalloc/libpas on 10.9. No
`pthread_set_qos_class_self_np` import is emitted there.

Idempotent; verifies all four edited files.
"""
import pathlib
import sys

MARKER = "Mavericks port: qos_class_t is 10.10+"

BMALLOC_H_OLD = """#if BOS(DARWIN)
BEXPORT void setScavengerThreadQOSClass(qos_class_t overrideClass);
#endif
"""

BMALLOC_H_NEW = """#if BOS(DARWIN)
// Mavericks port: qos_class_t is 10.10+. bmalloc.cpp only forwards this
// value to libpas, which applies the same deployment-target gate.
#ifndef MAVERICKS_HAS_QOS_CLASS
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000
#define MAVERICKS_HAS_QOS_CLASS 0
#else
#define MAVERICKS_HAS_QOS_CLASS 1
#endif
#endif
#if MAVERICKS_HAS_QOS_CLASS
#include <sys/qos.h>
typedef qos_class_t mavericks_bmalloc_qos_class_t;
#else
typedef unsigned int mavericks_bmalloc_qos_class_t;
#endif
BEXPORT void setScavengerThreadQOSClass(mavericks_bmalloc_qos_class_t overrideClass);
#endif
"""

BMALLOC_CPP_OLD = """#if BOS(DARWIN)
void setScavengerThreadQOSClass(qos_class_t overrideClass)
{
"""

BMALLOC_CPP_NEW = """#if BOS(DARWIN)
// Mavericks port: qos_class_t is 10.10+; bmalloc.h supplies the token type.
void setScavengerThreadQOSClass(mavericks_bmalloc_qos_class_t overrideClass)
{
"""

PAS_H_INCLUDE_OLD = """#include "pas_utils.h"
#if PAS_OS(DARWIN)
#include <sys/qos.h>
#endif
"""

PAS_H_INCLUDE_NEW = """#include "pas_utils.h"
// Mavericks port: qos_class_t is 10.10+. Gate the header and use a plain
// unsigned int token on 10.9; the scavenger never calls the QoS APIs there.
#ifndef MAVERICKS_HAS_QOS_CLASS
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101000
#define MAVERICKS_HAS_QOS_CLASS 0
#else
#define MAVERICKS_HAS_QOS_CLASS 1
#endif
#endif
#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS
#include <sys/qos.h>
typedef qos_class_t mavericks_pas_qos_class_t;
#else
typedef unsigned int mavericks_pas_qos_class_t;
#endif
"""

PAS_H_DECL_OLD = """#if PAS_OS(DARWIN)
/* It's legal to set this anytime. */
PAS_API void pas_scavenger_set_requested_qos_class(qos_class_t);
#endif
"""

PAS_H_DECL_NEW = """#if PAS_OS(DARWIN)
/* It's legal to set this anytime. */
PAS_API void pas_scavenger_set_requested_qos_class(mavericks_pas_qos_class_t);
#endif
"""

PAS_C_SET_OLD = """#if PAS_OS(DARWIN)
static _Atomic qos_class_t pas_scavenger_requested_qos_class = QOS_CLASS_USER_INITIATED;

void pas_scavenger_set_requested_qos_class(qos_class_t qos_class)
{
    pas_scavenger_requested_qos_class = qos_class;
}
#endif
"""

PAS_C_SET_NEW = """#if PAS_OS(DARWIN)
// Mavericks port: qos_class_t is 10.10+; keep the 10.9 path import-free.
#if MAVERICKS_HAS_QOS_CLASS
static _Atomic mavericks_pas_qos_class_t pas_scavenger_requested_qos_class = QOS_CLASS_USER_INITIATED;

void pas_scavenger_set_requested_qos_class(mavericks_pas_qos_class_t qos_class)
{
    pas_scavenger_requested_qos_class = qos_class;
}
#else
static _Atomic mavericks_pas_qos_class_t pas_scavenger_requested_qos_class = 0;

void pas_scavenger_set_requested_qos_class(mavericks_pas_qos_class_t qos_class)
{
    (void)qos_class;
}
#endif
#endif
"""

PAS_C_DECL_OLD = """#if PAS_OS(DARWIN)
    qos_class_t configured_qos_class;
#endif
"""

PAS_C_DECL_NEW = """#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS
    mavericks_pas_qos_class_t configured_qos_class;
#endif
"""

PAS_C_INIT_OLD = """#if PAS_OS(DARWIN)
    configured_qos_class = pas_scavenger_requested_qos_class;
    pthread_set_qos_class_self_np(configured_qos_class, 0);
#endif
"""

PAS_C_INIT_NEW = """#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS
    configured_qos_class = pas_scavenger_requested_qos_class;
    pthread_set_qos_class_self_np(configured_qos_class, 0);
#endif
"""

PAS_C_CURRENT_DECL_OLD = """#if PAS_OS(DARWIN)
        qos_class_t current_qos_class;
#endif
"""

PAS_C_CURRENT_DECL_NEW = """#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS
        mavericks_pas_qos_class_t current_qos_class;
#endif
"""

PAS_C_CURRENT_USE_OLD = """#if PAS_OS(DARWIN)
        current_qos_class = pas_scavenger_requested_qos_class;
        if (configured_qos_class != current_qos_class) {
            configured_qos_class = current_qos_class;
            pthread_set_qos_class_self_np(configured_qos_class, 0);
        }
#endif
"""

PAS_C_CURRENT_USE_NEW = """#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS
        current_qos_class = pas_scavenger_requested_qos_class;
        if (configured_qos_class != current_qos_class) {
            configured_qos_class = current_qos_class;
            pthread_set_qos_class_self_np(configured_qos_class, 0);
        }
#endif
"""

EDITS = (
    ("bmalloc.h", ((BMALLOC_H_OLD, BMALLOC_H_NEW),)),
    ("bmalloc.cpp", ((BMALLOC_CPP_OLD, BMALLOC_CPP_NEW),)),
    (
        "pas_scavenger.h",
        (
            (PAS_H_INCLUDE_OLD, PAS_H_INCLUDE_NEW),
            (PAS_H_DECL_OLD, PAS_H_DECL_NEW),
        ),
    ),
    (
        "pas_scavenger.c",
        (
            (PAS_C_SET_OLD, PAS_C_SET_NEW),
            (PAS_C_DECL_OLD, PAS_C_DECL_NEW),
            (PAS_C_INIT_OLD, PAS_C_INIT_NEW),
            (PAS_C_CURRENT_DECL_OLD, PAS_C_CURRENT_DECL_NEW),
            (PAS_C_CURRENT_USE_OLD, PAS_C_CURRENT_USE_NEW),
        ),
    ),
)

INVARIANTS = (
    ("bmalloc.h", ("mavericks_bmalloc_qos_class_t", "#define MAVERICKS_HAS_QOS_CLASS 0", "#include <sys/qos.h>")),
    ("bmalloc.cpp", ("mavericks_bmalloc_qos_class_t overrideClass",)),
    ("pas_scavenger.h", ("mavericks_pas_qos_class_t", "#define MAVERICKS_HAS_QOS_CLASS 0", "#include <sys/qos.h>")),
    (
        "pas_scavenger.c",
        (
            "mavericks_pas_qos_class_t pas_scavenger_requested_qos_class",
            "#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS\n    configured_qos_class = pas_scavenger_requested_qos_class;",
            "#if PAS_OS(DARWIN) && MAVERICKS_HAS_QOS_CLASS\n        current_qos_class = pas_scavenger_requested_qos_class;",
        ),
    ),
)


def fail(msg):
    sys.stderr.write(f"53-webkit-no-qos-class-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 5:
        return fail(
            "usage: 53-webkit-no-qos-class-legacy-sdk.py "
            "<bmalloc.h> <bmalloc.cpp> <pas_scavenger.h> <pas_scavenger.c>"
        )

    paths = dict(zip(("bmalloc.h", "bmalloc.cpp", "pas_scavenger.h", "pas_scavenger.c"), sys.argv[1:]))
    texts = {}
    for key, value in paths.items():
        p = pathlib.Path(value)
        if not p.is_file():
            return fail(f"{key}: no such file: {p}")
        texts[key] = (p, p.read_text(encoding="utf-8"))

    if all(MARKER in src for _, src in texts.values()):
        for key, needles in INVARIANTS:
            src = texts[key][1]
            if not all(needle in src for needle in needles):
                return fail(f"{key}: marker present but gate is incomplete")
        print("already patched: " + ", ".join(str(p) for p in paths.values()))
        return 0

    if any(MARKER in src for _, src in texts.values()):
        return fail("patch applied to only some files; restore the WebKit source and rerun")

    for key, pairs in EDITS:
        p, src = texts[key]
        for old, new in pairs:
            count = src.count(old)
            if count != 1:
                return fail(f"{key}: expected exactly one anchor, found {count} in {p}")
            src = src.replace(old, new, 1)
        texts[key] = (p, src)

    for key, needles in INVARIANTS:
        p, src = texts[key]
        if MARKER not in src:
            return fail(f"{key}: postcondition failed: marker missing")
        for needle in needles:
            if needle not in src:
                return fail(f"{key}: postcondition failed: {needle!r} missing")

    for key, (p, src) in texts.items():
        p.write_text(src, encoding="utf-8")
    print(f"patched {len(EDITS)} files: 10.10+ QoS APIs are gated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
