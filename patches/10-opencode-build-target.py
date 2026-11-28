#!/usr/bin/env python3
"""
10-opencode-build-target.py — let OPENCODE_BUN_TARGET make the opencode
build.ts self-embed the source-built bun.

Without this, `target: name.replace(pkg.name, "bun")` resolves to the prebuilt
"bun-darwin-x64" package from the registry and the build downloads it, ignoring
our locally-built (no-AVX / Mavericks) bun. With OPENCODE_BUN_TARGET=bun-darwin-x64
the compile target matches the host default, so the standalone executable
self-embeds the bun we just built.

The dangerous failure mode is quiet: an unpatched build.ts still SUCCEEDS, it
just silently embeds the registry's AVX2 bun instead of ours, and the only
symptom is a SIGILL on the target. So this patch must never claim success it
did not deliver.

Idempotent: patching twice is a no-op.

TWO BUGS FIXED HERE (found by negative control against v2, not by inspection)
===========================================================================
1. Silent no-op. The rewrite loop is NOT guarded by `already`, so a file that
   carries the declaration but lost the use gets rewritten IN MEMORY -- and then
   the `already` branch printed "already patched - OK" and returned WITHOUT
   calling write_text(). Result: exit 0, "OK" on stdout, file untouched, and the
   build would have embedded the wrong bun. Fixed by writing whenever
   `changed > 0`, whatever `already` said, and labelling that case "repaired".
2. Too-weak idempotency check. `decl >= 1 and use >= 1` accepts a DUPLICATED
   use (decl=1, use=2), so drift that duplicates the compile target is
   reported as clean. Fixed by demanding exactly 1 decl and exactly 1 use.
"""
import re
import sys
import pathlib

V1 = re.compile(r'^(\s*)target:\s*name\.replace\(pkg\.name, "bun"\)(\s+as\s+[\w.]+)?,')
V2 = re.compile(r'^(\s*)target:\s*target\.replace\(binary, "bun"\)(\s+as\s+[\w.]+)?,')

def patch(p):
    lines = p.read_text().splitlines()
    already = any("compileTargetOverride" in l for l in lines)
    out = []
    changed = 0
    for line in lines:
        if not already and re.match(r"^const singleFlag = ", line):
            out.append("const compileTargetOverride = process.env.OPENCODE_BUN_TARGET")
            changed += 1
        m = V1.match(line) or V2.match(line)
        if m:
            expr = 'name.replace(pkg.name, "bun")' if "name.replace" in line else 'target.replace(binary, "bun")'
            out.append(f"{m.group(1)}target: (compileTargetOverride ?? {expr}){m.group(2) or ''},")
            changed += 1
            continue
        out.append(line)
    return out, changed, already

out, changed, already = patch(pathlib.Path(sys.argv[1]))
decl = sum(1 for l in out if "const compileTargetOverride = process.env.OPENCODE_BUN_TARGET" in l)
use = sum(1 for l in out if "compileTargetOverride ?? " in l)
print("changed lines:", changed, "| decl:", decl, "| use:", use)

# Exactly one of each, always -- not ">=" 1. A duplicate is drift, not success.
if decl != 1 or use != 1:
    print("ERROR: expected exactly 1 decl + 1 use; got decl=%d use=%d" % (decl, use), file=sys.stderr)
    if already:
        print("ERROR: build.ts is in a half-patched / duplicated state", file=sys.stderr)
    sys.exit(1)

# Write on ANY change. `already` only decides the wording, never whether the
# fix reaches disk -- that mistake is bug 1 above.
if changed > 0:
    pathlib.Path(sys.argv[1]).write_text("\n".join(out) + "\n")
    print("repaired OK (was half-patched)" if already else "patched OK")
else:
    print("already patched - OK")