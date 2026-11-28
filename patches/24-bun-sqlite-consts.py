#!/usr/bin/env python3
"""
24-bun-sqlite-consts.py — bridge sqlite constants missing from an older SDK
(e.g. the 10.15 fallback).

On macOS bun's node:sqlite compiles against the SDK's <sqlite3.h> (the lazy
LAZY_LOAD_SQLITE=1 path: src/jsc/bindings/sqlite/lazy_sqlite3.h includes
"sqlite3.h"). The 10.15 SDK ships sqlite3.h 3.28.0, which predates the
SQLITE_DBCONFIG_DQS_DML and SQLITE_DBCONFIG_DQS_DDL db-config options
(sqlite 3.41) and the SQLITE_DIRECTONLY flag (sqlite 3.37). NodeSqlite.cpp
uses all three unconditionally, so the build fails with "use of undeclared
identifier 'SQLITE_DBCONFIG_DQS_DML'" etc.

The in-tree bundled-amalgamation header (sqlite3_local.h, sqlite 3.53.4)
defines them, but on the lazy path it is inert: the SDK header sets the
SQLITE3_H include guard first, so its contents are skipped. Rather than swap
the header (which would change the numeric constants passed to the runtime
sqlite on modern SDKs), bridge just the three missing macros after the system
include, using the amalgamation's own values. 1013/1014 do not collide with
sqlite 3.28's range (SQLITE_DBCONFIG_MAX=1011), and on runtimes old enough to
predate the DQS options they are inert anyway.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "// SQLITE_DBCONFIG_DQS_DML / DQS_DDL / DIRECTONLY bridge (Mojave)"
if MARKER in src:
    sys.stdout.write("lazy_sqlite3.h: already patched — OK\n")
    sys.exit(0)

ANCHOR = '#include "sqlite3.h"\n'
if src.count(ANCHOR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one '#include \"sqlite3.h\"'; found {src.count(ANCHOR)}\n"
    )
    sys.exit(1)

REPLACEMENT = '''#include "sqlite3.h"

// SQLITE_DBCONFIG_DQS_DML / DQS_DDL / DIRECTONLY bridge (Mojave): the 10.15
// SDK ships sqlite3.h 3.28.0, which predates the DQS db-config options
// (sqlite 3.41) and the DIRECTONLY flag (3.37). NodeSqlite.cpp uses all three
// unconditionally; define them from the bundled amalgamation header
// (sqlite3_local.h, 3.53.4) when the SDK lacks them. 1013/1014 don't collide
// with sqlite 3.28's range (max 1011), and on runtimes old enough to predate
// the DQS options the values are inert anyway.
#ifndef SQLITE_DBCONFIG_DQS_DML
#define SQLITE_DBCONFIG_DQS_DML 1013 /* int int* */
#define SQLITE_DBCONFIG_DQS_DDL 1014 /* int int* */
#endif
#ifndef SQLITE_DIRECTONLY
#define SQLITE_DIRECTONLY 0x000080000
#endif
'''
src = src.replace(ANCHOR, REPLACEMENT)
p.write_text(src)
sys.stdout.write("lazy_sqlite3.h: patched (sqlite constants bridge)\\n")
sys.exit(0)