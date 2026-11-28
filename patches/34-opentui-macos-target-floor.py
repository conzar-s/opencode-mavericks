#!/usr/bin/env python3
"""
34-opentui-macos-target-floor.py — pin OpenTUI's macOS deployment target.

THE BUG THIS FIXES
==================
Every non-TUI command works on the T9300. The TUI dies at startup with
CrashReason::Abort, and the crash handler helpfully annotates it "CPU lacks
AVX support" -- which is a red herring (see below). The real cause is a
load-command floor in a vendor prebuilt that opencode embeds verbatim.

opencode's build (packages/opencode/script/build.ts) shells out to

    bun install --os="*" --cpu="*"

so the compiled binary embeds the *npm-published* native assets as bunfs
files. The TUI's renderer is @opentui/core's Zig core, shipped as a
prebuilt `libopentui.dylib` in @opentui/core-darwin-x64. That dylib carries

    LC_BUILD_VERSION  platform 1  minos 13.0  sdk 15.5

dyld refuses to load a dylib whose minos exceeds the running OS: libopentui
originally carried minos 13.0 and watcher.node originally had minos 10.15,
and dyld refuses both of those floors on 10.9 Mavericks. The libopentui
floor makes the Bun FFI dlopen in @opentui/core's platform/ffi.ts fail. That
call sits behind a top-level `await import(..., { with: { type: "file" } })`
in the package's index.bun.js with no try/catch, which is why the process
aborts rather than degrading.

Upstream cause, packages/core/src/zig/build.zig:

    // Unpinned linux-gnu targets can bind host libm symbols such as GLIBC_2.29.
    const SUPPORTED_TARGETS = [_]SupportedTarget{
        .{ .zig_target = "x86_64-linux-gnu.2.17", ... },
        .{ .zig_target = "x86_64-macos",        ... },   // <-- no version

A bare `x86_64-macos` in Zig means "whatever default minimum", which on a
current toolchain is 13.0. The comment directly above the block documents
this exact class of hazard for glibc, and the four Linux targets are all
pinned to 2.17 for that reason. The two macOS targets are the ones nobody
pinned. This patch pins them.

WHAT THIS IS NOT
================
It is not an AVX problem, and the earlier diagnosis along those lines was
wrong. Verified on the shipped @opentui/core-darwin-x64@0.4.5 payload:
0 AVX, 0 AVX2, 0 FMA, 0 SSE4.2, 0 BMI2 instructions, and a full mnemonic
histogram that is identical to a `-Dtarget=x86_64-macos.10.9` rebuild
(390 distinct mnemonics both sides, empty delta). The dylib is
baseline/SSSE3-era code and is safe on a Penryn T9300.

Bun's "CPU lacks AVX support" line is emitted by print_metadata()
(src/crash_handler/lib.rs) for *any* crash on a CPU without AVX, via
`is_ancient_cpu = !cpu_features.has_any_avx()`. It is a crash-handler
annotation, not a startup check. The T9300 is the only machine in this
exercise without AVX, so it got blamed for an unrelated fault.

This patch is therefore a one-line deployment-target change, not a codegen
change. Patch 34 does not rebuild anything by itself; rebuild-libopentui.sh
clones opentui at the pinned version, runs this patch, and drives Zig. See
also 35-opencode-libopentui-override.py, which is what actually gets the
rebuilt dylib into the opencode binary.
"""

import os
import re
import sys

DEFAULT_FLOOR = os.environ.get("MOJAVE_TARGET", "10.9")

# Zig target string -> the literal that must appear in SUPPORTED_TARGETS.
MACOS_TARGETS = ("x86_64-macos", "aarch64-macos")

OLD = "\n".join(
    [
        '// Unpinned linux-gnu targets can bind host libm symbols such as GLIBC_2.29.',
        "const SUPPORTED_TARGETS = [_]SupportedTarget{",
        '    .{ .zig_target = "x86_64-linux-gnu.2.17", .output_name = "x86_64-linux", .description = "Linux x86_64" },',
        '    .{ .zig_target = "aarch64-linux-gnu.2.17", .output_name = "aarch64-linux", .description = "Linux aarch64" },',
        '    .{ .zig_target = "x86_64-linux-musl", .output_name = "x86_64-linux-musl", .description = "Linux x86_64 (musl)" },',
        '    .{ .zig_target = "aarch64-linux-musl", .output_name = "aarch64-linux-musl", .description = "Linux aarch64 (musl)" },',
        '    .{ .zig_target = "x86_64-macos", .output_name = "x86_64-macos", .description = "macOS x86_64 (Intel)" },',
        '    .{ .zig_target = "aarch64-macos", .output_name = "aarch64-macos", .description = "macOS aarch64 (Apple Silicon)" },',
    ]
)


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: 34-opentui-macos-target-floor.py <opentui build.zig>")
    path = sys.argv[1]
    floor = DEFAULT_FLOOR

    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    # ── state of each macOS target: absent / bare / pinned-to-what ────────────
    # NOTE ON THE ALREADY-APPLIED CHECK (bug fixed here)
    # ------------------------------------------------------
    # The previous version treated "macOS targets carry an explicit version" as
    # success, i.e. `x86_64-macos.13.0` counted as "already applied to 10.9".
    # opentui 0.5.14 pins 13.0 UPSTREAM, so on v2 this patch would have printed
    # "already applied (macOS targets pinned to 10.9)" while leaving 13.0 in
    # place -- a green light on a gate that had not actually been satisfied, and
    # the dylib would still carry minos 13.0 and still abort the TUI on 10.9.
    #
    # Correct rule: only an EXPLICIT pin equal to the requested floor counts as
    # already-applied. A pin ABOVE the floor is precisely the bug, so it is
    # rewritten, not accepted.
    states = {}
    for t in MACOS_TARGETS:
        m = re.search(r'\.zig_target\s*=\s*"%s(?:\.(\d+)\.(\d+))?"' % re.escape(t), text)
        if not m:
            states[t] = ("absent", None)
        elif m.group(1) is None:
            states[t] = ("bare", None)
        else:
            states[t] = ("pinned", "%s.%s" % (m.group(1), m.group(2)))

    missing = [t for t, (kind, _) in states.items() if kind == "absent"]
    if missing:
        fail(
            "no .zig_target entry for %s in %s.\n"
            "Refusing to guess: this patch only rewrites the macOS target\n"
            "strings. If upstream renamed or restructured SUPPORTED_TARGETS,\n"
            "read the file and update this patch." % (", ".join(missing), path)
        )

    want = tuple(floor.split(".", 1))
    already = all(
        states[t][0] == "pinned" and states[t][1] == floor for t in MACOS_TARGETS
    )
    if already:
        print("34-opentui-macos-target-floor: already applied (macOS targets pinned to %s)" % floor)
        return 0

    # Rewrite every macOS target to the floor, whatever it looked like before.
    patched = text
    for t in MACOS_TARGETS:
        pattern = r'(\.zig_target\s*=\s*")%s(?:\.\d+\.\d+)?(")' % re.escape(t)
        patched, n = re.subn(pattern, lambda m, t=t: "%s%s.%s%s" % (m.group(1), t, floor, m.group(2)), patched)
        if n != 1:
            fail("internal: expected to rewrite exactly one %s target, rewrote %d" % (t, n))

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(patched)

    # Self-verify by re-reading: every macOS target must now read the floor.
    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    for t in MACOS_TARGETS:
        if not re.search(r'\.zig_target\s*=\s*"%s\.%s"' % (re.escape(t), re.escape(floor)), check):
            fail("self-verify failed: %s is not pinned to %s" % (t, floor))
    if OLD in check:
        fail("self-verify failed: the unpinned block is still present")

    before = ", ".join("%s=%s" % (t, states[t][1] or "unpinned") for t in MACOS_TARGETS)
    print("34-opentui-macos-target-floor: pinned %s to %s" % (", ".join(MACOS_TARGETS), floor))
    print("  (was: %s)" % before)
    return 0


if __name__ == "__main__":
    sys.exit(main())
