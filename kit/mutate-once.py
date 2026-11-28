#!/usr/bin/env python3
"""Negative-control runner for isa-census.py.

Swaps ONE marker alternative for a _GONE spelling, runs the census on the
target, then restores. The restore is self-healing in both directions:

  * it repairs residue at entry, so a process killed mid-run by a server
    restart cannot leave the gate mutated for whoever comes next;
  * it restores in a finally, so the normal path also restores.

Every check in this project is validated by a NON-ZERO exit against known-bad
input. A mutation that does NOT make the census fail proves the marker is
inert -- that its absence changes nothing -- and an inert marker is a check
that only looks like a check. So a mutation that passes silently is a FAIL
here, not a pass.

Usage: mutate-once.py <old-marker-fragment> <new-marker-fragment> <binary>
"""
import subprocess
import sys

CENSUS = "kit/isa-census.py"


def read():
    with open(CENSUS) as f:
        return f.read()


def write(s):
    with open(CENSUS, "w") as f:
        f.write(s)


def heal(s):
    """Undo every _GONE mutation this script can perform."""
    return s.replace("ipint_simd_GONE|", "ipint_simd|") \
            .replace("keccak_GONE|", "keccak_f_x4|BORINGSSL_keccak_short_x4|") \
            .replace("ctiMasm_GONE|beeu_GONE",
                     "ctiMasmProbeTrampolineAVX|beeu_mod_inverse_vartime") \
            .replace("jsc_llint_wasmScope_GONE|", "jsc_llint_wasmScope|")


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    old, new, binary = sys.argv[1], sys.argv[2], sys.argv[3]

    s = read()
    if "_GONE" in s:
        write(heal(s))          # repair residue from an earlier interruption
        print("  [healed] repaired residue left by an earlier run")

    orig = read()
    if old not in orig:
        print("  [FAIL] anchor %r is not present; refusing to guess" % old)
        return 2
    try:
        write(orig.replace(old, new, 1))
        r = subprocess.run(["python3", CENSUS, binary],
                           capture_output=True, text=True)

        # A non-zero exit is NOT sufficient evidence that the gate fired. A
        # malformed edit makes the census die with a SyntaxError, which also
        # exits non-zero, and treating that as a pass is exactly the defect
        # this whole project exists to avoid: an instrument reporting a result
        # it did not deliver. The mutation must fail the way the gate fails --
        # by actually running and naming the instruction class it caught.
        crashed = ("Traceback" in r.stderr) or ("SyntaxError" in r.stderr)
        fails = [l for l in r.stdout.splitlines() if "FAIL:" in l]

        if crashed:
            print("  [FAIL] the census CRASHED instead of gating (syntax/exception "
                  "error). A crash is not a gate firing; this mutation proved "
                  "nothing about the marker. The edit itself is suspect.")
            for l in r.stderr.splitlines()[-3:]:
                print("        %s" % l.strip()[:96])
            return 1
        if r.returncode == 0:
            print("  [FAIL] mutation exit 0 -- the marker is INERT: removing it "
                  "changed nothing, so it is not guarding anything. Strengthen "
                  "the check; do not keep a marker that only looks like a check.")
            return 1
        if not fails:
            print("  [FAIL] exit %d but the census printed no FAIL line, so "
                  "nothing was named as caught. Refusing to accept an exit "
                  "status with no evidence behind it." % r.returncode)
            return 1
        print("  [PASS] mutation exit %d, gate fired and named what it caught"
              % r.returncode)
        for l in fails:
            print("        %s" % l.strip()[:96])
        return 0
    finally:
        write(heal(read()))


if __name__ == "__main__":
    sys.exit(main())
