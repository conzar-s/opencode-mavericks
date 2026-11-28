#!/usr/bin/env python3
"""
39-opencode-pty-macos-target-floor.py — pin the macOS deployment floor for the
@opencode-ai/pty native binary (and the Ghostty Zig library it statically links).

THE PROBLEM
===========
@opencode-ai/pty's published darwin-x64 binary carries `minos 11.0` and, worse,
56 SHA-NI instructions above the Penryn floor with no runtime dispatch. SHA-NI
is Intel Goldmont+/Ice Lake; a Penryn T9300 raises SIGILL on it.

The minos half is a target-selection bug in build.rs. Ghostty's Zig core is
built by a build.rs that shells out to `zig build`, and it only passes an
explicit target when CROSS-compiling:

    if env::var("HOST").as_deref() != Ok(target.as_str()) {
        ...
        "x86_64-apple-darwin" => "x86_64-macos",
        build.arg(format!("-Dtarget={zig_target}"));
    }

On a native release build HOST == TARGET, so `-Dtarget` is never passed, Zig
falls back to its default `x86_64-macos`, and a bare macOS target string in Zig
means "whatever default minimum" — 13.0 on a current toolchain. That floor wins
at link time and dyld then refuses the binary on 10.9. Setting
MACOSX_DEPLOYMENT_TARGET does NOT help: it governs rustc's own load command, not
the Zig object's.

THE FIX
=======
Honour MOJAVE_TARGET: when it is set, always pass -Dtarget, and append the
floor to the macOS targets. Linux/Windows targets are left alone. Unset, the
file is byte-for-byte upstream, so this patch is inert for anyone not doing the
Mavericks port.

NOTE ON THE SHA-NI HALF
=======================
This patch does NOT fix the ISA problem and does not claim to. That is a
codegen question handled at build time by -Ctarget-cpu (see
rebuild-opencode-pty.sh) and then MEASURED by kit/isa-census.py, which must
report zero unguarded instructions above the Penryn floor before the binary is
allowed anywhere near the opencode build. A load-command fix cannot fix codegen.

Idempotent, self-verifying, and fails loudly if upstream restructures the block.
"""
import os
import re
import sys

GATE_OLD = '    if env::var("HOST").as_deref() != Ok(target.as_str()) {\n'
GATE_NEW = (
    '    // Mojave port (patch 39): on a NATIVE build HOST == TARGET, so upstream\n'
    '    // skips -Dtarget entirely and Zig falls back to its default\n'
    '    // `x86_64-macos` -- which means "whatever default minimum", i.e. 13.0 on\n'
    '    // a current toolchain. That floor wins at link time and dyld then refuses\n'
    '    // the binary on 10.9. Force an explicit target whenever a floor is asked\n'
    '    // for, so MOJAVE_TARGET actually reaches the Zig invocation.\n'
    '    let macos_floor = env::var("MOJAVE_TARGET").ok();\n'
    '    if env::var("HOST").as_deref() != Ok(target.as_str()) || macos_floor.is_some() {\n'
)

ARG_OLD = '        build.arg(format!("-Dtarget={zig_target}"));\n'
ARG_NEW = (
    '        // Pin the macOS floor; Zig accepts "x86_64-macos.10.9".\n'
    '        let zig_target = match macos_floor {\n'
    '            Some(ref floor) if zig_target.contains("-macos") => format!("{zig_target}.{floor}"),\n'
    '            _ => zig_target.to_string(),\n'
    '        };\n'
    '        build.arg(format!("-Dtarget={zig_target}"));\n'
)

# Trees patched by an earlier revision carry the same rewrite with a 10.14
# example in the explanatory comment. Accept that exact payload there too so
# the self-verification still recognises it; fresh patches use the 10.9
# Mavericks example in ARG_NEW above.
ARG_NEW_LEGACY = ARG_NEW.replace("x86_64-macos.10.9", "x86_64-macos.10.14")

MARKER = "Mojave port (patch 39)"


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def verify(check, path):
    """Full self-verification. Runs on BOTH the fresh and already-applied paths.

    An earlier version only ran these checks after writing, so a file that was
    already patched but had since been duplicated or half-reverted sailed
    through as "already applied". Verified-by-construction, not by optimism.
    """
    if MARKER not in check:
        fail("self-verify failed: marker missing")
    if GATE_NEW not in check:
        fail("self-verify failed: the macOS floor gate is not installed")
    if ARG_NEW not in check and ARG_NEW_LEGACY not in check:
        fail("self-verify failed: the -Dtarget rewrite is not installed")
    if GATE_OLD in check:
        fail("self-verify failed: the original HOST!=TARGET gate is still present")
    # NB: a substring test for the original -Dtarget line is useless here --
    # ARG_NEW *ends with* ARG_OLD verbatim, so "old in new" is always true and
    # the check could never fail. Count instead: exactly one -Dtarget argument.
    n_arg = check.count('build.arg(format!("-Dtarget=')
    if n_arg != 1:
        fail("self-verify failed: expected exactly 1 -Dtarget argument, found %d" % n_arg)
    if not re.search(r'MOJAVE_TARGET', check):
        fail("self-verify failed: MOJAVE_TARGET is never read")
    return True


def main():
    if len(sys.argv) != 2:
        fail("usage: 39-opencode-pty-macos-target-floor.py <opencode-pty build.rs>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    if MARKER in text:
        # Already applied -- but verify anyway, so a partially reverted or
        # duplicated file is reported instead of trusted.
        verify(text, path)
        print("39-opencode-pty-macos-target-floor: already applied")
        return 0

    if GATE_OLD not in text:
        fail("could not find the HOST!=TARGET gate in %s.\n"
             "Refusing to guess: upstream restructured the Zig invocation, so this\n"
             "patch no longer applies. Re-read build.rs and update it." % path)
    if ARG_OLD not in text:
        fail("could not find the -Dtarget argument in %s.\n"
             "Refusing to guess: re-read build.rs and update this patch." % path)

    out = text.replace(GATE_OLD, GATE_NEW, 1).replace(ARG_OLD, ARG_NEW, 1)

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(out)

    # Self-verify by re-reading (same checks the already-applied path runs).
    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    verify(check, path)

    print("39-opencode-pty-macos-target-floor: ghostty zig target now honours MOJAVE_TARGET")
    return 0


if __name__ == "__main__":
    sys.exit(main())