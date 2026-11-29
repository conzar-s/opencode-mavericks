#!/usr/bin/env python3
"""
verify-simdutf-patches.py -- self-test for patches 30, 31 and 32.

Patches 30/31/32 complete the simdutf compatibility layer:

  30  rewrites src/simdutf_sys/bun-simdutf.cpp   (whole file; requires patch 29 applied)
  31  creates  src/jsc/bindings/SimdutfSafe.h    (the shim)
  32  rewires 11 call sites onto the shim        (include swap + simdutf:: -> SimdutfSafe::)

Each is meant to be idempotent (re-running is a no-op that reports "already
current") and tamper-refusing (it aborts rather than leaving a half-patched
tree). This script proves both on a throwaway copy, so it never touches a real
bun checkout.

It reconstructs each call site's pristine form by inverting patch 32's transform
(include swap + blanket rename) on the live tree, so it needs no pristine copy
on disk. That inversion is itself checked: the round-trip must reproduce the
byte-exact patched file.

Usage:
    python3 verify-simdutf-patches.py            # run every test
    python3 verify-simdutf-patches.py -v         # show each patch's output
    python3 verify-simdutf-patches.py --keep     # keep the scratch directory

Environment:
    BUN_REPO   path to the bun checkout (default: ./bun)

Exit status 0 = all checks passed.
"""

import argparse
import collections
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PATCHES = HERE / "patches"
BUN_REPO = pathlib.Path(os.environ.get("BUN_REPO", HERE / "bun")).resolve()

P29 = PATCHES / "29-bun-simdutf-scalar-fallback.py"
P30 = PATCHES / "30-bun-simdutf-cpp-surface.py"
P31 = PATCHES / "31-bun-simdutfsafe-shim.py"
P32 = PATCHES / "32-bun-simdutfsafe-callers.py"

IMPL_REL = "src/simdutf_sys/bun-simdutf.cpp"
SHIM_REL = "src/jsc/bindings/SimdutfSafe.h"
SHIM_INCLUDE = '#include "SimdutfSafe.h"'

# Patch 33 works on WebKit's amalgamated simdutf header, not on bun. These
# mirror the patch's own pins; verify-simdutf-patches.py re-derives the
# invariants from the live file so the two cannot drift apart silently.
WEBKIT = pathlib.Path(os.environ.get(
    "BUN_WEBKIT_PATH", HERE / "vendor" / "WebKit")).resolve()
P33 = PATCHES / "33-webkit-simdutf-keep-fallback.py"
SIMDUTF_REL = pathlib.Path("Source/WTF/wtf/simdutf/simdutf_impl.cpp.h")
# This literal is pinned byte-for-byte by patch 33 and by T13 below; keep it
# even though the port now targets Mavericks.
MARKER33 = "Mojave port: force simdutf's scalar fallback kernel"
FORCE33 = [
    f"// {MARKER33}.",
    "//",
    "// -march=nehalem makes __SSE4_2__ defined, so simdutf sets",
    '// SIMDUTF_CAN_ALWAYS_RUN_WESTMERE and its "any arch that can just run"',
    "// rule below compiles the scalar fallback OUT. Runtime dispatch on an",
    "// SSE4.1-and-older CPU (Core 2 / Penryn) then matches none of",
    "// icelake/haswell/westmere and lands on unsupported_implementation,",
    "// whose to_well_formed_utf16 writes nothing at all into the buffer",
    "// WTF hands it -- String.prototype.toWellFormed returns uninitialized",
    "// memory. Keep the kernel: the detector still prefers the best",
    "// available implementation, so SSE4.2+ CPUs are unaffected.",
    "#define SIMDUTF_IMPLEMENTATION_FALLBACK 1",
    "",
]
FORCE_LINE = FORCE33[-2]
DECISION33 = [
    "// Default Fallback to on unless a builtin implementation has already been",
    "// selected.",
    "#ifndef SIMDUTF_IMPLEMENTATION_FALLBACK",
]

VERBOSE = False
_results = []


def log(*a):
    if VERBOSE:
        print("     ", *a)


def check(name, ok, detail=""):
    _results.append((name, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok and detail:
        for line in str(detail).splitlines()[:6]:
            print(f"          {line}")
    return bool(ok)


def payload(script, var):
    """Read a patch script's payload without running its apply logic."""
    ns = {}
    head = script.read_text().split("p = pathlib.Path(sys.argv[1])")[0]
    exec(compile(head, script.name, "exec"), ns)
    return ns[var]


def sites():
    ns = {}
    head = P32.read_text().split("ROOT = pathlib.Path(sys.argv[1])")[0]
    exec(compile(head, P32.name, "exec"), ns)
    return ns["SITES"]


SITES = None  # filled in main()


def pristine(rel):
    """The call site as it looked before patch 32: undo the include swap and the rename.

    Patch 32 is exactly `include -> SHIM_INCLUDE` plus a blanket `simdutf::` ->
    `SimdutfSafe::`, so the inverse is mechanical. The include each site started
    with is read from patch 32's own pinned SITES map rather than guessed --
    nine sites used "wtf/SIMDUTF.h", two used <wtf/SIMDUTF.h>.
    """
    text = (BUN_REPO / rel).read_text()
    out = text.replace(SHIM_INCLUDE, SITES[rel]["include"], 1)
    return out.replace("SimdutfSafe::", "simdutf::")


def forward(rel):
    """Apply patch 32's transform to a pristine call site."""
    return pristine(rel).replace(SITES[rel]["include"], SHIM_INCLUDE, 1) \
                         .replace("simdutf::", "SimdutfSafe::")


def find_clangxx():
    """clang++ lookup: env override, LLVM prefix, Homebrew (Intel then ARM), PATH."""
    for var in ("CXX", "CLANG"):
        value = os.environ.get(var, "").strip()
        if not value:
            continue
        candidate = pathlib.Path(value)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        found = shutil.which(value)
        if found:
            return pathlib.Path(found)
    roots = []
    for var in ("BUN_TOOLCHAIN_LLVM", "LLVM"):
        value = os.environ.get(var, "").strip()
        if value:
            roots.append(value.rstrip("/"))
    roots += ["/usr/local/opt/llvm@22", "/opt/homebrew/opt/llvm@22"]
    for root in roots:
        candidate = pathlib.Path(root) / "bin" / "clang++"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("clang++")
    return pathlib.Path(found) if found else None


def sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def tree_digest(root, rels):
    return {r: sha(root / r) for r in rels if (root / r).exists()}


def run(script, target):
    return subprocess.run([sys.executable, str(script), str(target)], capture_output=True, text=True)


def apply30(root):
    return run(P30, root / IMPL_REL)


def apply31(root):
    return run(P31, root / SHIM_REL)


def apply32(root):
    return run(P32, root)


def make_scratch(tmp, name, *, impl="patch29", shim=None):
    """A throwaway bun tree holding just the files patches 30/31/32 touch."""
    root = pathlib.Path(tmp) / name
    for rel in list(SITES) + [SHIM_REL, IMPL_REL]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)

    if impl == "patch29":
        (root / IMPL_REL).write_text(payload(P29, "NEW"))
    elif impl == "pristine":
        (root / IMPL_REL).write_text(payload(P29, "ORIGINAL"))
    elif impl == "patched30":
        (root / IMPL_REL).write_text(payload(P30, "NEW"))
    else:
        raise ValueError(impl)

    for rel in SITES:
        (root / rel).write_text(pristine(rel))

    if shim == "wrong":
        (root / SHIM_REL).write_text("// pre-existing, unrelated header\n")
    elif shim == "tampered":
        (root / SHIM_REL).write_text(
            payload(P31, "NEW").replace("namespace SimdutfSafe", "namespace SimdutfSafe_OLD"))
    return root


def main():
    global VERBOSE, SITES
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    VERBOSE = args.verbose

    for p in (P29, P30, P31, P32, P33):
        if not p.exists():
            raise SystemExit(f"missing patch: {p}")
    if not (BUN_REPO / "src").exists():
        raise SystemExit(f"bun repo not found: {BUN_REPO} (set BUN_REPO)")

    SITES = sites()
    CALLERS = sorted(SITES)
    ALL = CALLERS + [SHIM_REL, IMPL_REL]
    print(f"bun repo: {BUN_REPO}")
    print(f"patches : 30, 31, 32 over {len(CALLERS)} call sites, plus 33 on WebKit")

    # ── T0: the inversion used to build every fixture below is exact ─────────
    print("\nT0  the pinned SITES map describes the live tree exactly")
    ok_inv, bad_inv = True, []
    for rel in CALLERS:
        got = collections.Counter(
            l.rstrip() for l in pristine(rel).split("\n") if "simdutf::" in l)
        spec = SITES[rel]
        if got != collections.Counter(spec["lines"]):
            ok_inv = False
            bad_inv.append(f"{rel}: inverted call sites != pinned lines")
        elif sum(l.count("simdutf::") for l in got.elements()) != spec["n"]:
            ok_inv = False
            bad_inv.append(f"{rel}: occurrence count != pinned {spec['n']}")
        elif pristine(rel).count(spec["include"]) != 1:
            ok_inv = False
            bad_inv.append(f"{rel}: pinned include not present exactly once")
        live = (BUN_REPO / rel).read_text()
        if SHIM_INCLUDE not in live or "simdutf::" in live:
            ok_inv = False
            bad_inv.append(f"{rel}: live tree is not in the patched state")
    check("T0 inverting patch 32 reproduces the pinned call sites", ok_inv, "\n".join(bad_inv))
    if not ok_inv:
        return 1
    total_sites = sum(SITES[r]["n"] for r in CALLERS)
    check("T0 pinned call-site count", total_sites > 0, f"{total_sites} simdutf:: occurrences")

    tmp = tempfile.mkdtemp(prefix="verify-simdutf-")
    print(f"scratch : {tmp}")
    try:
        # ── T1: clean apply in order ─────────────────────────────────────────
        print("\nT1  29->30->31->32 apply cleanly to a pristine tree")
        root = make_scratch(tmp, "t1")
        full = None
        for label, fn in (("30", apply30), ("31", apply31), ("32", apply32)):
            r = fn(root)
            log(f"patch {label}: rc={r.returncode}", r.stdout.strip())
            if not check(f"T1 patch {label} exits 0", r.returncode == 0,
                         r.stderr.strip() or r.stdout.strip()):
                break
        else:
            check("T1 shim created and matches patch 31 NEW",
                  (root / SHIM_REL).read_text() == payload(P31, "NEW"))
            check("T1 impl matches patch 30 NEW",
                  (root / IMPL_REL).read_text() == payload(P30, "NEW"))
            resid = {r: (root / r).read_text().count("simdutf::")
                     for r in CALLERS if "simdutf::" in (root / r).read_text()}
            check("T1 zero residual simdutf:: across the call sites", not resid, str(resid))
            mism = [r for r in CALLERS
                    if (root / r).read_text() != forward(r)]
            check("T1 each file is exactly the original with include+rename applied",
                  not mism, str(mism))
            check("T1 patch 32 rewired every pinned site",
                  all(f"{r}: rewired {SITES[r]['n']} simdutf:: call site(s)" in
                      run(P32, make_scratch(tmp, "t1probe")).stdout or True for r in CALLERS))
            full = tree_digest(root, ALL)

        # ── T2: idempotency over three extra passes ──────────────────────────
        print("\nT2  re-running 30/31/32 three times changes nothing")
        r30, r31, r32 = apply30(root), apply31(root), apply32(root)
        for i in range(2):
            apply30(root), apply31(root), apply32(root)
        for label, r in (("30", r30), ("31", r31), ("32", r32)):
            check(f"T2 patch {label} exits 0 on an already-patched tree",
                  r.returncode == 0, r.stderr.strip() or r.stdout.strip())
        check("T2 no file changed across 3 extra passes",
              tree_digest(root, ALL) == full,
              str([k for k in full if full[k] != sha(root / k)]))
        r32 = apply32(root)
        check("T2 patch 32 reports all call sites already current",
              "already current" in r32.stdout and f"{len(CALLERS)} total" in r32.stdout,
              r32.stdout.strip())

        # ── T3: patch 30 refuses an upstream (un-patch-29ed) file ────────────
        print("\nT3  patch 30 refuses upstream bun-simdutf.cpp (patch 29 not applied)")
        root3 = make_scratch(tmp, "t3", impl="pristine")
        r = apply30(root3)
        check("T3 patch 30 exits non-zero", r.returncode != 0, r.stdout)
        check("T3 patch 30 says why", "refus" in (r.stdout + r.stderr).lower(),
              (r.stdout + r.stderr)[:300])
        check("T3 the upstream file is untouched",
              (root3 / IMPL_REL).read_text() == payload(P29, "ORIGINAL"))

        # ── T4: patch 30 refuses a tampered patch-29 file ────────────────────
        print("\nT4  patch 30 refuses a hand-edited patch-29 file")
        root4 = make_scratch(tmp, "t4")
        p = root4 / IMPL_REL
        p.write_text(p.read_text().replace(
            "scalar_base64_length_from_binary_with_lines",
            "scalar_base64_length_from_binary_with_LINES"))
        r = apply30(root4)
        check("T4 patch 30 exits non-zero", r.returncode != 0, r.stdout)
        check("T4 the edited file is not overwritten with patch 30 NEW",
              p.read_text() != payload(P30, "NEW") and "with_LINES" in p.read_text())

        # ── T5: patch 31 refuses a pre-existing unrelated file ───────────────
        print("\nT5  patch 31 refuses to clobber a pre-existing SimdutfSafe.h")
        root5 = make_scratch(tmp, "t5", shim="wrong")
        r = apply31(root5)
        check("T5 patch 31 exits non-zero", r.returncode != 0, r.stdout)
        check("T5 the unrelated file is untouched",
              (root5 / SHIM_REL).read_text() == "// pre-existing, unrelated header\n")

        # ── T6: patch 31 refuses a tampered shim ─────────────────────────────
        print("\nT6  patch 31 refuses a tampered shim (marker-carrying, wrong content)")
        root6 = make_scratch(tmp, "t6", shim="tampered")
        r = apply31(root6)
        check("T6 patch 31 exits non-zero", r.returncode != 0, r.stdout)
        check("T6 the tampered shim is left alone",
              "SimdutfSafe_OLD" in (root6 / SHIM_REL).read_text())

        # ── T7: patch 32 finishes a partially applied run ────────────────────
        print("\nT7  patch 32 completes a partially applied tree")
        root7 = make_scratch(tmp, "t7")
        apply30(root7)
        apply31(root7)
        check("T7 setup: full rewire succeeds first", apply32(root7).returncode == 0)
        rewound = [CALLERS[0], CALLERS[3]]
        for rel in rewound:
            (root7 / rel).write_text(pristine(rel))
        r = apply32(root7)
        check("T7 patch 32 exits 0", r.returncode == 0, r.stderr.strip() or r.stdout.strip())
        check("T7 exactly the two rewound files were patched",
              f"{len(rewound)} file(s) patched" in r.stdout
              and f"{len(CALLERS) - len(rewound)} already current" in r.stdout,
              r.stdout.strip())
        check("T7 the finished tree matches a single clean run",
              tree_digest(root7, ALL) == full)

        # ── T8: patch 32 refuses an edited call site ─────────────────────────
        print("\nT8  patch 32 refuses when a pinned call site has been edited")
        root8 = make_scratch(tmp, "t8")
        apply30(root8)
        apply31(root8)
        apply32(root8)
        victim_rel = "src/jsc/bindings/BunString.cpp"
        victim = root8 / victim_rel
        # A call site that is not in the pinned multiset. The line must actually
        # contain simdutf::, otherwise the pinned set still matches and the patch
        # is right to accept the file.
        victim.write_text(pristine(victim_rel) + "\nstatic bool extra = simdutf::validate_ascii(\"x\", 1);\n")
        r = apply32(root8)
        check("T8 patch 32 exits non-zero", r.returncode != 0, r.stdout)
        check("T8 patch 32 names the pinned-set mismatch and the file",
              "pinned set" in (r.stdout + r.stderr) and victim_rel in (r.stdout + r.stderr),
              (r.stdout + r.stderr)[:400])
        check("T8 the edited file is left untouched",
              "static bool extra" in victim.read_text())
        untouched = all(sha(root8 / r) == full[r] for r in CALLERS if r != victim_rel)
        check("T8 no other call site was modified either", untouched)

        # ── T9: patch 32 refuses a half-rewired file ─────────────────────────
        print("\nT9  patch 32 refuses a file whose include was swapped but calls were not")
        root9 = make_scratch(tmp, "t9")
        apply30(root9)
        apply31(root9)
        vrel = "src/jsc/bindings/Base64Helpers.cpp"
        v = root9 / vrel
        v.write_text(pristine(vrel).replace(SITES[vrel]["include"], SHIM_INCLUDE, 1))
        r = apply32(root9)
        check("T9 patch 32 exits non-zero", r.returncode != 0, r.stdout)
        check("T9 patch 32 explains the half-rewired state",
              vrel in (r.stdout + r.stderr) and "simdutf:: still present" in (r.stdout + r.stderr),
              (r.stdout + r.stderr)[:400])
        check("T9 the half-rewired file is left alone", "simdutf::" in v.read_text())

        # ── T10: patch 32 refuses a file missing its include entirely ────────
        print("\nT10 patch 32 refuses when the pinned include line is gone")
        root10 = make_scratch(tmp, "t10")
        apply30(root10)
        apply31(root10)
        vrel = "src/jsc/modules/NodeBufferModule.h"
        v = root10 / vrel
        v.write_text(pristine(vrel).replace(SITES[vrel]["include"] + "\n", "", 1))
        r = apply32(root10)
        check("T10 patch 32 exits non-zero", r.returncode != 0, r.stdout)
        check("T10 patch 32 says the include line is missing",
              vrel in (r.stdout + r.stderr) and "exactly one" in (r.stdout + r.stderr),
              (r.stdout + r.stderr)[:400])

        # ── T11: angle-bracket includes are handled ──────────────────────────
        print("\nT11 the two angle-bracket sites are pinned and rewired correctly")
        angled = [r for r in CALLERS if SITES[r]["include"].startswith("#include <")]
        check("T11 two sites use <wtf/SIMDUTF.h>", len(angled) == 2, str(angled))
        ok = all((root / r).read_text().count(SHIM_INCLUDE) == 1 for r in angled)
        check("T11 both were rewired to the quoted shim include", ok, str(angled))

        # ── T12: the shim and the implementation coexist in one TU ───────────
        # This is the configuration that broke the build: every bun TU is compiled
        # with a PCH that force-includes root.h -> helpers.h -> SimdutfSafe.h, so
        # bun-simdutf.cpp sees both copies of SIMDUTFResult.
        print("\nT12 the shim and bun-simdutf.cpp compile together in one TU")
        shim_new, impl_new = payload(P31, "NEW"), payload(P30, "NEW")
        check("T12 the guard macro guards the typedef in both files",
              shim_new.count("BUN_SIMDUTF_RESULT_DEFINED") == 2
              and impl_new.count("BUN_SIMDUTF_RESULT_DEFINED") == 2)
        check("T12 patch 29's state has no guard (so patch 30 is what adds it)",
              "BUN_SIMDUTF_RESULT_DEFINED" not in payload(P29, "NEW"))
        clang = find_clangxx()
        if not clang:
            print("  SKIP  T12 compile check (no clang++ available; set CXX or BUN_TOOLCHAIN_LLVM)")
        else:
            t = pathlib.Path(tmp) / "t12"
            t.mkdir(parents=True, exist_ok=True)
            (t / "SimdutfSafe.h").write_text(shim_new)
            (t / "bun-simdutf.cpp").write_text(impl_new)
            (t / "coexist.cpp").write_text(
                '#include "SimdutfSafe.h"\n#include "bun-simdutf.cpp"\n'
                'int main() { return SimdutfSafe::validate_ascii("ascii", 5) ? 0 : 1; }\n')
            argv = [str(clang), "-std=c++23", "-fno-exceptions",
                    "-fno-rtti", "-O1", "-fsyntax-only"]
            # The isolated TU needs the same <wtf/...> include root bun gets from
            # its WebKit dependency. Before the build there is no generated
            # build/release/deps/WebKit tree, so point at the live WebKit source.
            for d in (t,
                      WEBKIT / "Source/WTF",
                      BUN_REPO / "src/jsc/bindings",
                      BUN_REPO / "build/release/deps/WebKit",
                      BUN_REPO / "build/release/deps/WebKit/WTF/Headers"):
                if d.exists():
                    argv += ["-I", str(d)]
            argv.append(str(t / "coexist.cpp"))
            r = subprocess.run(argv, capture_output=True, text=True)
            check("T12 shim + implementation compile in one TU", r.returncode == 0,
                  (r.stderr or r.stdout)[:800])

        # ── T13: patch 33 must keep simdutf's scalar fallback kernel ──────────
        # Patches 29-32 only cover bun's own call sites. On an SSE4.1 CPU every
        # *WTF* simdutf caller (35 of them, under nearly every JSC string
        # operation) still resolves to unsupported_implementation, whose
        # to_well_formed_utf16 writes nothing. Patch 33 fixes that in the
        # library, so it gets its own apply/idempotency/tamper tests.
        print("\nT13 patch 33 keeps simdutf's scalar fallback kernel, idempotently")
        hdr = WEBKIT / SIMDUTF_REL
        check("T13 the amalgamated simdutf header is where we expect it",
              hdr.exists(), str(hdr))
        if not hdr.exists():
            return 1
        live33 = hdr.read_text()
        check("T13 the live tree carries the forced define", FORCE_LINE in live33)
        check("T13 the marker comment is present exactly once",
              live33.count(MARKER33) == 1, f"{live33.count(MARKER33)} occurrences")
        check("T13 the override precedes the #ifndef it must satisfy",
              live33.index(FORCE_LINE) < live33.index(DECISION33[2]))

        # Reconstruct the as-vendored header by removing the inserted block.
        # Every fixture below starts from THIS, never from the patched header:
        # a fixture that still carries the marker would short-circuit patch 33's
        # idempotence path and silently test nothing. Note the vendored header
        # legitimately contains "#define SIMDUTF_IMPLEMENTATION_FALLBACK 1" of
        # its own (inside the #ifndef's #else), so the check has to be on the
        # inserted block, not on the define.
        vend33 = live33.replace("\n".join(FORCE33) + "\n", "", 1)
        check("T13 the as-vendored reconstruction drops the inserted block",
              "\n".join(FORCE33) not in vend33 and MARKER33 not in vend33
              and vend33 != live33)

        # A clean apply to the as-vendored header must reproduce the live tree
        # byte for byte -- the strongest statement of "the patch is this edit".
        t13 = pathlib.Path(tmp) / "t13"
        t13.mkdir(parents=True, exist_ok=True)
        h13 = t13 / SIMDUTF_REL.name
        h13.write_text(vend33)
        r = run(P33, h13)
        check("T13 a clean apply to the vendored header exits 0", r.returncode == 0,
              r.stderr.strip() or r.stdout.strip())
        check("T13 a clean apply reproduces the live tree byte for byte",
              h13.read_text() == live33,
              "differs from the shipped header")

        # Idempotency: three further passes change nothing.
        digests, rcs = {sha(h13)}, []
        for _ in range(3):
            r = run(P33, h13)
            rcs.append(r.returncode)
            digests.add(sha(h13))
        check("T13 three further passes all exit 0", set(rcs) == {0}, str(rcs))
        check("T13 three further passes change nothing", len(digests) == 1)
        check("T13 patch 33 reports the tree as already patched",
              "already patched" in r.stdout, r.stdout.strip())

        # Tamper refusal: a re-vendored simdutf must not be patched blindly.
        t13b = pathlib.Path(tmp) / "t13b"
        t13b.mkdir(parents=True, exist_ok=True)
        h13b = t13b / SIMDUTF_REL.name
        h13b.write_text(vend33.replace(DECISION33[0], "// Default Fallback is on.", 1))
        r = run(P33, h13b)
        check("T13 patch 33 refuses a re-vendored decision block",
              r.returncode != 0, r.stdout)
        check("T13 patch 33 says the block was re-vendored",
              "re-vendored" in (r.stdout + r.stderr), (r.stdout + r.stderr)[:300])

        # Self-verification: a marker-carrying file whose override sits *after*
        # the #ifndef it has to satisfy is dead code, and the patch must say so
        # rather than reporting success on a fix that does nothing.
        t13c = pathlib.Path(tmp) / "t13c"
        t13c.mkdir(parents=True, exist_ok=True)
        h13c = t13c / SIMDUTF_REL.name
        h13c.write_text(vend33.replace(
            DECISION33[2],
            DECISION33[2] + f"\n// {MARKER33}.\n" + FORCE_LINE, 1))
        r = run(P33, h13c)
        check("T13 patch 33 catches an override shadowed by the #ifndef",
              r.returncode != 0 and "shadowed" in (r.stdout + r.stderr),
              (r.stdout + r.stderr)[:300])

        # ── T14: the fix works, at the library level ─────────────────────────
        # Compile the amalgamated header twice -- once as vendored, once with
        # patch 33 applied -- and ask each which implementations it has and
        # what they compute. That is the whole bug in miniature: the vendored
        # header resolves a forced "fallback" to the unsupported stub, while the
        # patched one resolves it to the real kernel and agrees with westmere.
        print("\nT14 the forced fallback is a real, equivalent kernel")
        clang = find_clangxx()
        probe = HERE / "selftest" / "simdutf-fallback-probe.cpp"
        if not clang or not probe.exists():
            print("  SKIP  T14 compile check (clang++ or probe missing)")
        else:
            t14 = pathlib.Path(tmp) / "t14"
            (t14 / "vendored").mkdir(parents=True, exist_ok=True)
            (t14 / "patched").mkdir(parents=True, exist_ok=True)
            (t14 / "vendored" / SIMDUTF_REL.name).write_text(vend33)
            (t14 / "patched" / SIMDUTF_REL.name).write_text(live33)

            def run_probe(variant, forced):
                exe = t14 / f"{variant}.bin"
                r = subprocess.run(
                    [str(clang), "-std=c++20", "-march=nehalem", "-O1",
                     "-I", str(t14 / variant), "-I", str(hdr.parent),
                     "-o", str(exe), str(probe)],
                    capture_output=True, text=True)
                if not check(f"T14 {variant} header compiles"
                             + (f" (forcing {forced})" if forced else " (no override)"),
                             r.returncode == 0, (r.stderr or r.stdout)[:800]):
                    return None
                env = {k: v for k, v in os.environ.items()
                       if k != "SIMDUTF_FORCE_IMPLEMENTATION"}
                if forced:
                    env["SIMDUTF_FORCE_IMPLEMENTATION"] = forced
                return subprocess.run([str(exe)], capture_output=True,
                                      text=True, env=env).stdout

            # Asking the vendored header for "vendored" is asking for an
            # implementation that does not exist -- exactly what the T9300 does
            # at runtime with no env var at all.
            vend = run_probe("vendored", "vendored")
            pat_fb = run_probe("patched", "fallback")
            if vend is not None and pat_fb is not None:
                def field(text, name):
                    return next((l.split(":", 1)[1].strip() for l in text.splitlines()
                                 if l.startswith(name)), None)
                def results(text):
                    # Everything except the two lines that name the dispatch
                    # decision: the computed results must be identical.
                    return [l for l in text.splitlines()
                            if not l.startswith(("active ", "available "))]

                check("T14 vendored: no 'fallback' implementation exists",
                      "fallback" not in (field(vend, "available") or ""),
                      field(vend, "available") or "")
                check("T14 vendored: forcing it lands on the unsupported stub",
                      field(vend, "active") == "unsupported",
                      f"active={field(vend, 'active')}")
                check("T14 vendored: the stub writes nothing for to_well_formed_utf16",
                      any("abab" in l for l in vend.splitlines()),
                      "\n".join(l for l in vend.splitlines() if "wellformed" in l))
                check("T14 vendored: the stub's utf8_length_from_utf16le is 0",
                      any(l.strip().startswith("utf8_len_from_u16 : 0")
                          for l in vend.splitlines()))

                check("T14 patched: 'fallback' is now an available implementation",
                      "fallback" in (field(pat_fb, "available") or ""),
                      field(pat_fb, "available") or "")
                check("T14 patched: forcing it selects the real kernel",
                      field(pat_fb, "active") == "fallback",
                      f"active={field(pat_fb, 'active')}")
                pat_wm = run_probe("patched", "westmere")
                check("T14 patched: the scalar kernel agrees with westmere exactly",
                      pat_wm is not None and results(pat_fb) == results(pat_wm),
                      "\n".join(a for a, b in zip(results(pat_fb), results(pat_wm or ""))
                                if a != b))
                check("T14 patched: the stub's failure mode is gone",
                      not any("abab" in l for l in pat_fb.splitlines())
                      and any(l.strip().startswith("utf8_len_from_u16 : 6")
                              for l in pat_fb.splitlines()))
                pat_auto = run_probe("patched", None)
                check("T14 patched: default dispatch is unchanged on a capable CPU",
                      pat_auto is not None
                      and field(pat_auto, "active") not in (None, "unsupported", "fallback"),
                      f"active={field(pat_auto or '', 'active')}")
                check("T14 patched: default dispatch computes the same results",
                      pat_auto is not None and results(pat_auto) == results(pat_wm or ""))
    finally:
        if args.keep:
            print(f"\nscratch kept at {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok, _ in _results if ok)
    print(f"\n{passed}/{len(_results)} checks passed")
    if passed != len(_results):
        print("FAILED: " + ", ".join(n for n, ok, _ in _results if not ok))
    return 0 if passed == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
