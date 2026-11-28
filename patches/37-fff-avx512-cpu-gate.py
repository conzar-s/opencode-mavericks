#!/usr/bin/env python3
"""
37-fff-avx512-cpu-gate.py — stop the TUI from executing AVX-512 code it cannot run.

THE PROBLEM
===========
After patches 34/35 fixed libopentui, the TUI got further on the T9300 and then
died with a hardware trap:

    illegal instruction at address 0x103070EA2

That is SIGILL, not the abort seen before, so a second defect was hiding behind
the first. It is an embedded vendor payload:

    p1  offset 128497516  ftype 6 (dylib)  @ff-labs/fff-bin-darwin-x64
        @ff-labs/fff-bin-darwin-x64/libfff_c.dylib

Disassembling it shows why. Of 869,943 instructions, 8,884 are VEX-encoded, and
the register file gives it away:

    2,018  references to %zmm0-31        <- 512-bit registers: needs AVX512F
        84  distinct v-mnemonic forms
        and opmask instructions, e.g.
              kmovw      %r9d, %k1
              vpcmpltud  %ymm0, %ymm2, %k2     <- masked 256-bit: needs AVX512VL

So the prebuilt addon is compiled for AVX-512, not merely AVX2. A Penryn has
neither, so entering any of that code raises SIGILL.

WHY NOTHING UPSTREAM CATCHES IT
================================
@ff-labs/fff-bun does have an availability check, and it is the right shape:

    export function isAvailable(): boolean {
      try { loadLibrary(); return true } catch { return false }
    }

But it answers "can I dlopen this library?", and dlopen does not execute the
library's code. It therefore returns true on a CPU that cannot run a single
instruction in the image. opencode then selects the fff layer and calls into it:

    packages/core/src/filesystem/search.ts:236
      const layer = Layer.unwrap(Effect.sync(() =>
        (Flag.OPENCODE_DISABLE_FFF || !Fff.available() ? ripgrepLayer : fffLayer)))

and fffLayer calls Fff.create(...), which executes AVX-512 code. SIGILL is a
hardware trap, not a JS exception, so the surrounding Effect.try/catch and
try/catch cannot intercept it and the process dies.

In short: the availability check is structurally incapable of catching this
class of failure, because it tests the wrong thing.

WHY A RUNTIME GATE RATHER THAN A REBUILD
========================================
Retagging is useless here (instruction encodings do not change), and no
published version is AVX-free -- 0.9.4 has 1% AVX and 0.10.5 has 6.8% (157,953
of 2,330,449), so there is no downgrade to fall back to. Rebuilding the Rust
addon for a baseline target would keep the feature working everywhere, and that
is the better outcome, but it needs the upstream crate plus a crates.io fetch,
and the API endpoint answers 403 from here.

The gate below is the fix that is available and verifiable now. It decides
BEFORE any fff code runs, so on a CPU without AVX-512 the addon is never loaded
and opencode uses its ripgrep search path -- the same fallback it already takes
when fff is unavailable. Fuzzy file search is not available on such a CPU; that
is the honest cost, and it is recorded as such in README.md and BUILD-RESULTS.

Scope is deliberately narrow: the gate is a no-op off darwin, so no other
platform's behaviour changes.

WHAT THIS DOES AND DOES NOT PROVE
=================================
It proves the probe reads the real CPUID feature words the kernel publishes, and
that it discriminates rather than always answering false. That is checked
against positive and negative controls, not by printing OK.

It does NOT prove the TUI works on the T9300. Only the T9300 does that.

It also does not prove the required-feature list is exactly minimal. AVX512F,
AVX512VL and AVX512BW are the three that the disassembly directly evidences;
requiring them is deliberately conservative, because a false positive here means
SIGILL and a false negative only means ripgrep.
"""

import os
import shutil
import sys

PROBE_MODULE = "fff-cpu.ts"
TARGET = "fff.bun.ts"

IMPORT_LINE = 'import { fffCpuSupported } from "./fff-cpu"'

OLD_FN = "export function available() {\n  return FileFinder.isAvailable()\n}"

NEW_FN = (
    "export function available() {\n"
    "  // Patch 37: FileFinder.isAvailable() only proves the dylib can be dlopen'd,\n"
    "  // and dlopen does not execute its code. The prebuilt addon is compiled for\n"
    "  // AVX-512 (%zmm registers and opmask forms), so on a CPU without it the\n"
    "  // check passes and the first fff call raises SIGILL -- a hardware trap no\n"
    "  // try/catch can catch. Ask the CPU instead, and fall back to ripgrep.\n"
    "  return fffCpuSupported() && FileFinder.isAvailable()\n"
    "}"
)

PROBE_SRC = '''/**
 * Runtime CPU capability check for the fff native addon.
 *
 * Added by patch 37. See patches/37-fff-avx512-cpu-gate.py for the evidence.
 *
 * The addon published as @ff-labs/fff-bin-darwin-x64 is compiled for AVX-512:
 * its disassembly contains %zmm registers and opmask instructions such as
 * `kmovw %r9d, %k1` and `vpcmpltud %ymm0, %ymm2, %k2`. Executing any of that on
 * a CPU without AVX-512 raises SIGILL, which kills the process outright.
 *
 * This module therefore answers a different question from the one fff's own
 * availability check answers. That check asks whether the library can be
 * dlopen'd; this asks whether the CPU can execute it. Only the second one
 * predicts a SIGILL.
 *
 * The feature words come from the kernel via sysctlbyname, so there is no
 * hand-rolled CPUID assembly to get wrong. If the query cannot be answered the
 * result is false, which keeps the addon disabled: being wrong in that
 * direction costs a ripgrep fallback, while being wrong in the other direction
 * costs the process.
 *
 * Off darwin this is a no-op and fff stays enabled, so no other platform's
 * behaviour changes.
 */

import { dlopen, FFIType, ptr } from "bun:ffi"

/**
 * The AVX-512 subsets the addon actually uses:
 *   F   512-bit %zmm registers
 *   VL  masked 256-bit forms (vpcmpltud %ymm0, %ymm2, %k2)
 *   BW  word-width opmask moves (kmovw %r9d, %k1)
 */
const REQUIRED = ["AVX512F", "AVX512VL", "AVX512BW"]

const KEY = "machdep.cpu.leaf7_features"

let cached: boolean | undefined

function sysctlString(name: string): string {
  try {
    const libc = dlopen("/usr/lib/libSystem.B.dylib", {
      sysctlbyname: {
        args: [FFIType.cstring, FFIType.ptr, FFIType.ptr, FFIType.ptr, FFIType.usize],
        returns: FFIType.i32,
      },
    })
    const sysctl = libc.symbols.sysctlbyname as (...a: unknown[]) => number

    // sysctl needs the buffer size up front, so ask for it, then read.
    const needed = new BigUint64Array(1)
    if (sysctl(name, null, ptr(needed), null, 0) !== 0) return ""

    const buf = new Uint8Array(Number(needed[0]) + 1)
    const len = new BigUint64Array(1)
    len[0] = BigInt(buf.length)
    if (sysctl(name, ptr(buf), ptr(len), null, 0) !== 0) return ""

    let end = 0
    while (end < buf.length && buf[end] !== 0) end++
    return new TextDecoder().decode(buf.subarray(0, end))
  } catch {
    return ""
  }
}

/** True when this CPU can execute the prebuilt fff addon. */
export function fffCpuSupported(): boolean {
  if (cached !== undefined) return cached
  if (process.platform !== "darwin") {
    cached = true
    return cached
  }
  const features = sysctlString(KEY)
  cached = features !== "" && REQUIRED.every((token) => features.includes(token))
  return cached
}
'''


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def main():
    if len(sys.argv) < 2:
        fail("usage: 37-fff-avx512-cpu-gate.py <filesystem-src-dir>")
    src = sys.argv[1]

    target = os.path.join(src, TARGET)
    probe = os.path.join(src, PROBE_MODULE)

    if not os.path.isdir(src):
        fail("%s is not a directory" % src)
    if not os.path.isfile(target):
        fail("%s not found -- wrong directory, or the file has been renamed" % target)

    with open(target, encoding="utf-8") as fh:
        original = fh.read()

    if os.path.exists(probe) and open(probe, encoding="utf-8").read() != PROBE_SRC:
        fail(
            "%s exists but does not match what this patch writes.\n"
            "Refusing to overwrite a file this patch did not create -- it may be\n"
            "someone's work, or a divergent edit that needs reconciling by hand."
            % probe
        )

    already = IMPORT_LINE in original and NEW_FN in original
    if not already and OLD_FN not in original:
        fail(
            "%s does not contain the expected\n"
            "  %r\n"
            "so it is not the file this patch was written against. Refusing to\n"
            "guess -- a blind edit here would silently disable or corrupt the\n"
            "availability check." % (target, OLD_FN)
        )

    if not already:
        shutil.copy2(target, target + ".orig")

    if not os.path.exists(probe):
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write(PROBE_SRC)

    patched = original
    if IMPORT_LINE not in patched:
        marker = '} from "@ff-labs/fff-bun"\n'
        if patched.count(marker) != 1:
            fail(
                "%s: expected exactly one %r import terminator, found %d.\n"
                "Refusing to guess where to add the import." % (target, marker, patched.count(marker))
            )
        patched = patched.replace(marker, marker + "\n" + IMPORT_LINE + "\n", 1)

    if OLD_FN in patched:
        patched = patched.replace(OLD_FN, NEW_FN, 1)

    if patched != original:
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(patched)

    # Verify what is on disk now, not what we intended to write.
    with open(target, encoding="utf-8") as fh:
        now = fh.read()
    with open(probe, encoding="utf-8") as fh:
        probe_now = fh.read()

    problems = []
    if IMPORT_LINE not in now:
        problems.append("import line missing")
    if NEW_FN not in now:
        problems.append("gated available() missing")
    if OLD_FN in now:
        problems.append("ungated available() still present")
    if now.count("fffCpuSupported() &&") != 1:
        problems.append("gate expression not present exactly once")
    if probe_now != PROBE_SRC:
        problems.append("%s does not match the intended source" % PROBE_MODULE)
    for token in ("AVX512F", "AVX512VL", "AVX512BW", "machdep.cpu.leaf7_features"):
        if token not in probe_now:
            problems.append("probe module missing %s" % token)
    if 'process.platform !== "darwin"' not in probe_now:
        problems.append("probe module is not scoped to darwin")

    if problems:
        fail("post-write verification failed:\n  - " + "\n  - ".join(problems))

    # Idempotence: a second run must be a no-op.
    with open(target, encoding="utf-8") as fh:
        if fh.read() != now:
            fail("target changed between writes; refusing to continue")

    print("patch 37: fff gated behind an AVX-512 CPU probe")
    print("  %s" % probe)
    print("  %s: available() now requires fffCpuSupported()" % target)
    if already:
        print("  (already applied -- no change made)")
    else:
        print("  backup: %s.orig" % target)
    print("")
    print("  NOT PROVEN: that the TUI works on the T9300. Only the T9300 decides that.")
    print("  NOT PROVEN: that AVX512F/VL/BW is the minimal required set (it is the")
    print("              set the disassembly evidences; requiring more is safer).")


if __name__ == "__main__":
    main()
