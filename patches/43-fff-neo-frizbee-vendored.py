#!/usr/bin/env python3
"""
43-fff-neo-frizbee-vendored.py — point fff at the vendored neo_frizbee.

WHY
===
Patch 42 rewrites neo_frizbee in place, but neo_frizbee is a crates.io
dependency, not a fff source file. Editing the copy in ~/.cargo/registry would be
invisible to review, would not survive `cargo update`, and would silently revert
the moment the registry cache is cleared. So the crate is vendored under
fff/vendor/neo_frizbee and selected with a [patch.crates-io] override.

Cargo resolves [patch.crates-io] ahead of the registry, so the vendored tree is
what actually compiles. `cargo build -v` will show the path, and Cargo.lock will
record it with a `path` source instead of a registry checksum -- both are checked
by this script's caller after the build, because a patch section that does not
take effect is otherwise indistinguishable from one that does.

Idempotent, self-verifying, refuses to clobber an existing different override.
"""
import os
import re
import sys

MARKER = "Mojave port (patch 43)"

ANCHOR = "[profile.bench]\n"

BLOCK = (
    "# Mojave port (patch 43): neo_frizbee is vendored under vendor/neo_frizbee so\n"
    "# that patch 42 (compile the AVX backends only when the target CPU has AVX)\n"
    "# applies to something Cargo will actually build. Without this override the\n"
    "# registry copy compiles and libfff_c.dylib keeps ~88.5k AVX instructions that\n"
    "# a Penryn cannot execute.\n"
    "[patch.crates-io]\n"
    'neo_frizbee = { path = "vendor/neo_frizbee" }\n'
    "\n"
)


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def verify(text, path):
    if MARKER not in text:
        fail("self-verify failed: marker missing")
    if "[patch.crates-io]" not in text:
        fail("self-verify failed: the patch table is missing")
    if text.count("[patch.crates-io]") != 1:
        fail("self-verify failed: expected exactly 1 [patch.crates-io], found %d"
            % text.count("[patch.crates-io]"))
    m = re.search(r'^\s*neo_frizbee\s*=\s*\{\s*path\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        fail("self-verify failed: no neo_frizbee path override found")
    if m.group(1) != "vendor/neo_frizbee":
        fail("self-verify failed: override points at %r, expected 'vendor/neo_frizbee'"
            % m.group(1))
    return m.group(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: 43-fff-neo-frizbee-vendored.py <fff Cargo.toml>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    if MARKER in text:
        verify(text, path)
        print("43-fff-neo-frizbee-vendored: already applied")
        return 0

    # Never silently take over an override somebody else wrote.
    existing = re.search(r'^\[patch[^\]]*\]', text, re.M)
    if existing:
        fail("%s already has a %s section.\nRefusing to merge into it: upstream may "
             "depend on that patch and the two could conflict. Merge by hand."
             % (path, existing.group(0)))

    if ANCHOR not in text:
        fail("could not find the [profile.bench] anchor in %s.\nRefusing to guess a "
             "position for the patch table -- appending at the wrong place could put "
             "it inside another table and change that table's meaning. Re-read the "
             "file and update this patch." % path)

    out = text.replace(ANCHOR, BLOCK + ANCHOR, 1)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(out)

    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    rel = verify(check, path)

    # The override must point at something that exists, or Cargo fails with a
    # confusing error much later.
    root = os.path.dirname(os.path.abspath(path))
    target = os.path.join(root, rel)
    if not os.path.isfile(os.path.join(target, "Cargo.toml")):
        fail("override points at %s, which has no Cargo.toml -- vendor the crate "
             "before applying this patch" % target)

    print("43-fff-neo-frizbee-vendored: fff now builds neo_frizbee from %s" % rel)
    return 0


if __name__ == "__main__":
    sys.exit(main())