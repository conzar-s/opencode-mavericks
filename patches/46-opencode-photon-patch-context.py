#!/usr/bin/env python3
"""
46-opencode-photon-patch-context.py — correct an upstream patch hunk that
Bun 1.4.5 refuses to apply.

THE PROBLEM
===========
The pinned opencode v2 tree declares `packageManager: bun@1.4.2` and carries
`patches/@silvia-odwyer%2Fphoton-node@0.3.4.patch` in patchedDependencies.
Its last hunk (patch line 276) has three context lines carrying one extra
leading space each. The published npm tarball has:

    line 4509: '    ;'
    line 4510: '};'
    line 4511: ''

so the correct unified-diff context lines are '     ;', ' };' and ' '.
Upstream shipped '      ;', '  };' and '  '. Bun 1.4.2 applied it anyway;
1.4.5 fails the install with:

    error: failed applying patch file: hunk #10 does not apply to photon_rs.js
           (expected at line 4509)

WHY THIS IS SAFE
================
Only context lines change. Every '-' and '+' line — including the actual fix
that redirects photon-node at opencode's embedded wasm — is left byte-for-byte
intact, so the resulting package is identical. The bun.lock entry stores the
patch by path, not by hash, so no lockfile update is needed.

Run this AFTER cloning opencode v2 and BEFORE `bun install`. It is idempotent
and fails loudly if the hunk shape is neither the known-bad nor known-good
form, so an upstream rebase cannot be silently mis-patched.
"""

import os
import sys

PATCH_NAME = "@silvia-odwyer%2Fphoton-node@0.3.4.patch"
HUNK_HEADER = (
    b"@@ -4509,7 +4510,8 @@ "
    b"module.exports.__wbindgen_init_externref_table = function() {"
)
# Unified-diff context lines carry a leading marker space; the rest must match
# the published photon_rs.js bytes exactly.
OLD_CONTEXT = (b"      ;", b"  };", b"  ")
NEW_CONTEXT = (b"     ;", b" };", b" ")
# The added line in the final hunk; its presence proves we edited the right file.
MARKER = b"globalThis.__OPENCODE_PHOTON_WASM_PATH"


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: 46-opencode-photon-patch-context.py <path/to/%s>" % PATCH_NAME)
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    raw = open(path, "rb").read()
    nl = b"\r\n" if b"\r\n" in raw else b"\n"
    if sum(1 for l in raw.splitlines() if l.startswith(b"@@ ")) != 10:
        fail("%s no longer has the expected 10 hunks; refusing to guess" % path)
    if raw.count(HUNK_HEADER) != 1:
        fail("expected exactly one final hunk header in %s" % path)

    old = nl.join((HUNK_HEADER,) + OLD_CONTEXT)
    new = nl.join((HUNK_HEADER,) + NEW_CONTEXT)
    n_old, n_new = raw.count(old), raw.count(new)

    if n_new and not n_old:
        print("46-opencode-photon-patch-context: already applied")
        return 0
    if n_old != 1 or n_new:
        fail("unexpected hunk #10 context shape (old=%d, new=%d)" % (n_old, n_new))

    open(path, "wb").write(raw.replace(old, new, 1))

    check = open(path, "rb").read()
    if check.count(new) != 1 or check.count(old) != 0:
        fail("self-verify failed: corrected context not found after rewrite")
    if MARKER not in check:
        fail("self-verify failed: the hunk's added wasm-path line disappeared")
    print("46-opencode-photon-patch-context: hunk #10 context corrected to the published tarball")
    return 0


if __name__ == "__main__":
    sys.exit(main())
