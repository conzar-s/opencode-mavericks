#!/usr/bin/env python3
"""
sqlite-selection-gate.py — prove the Mavericks SQLite fix reaches the runtime.

The bug this guards: macOS bun dlopen()s the SYSTEM libsqlite3 (far older than
3.35 on 10.9, with no RETURNING) instead of bundling its own 3.53.4. The fix
embeds a rebuilt 3.53.4 dylib, extracts it at startup and calls
Database.setCustomSQLite() before any connection opens.

A gate that only ever prints PASS proves nothing. This one runs BOTH controls:

  good: compile a probe that imports the patched selector module, then assert
        sqlite_version() == 3.53.4 AND a RETURNING statement succeeds.
  bad : compile the same probe against a deliberately BROKEN selector (the
        setCustomSQLite call removed), then assert it FAILS — on this build
        host the system SQLite is newer than 3.35, so RETURNING alone would
        pass, which is exactly why the version assertion is the real check.
        The bad control must exit non-zero or this gate fails.

Usage:
  sqlite-selection-gate.py <bun-profile> <opencode-repo-root> <staged-dylib>

All temp files go to a private temp dir and are removed on exit.
"""
import os
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path

EXPECTED_VERSION = "3.53.4"
MARKER = "OPENCODE_MOJAVE_SQLITE_3_53_4"
MODULE_REL = "packages/cli/src/mojave-sqlite.ts"
PAYLOAD_REL = "packages/cli/src/mojave/libsqlite3-3.53.4.dylib"

PROBE = '''import {{ Database }} from "bun:sqlite"
import {{ mojaveSQLiteSelected }} from "{module_path}"
if (mojaveSQLiteSelected !== "{marker}") {{ console.error("MARKER MISMATCH"); process.exit(4) }}
const db = new Database(":memory:")
const version = (db.query("select sqlite_version() as v").get() as {{ v: string }}).v
db.close()
if (version !== "{version}") {{
  console.error("VERSION MISMATCH: " + version)
  process.exit(3)
}}
db2 = new Database(":memory:")
db2.exec("create table t(a integer primary key, b text)")
db2.exec("insert into t(b) values ('x') returning a")
db2.close()
console.log("SELECTED " + version + " {marker}")
'''

BAD_MODULE = '''// Deliberately broken control: correct marker, but NO setCustomSQLite.
// On a host whose system SQLite is also 3.53.4 this control is inconclusive;
// our build host's system SQLite is 3.43.2, so the probe's version assertion
// must fail — proving the gate actually tests the selection, not the marker.
export const mojaveSQLiteSelected = "OPENCODE_MOJAVE_SQLITE_3_53_4"
'''


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)


def main():
    if len(sys.argv) != 4:
        fail("usage: sqlite-selection-gate.py <bun-profile> <opencode-repo-root> <staged-dylib>")
    bun = Path(sys.argv[1])
    root = Path(sys.argv[2])
    staged = Path(sys.argv[3])
    if not bun.is_file() or not os.access(bun, os.X_OK):
        fail(f"bun-profile not executable: {bun}")
    if not staged.is_file():
        fail(f"staged dylib missing: {staged}")
    module = root / MODULE_REL
    if not module.is_file():
        fail(f"selector module missing: {module} (run patch 12 first)")
    src = module.read_text()
    if "Database.setCustomSQLite" not in src or EXPECTED_VERSION not in src:
        fail("selector module does not contain setCustomSQLite + version assertion")
    if MARKER not in src:
        fail(f"selector module missing marker {MARKER}")

    work = Path(tempfile.mkdtemp(prefix="opencode-sqlite-gate-"))
    try:
        good_mod = work / "good-module.ts"
        shutil.copyfile(module, good_mod)
        # The copied module imports the dylib relatively; place a copy beside it.
        (work / "mojave").mkdir()
        shutil.copyfile(staged, work / "mojave" / "libsqlite3-3.53.4.dylib")
        good_probe = work / "good-probe.ts"
        good_probe.write_text(PROBE.format(marker=MARKER, module_path=str(good_mod), version=EXPECTED_VERSION).replace("db2 =", "const db2 ="))

        r = run([str(bun), "build", "--compile", str(good_probe), "--outfile", str(work / "good")], cwd=work)
        if r.returncode != 0:
            fail("good probe did not compile:\n" + r.stderr[-2000:])
        r = run([str(work / "good")], cwd=work)
        print("  good: " + (r.stdout or r.stderr).strip().replace("\n", " | ")[:300])
        if r.returncode != 0:
            fail(f"GOOD control failed (exit {r.returncode}) — the fix does not select SQLite {EXPECTED_VERSION}")

        bad_mod = work / "bad-module.ts"
        bad_mod.write_text(BAD_MODULE)
        bad_probe = work / "bad-probe.ts"
        bad_probe.write_text(PROBE.format(marker=MARKER, module_path=str(bad_mod), version=EXPECTED_VERSION).replace("db2 =", "const db2 ="))
        r = run([str(bun), "build", "--compile", str(bad_probe), "--outfile", str(work / "bad")], cwd=work)
        if r.returncode != 0:
            fail("bad probe did not compile:\n" + r.stderr[-2000:])
        r = run([str(work / "bad")], cwd=work)
        print("  bad : " + (r.stdout or r.stderr).strip().replace("\n", " | ")[:300])
        if r.returncode == 0:
            fail("BAD control PASSED — the gate cannot distinguish a broken selector from the real fix; refusing to trust it")

        print(f"  controls: good PASS, bad FAIL — gate has teeth (version {EXPECTED_VERSION}, RETURNING checked)")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
