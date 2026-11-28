#!/usr/bin/env python3
"""
41-fff-macos-target-cpu-floor.py — hold fff's x86-64 codegen at the Penryn floor.

THE PROBLEM
===========
The shipped @ff-labs/fff-bin-darwin-x64 libfff_c.dylib (0.10.5) carries
151,226 AVX-encoded instructions in code that is NOT runtime-dispatched, all of
them inside neo_frizbee::matcher::backend::algo11::MatcherImpl. A Penryn raises
SIGILL on the first one executed. It also declares `minos 13.0`.

Upstream explains itself in Cargo.toml, innocently:

    [profile.ci]
    inherits = "release"
    # we use lto=fat locally for better SIMD for the march=native but
    # on CI when we cross compiling we should not exclude any cpu flags checking
    lto = "thin"

i.e. the maintainer builds release artifacts with `march=native` on whatever
machine is to hand, and `lto = "fat"` then gives LLVM license to select whatever
instructions it likes. On a modern host that means AVX/AVX2 baked straight into
the hot path, with no cpuid guard, because nothing in the code asks for one.
That is correct for a build host you control and wrong for a CPU you don't.

WHAT THIS PATCH DOES
====================
Adds `-Ctarget-cpu=penryn` to the macOS rustflags in fff's .cargo/config.toml.
penryn == SSE4.1, SSE4.2, SSSE3, PCLMUL. It excludes AES-NI (Westmere), popcnt
bit misuse, and everything from AVX up -- which is exactly the set the T9300 can
execute and no more.

WHY EDIT THE CONFIG INSTEAD OF EXPORTING RUSTFLAGS
==================================================
This is the part that is easy to get wrong. fff's config already carries
    -C link-arg=-undefined -C link-arg=dynamic_lookup
for macOS, which the cdylib needs. Cargo does NOT merge the RUSTFLAGS
environment variable with `target.*.rustflags`: if RUSTFLAGS is set it replaces
the configured list outright. Exporting RUSTFLAGS to add target-cpu would
silently drop dynamic_lookup and break the link in a way that looks like an
unrelated toolchain problem. Appending to the same array keeps both.

The 10.14 load-command floor is NOT set here -- MACOSX_DEPLOYMENT_TARGET
governs that, and the build script exports it.

Idempotent, self-verifying, and refuses to guess if upstream restructures the
array or already sets a conflicting target-cpu.
"""
import os
import re
import sys

MARKER = "Mojave port (patch 41)"

# Matched with a regex rather than a literal so the patch does not encode an
# indentation guess. (It did once: the file uses two-space indent, a pretty-
# printed inspection made it look like four, and the patch correctly refused to
# apply. Guessing whitespace is how you end up appending to the wrong array.)
ANCHOR_RE = re.compile(r'^([ \t]*)"-C", "link-arg=dynamic_lookup",\n', re.M)


def _new_block(indent):
    i = indent
    return (
        i + '"-C", "link-arg=dynamic_lookup",\n'
        + i + '# Mojave port (patch 41): upstream release builds use `march=native` with\n'
        + i + '# lto=fat (see the [profile.ci] comment in Cargo.toml), so LLVM bakes AVX\n'
        + i + "# straight into neo_frizbee's MatcherImpl with no cpuid guard -- 151,226\n"
        + i + '# VEX instructions that a Penryn SIGILLs on. penryn keeps SSE4.2 (which the\n'
        + i + '# T9300 has) and drops everything from AVX up. Appended here rather than\n'
        + i + '# exported as RUSTFLAGS because that would DISCARD the two link-args\n'
        + i + '# above -- Cargo replaces, it does not merge.\n'
        + i + '"-Ctarget-cpu=penryn",\n'
    )


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def verify(text, path):
    if MARKER not in text:
        fail("self-verify failed: marker missing")
    if '"-Ctarget-cpu=penryn",' not in text:
        fail("self-verify failed: the target-cpu line is not installed")
    # NB: a substring test for the anchor cannot be used here -- the new block
    # CONTAINS the anchor line verbatim, so "old in new" is always true and the
    # check could never fail. Count instead.
    if text.count('"link-arg=dynamic_lookup"') != 1:
        fail("self-verify failed: expected exactly 1 dynamic_lookup, found %d"
            % text.count('"link-arg=dynamic_lookup"'))
    if text.count('"link-arg=-undefined"') != 1:
        fail("self-verify failed: the -undefined link-arg was lost")
    n_cpu = text.count('"-Ctarget-cpu=')
    if n_cpu != 1:
        fail("self-verify failed: expected exactly 1 target-cpu, found %d" % n_cpu)
    if not re.search(r'-Ctarget-cpu=penryn', text):
        fail("self-verify failed: the pinned target-cpu is not penryn")
    # Refuse to sit next to a conflicting cpu claim.
    for other in re.findall(r'-Ctarget-cpu=([A-Za-z0-9_.-]+)', text):
        if other != "penryn":
            fail("self-verify failed: conflicting -Ctarget-cpu=%s alongside penryn" % other)
    return True


def main():
    if len(sys.argv) != 2:
        fail("usage: 41-fff-macos-target-cpu-floor.py <fff .cargo/config.toml>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    if MARKER in text:
        verify(text, path)
        print("41-fff-macos-target-cpu-floor: already applied")
        return 0

    found = len(ANCHOR_RE.findall(text))
    if found != 1:
        fail("could not find exactly one `\"-C\", \"link-arg=dynamic_lookup\"` line in %s (found %d).\n"
             "Refusing to guess: upstream restructured the macOS rustflags array, and\n"
             "appending to the wrong array would either lose the link-args or apply\n"
             "the target-cpu to the wrong platform. Re-read the file and update."
             % (path, found))

    indent = ANCHOR_RE.findall(text)[0]
    out = ANCHOR_RE.sub(lambda m: _new_block(indent), text, count=1)

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(out)

    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    verify(check, path)

    print("41-fff-macos-target-cpu-floor: fff macOS codegen pinned to -Ctarget-cpu=penryn")
    return 0


if __name__ == "__main__":
    sys.exit(main())