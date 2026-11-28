#!/usr/bin/env python3
"""
38-bun-march-floor-penryn.py — drop the x64 ISA floor from Nehalem to Penryn.
This is the Mavericks/Penryn port: Mac OS X 10.9 on a Penryn T9300.

THE PROBLEM
===========
Once patches 34/35/36 fixed the `minos` load commands and patch 37 gated fff
behind a runtime AVX-512 probe, the T9300 still died on the first HTTP request:

    Process:   opencode
    OS Version: Mac OS X 10.14.6 (18G103)
    Crashed Thread: 11  HTTP Client
    Exception Type:  EXC_BAD_INSTRUCTION (SIGILL)

The target CPU is a Penryn: SSE, SSE2, SSE3, SSSE3, SSE4.1, EM64T. It does NOT
have SSE4.2, and it never has.

The floor was set here, in flags.ts, for every one of the 1643 translation units:

    {
      flag: "-march=nehalem",
      when: c => c.x64,
      desc: "x64: Nehalem (2008) — no AVX, broadest compatibility",
    },

`-march=nehalem` was chosen to satisfy "no AVX", and it does satisfy that —
Nehalem predates AVX by two years. The port's own header states the real
requirement (build-bisect-kit.sh, line 5): "a pre-SSE4.2, no-AVX CPU". But
Nehalem is the FIRST microarchitecture with SSE4.2, so the flag silently set the
floor two generations above the target while appearing to do the right thing.

Bun's two HTTP parsers gate their vectorised search on a *compile-time* macro
with no runtime CPU check whatsoever:

    src/jsc/bindings/node/http/llhttp/llhttp.c:5        #ifdef __SSE4_2__
    vendor/picohttpparser/picohttpparser.c:30           #ifdef __SSE4_2__

`__SSE4_2__` is defined by `-march=nehalem`, so clang compiled `_mm_cmpestri`
straight into both, and the 16-byte-at-a-time HTTP header scan executed a
SSE4.2 instruction on a CPU that has none. Hence the thread name.

THE FAULTING INSTRUCTION, TRACED
================================
    image base (crash report "Binary Images")  0x10c46b000
    fault address                               0x10CA9EEA2
    offset into image                           0x633EA2
    link-time vmaddr                            0x100633EA2

    100633ea2: 66 0f 3a 61 07 04   pcmpestri $0x4, (%rdi), %xmm0
    100633ea8: 83 f9 10            cmpl    $0x10, %ecx
    100633eab: 75 41               jne     0x100633eee
    100633ead: 48 83 c7 10         addq    $0x10, %rdi
    100633eb5: 75 eb               jne     0x100633ea2

`pcmpestri` is SSE4.2. Attributing the 6 such instructions via the symbol table
in build/release/bun-profile (whose bytes are identical to the shipped binary at
the same offsets, which is also what proves the target ran this build):

    0x10062f2ab  _llhttp__internal__run
    0x10062f2ba  _llhttp__internal__run
    0x1006306bb  _llhttp__internal__run
    0x100633ea2  _phr_parse_response
    0x100634066  _parse_headers
    0x1006340ff  _parse_headers

WHAT THIS IS *NOT*
==================
It is not AVX and not AVX-512, so patch 37 (fff) and patch 33 (simdutf) were
never involved. A census of the shipped binary over every instruction class
above SSE4.1, each attributed to its owning symbol:

    SSE4.2                    6   <- llhttp + picohttpparser, unguarded
    POPCNT/BMI/ADX/RDRAND     0
    AES-NI                  861   <- BoringSSL _aes_hw_*, *_vaes_avx2/512
    SHA-NI                  108   <- BoringSSL *_hw*
    AVX/AVX2             19,268   <- *_avx2, N_AVX2, simdutf::haswell
    AVX 128-bit VEX       13,187   <- *_avx, N_AVX3_DL
    AVX-512 (EVEX)        11,901   <- N_AVX3*, simdutf::icelake

Every one of those larger classes lives inside a runtime-dispatched variant. The
6 SSE4.2 instructions are the entire unguarded surface, and this patch removes
them. (`-march=penryn` does NOT remove the dispatched AVX-512 code: a Highway TU
compiled at either floor yields byte-for-byte the same zmm=270 / ymm=300, because
those variants come from per-function `target` attributes, not from -march.)

THE FIX
=======
`-march=nehalem` -> `-march=penryn`. Penryn is exactly the target CPU: SSE4.1,
no SSE4.2, no POPCNT, no AES, no AVX. It is also a safe direction — penryn-built
code runs on anything later. Rust picks it up too, since rust.ts derives
`-Ctarget-cpu` from this same record.

The precompiled header is pinned to the target CPU (clang refuses a PCH built
for 'nehalem' when the TU says 'penryn'), and its edge carries its own copy of
`-march`, so this patch removes any existing PCH rather than relying on ninja
having noticed the command change. Ninja would have rebuilt it anyway; deleting
a cache file is cheaper than discovering that wrong at hour two of a build.

SELF-VERIFICATION
=================
The edit is checked by recompiling the two real parsers at the floor this patch
just set, and asserting zero SSE4.2-class instructions. That assertion is only
meaningful if the instrument can see the thing it is looking for, so the same
file is also compiled at `-march=nehalem` and MUST come back non-zero. If the
positive control is empty the patch fails loudly: a census that finds nothing
because it is broken must never be reported as a pass.

Idempotent; refuses to continue if any `-march` in flags.ts remains at Nehalem
or above.
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

# x86 microarchitectures, oldest to newest, as clang spells -march. The floor
# must not exceed the target CPU, which is a Penryn.
ISA_ORDER = [
    "i386", "i486", "i586", "i686", "pentium", "pentium2", "pentium3", "pentium4",
    "prescott", "nocona", "core2", "penryn", "nehalem", "westmere", "sandybridge",
    "ivybridge", "haswell", "broadwell", "skylake", "skylake-avx512",
]
TARGET_FLOOR = "penryn"

# The record's human-readable description. It is the line a reader trusts to
# describe what the build does, and it is what said "Nehalem (2008) -- no AVX"
# while the floor was two generations too high. A stale desc is not cosmetic:
# it is the sentence that made -march=nehalem look like it satisfied the
# requirement. Fixed unconditionally, so re-running after a hand edit repairs it.
DESC_OLD = 'desc: "x64: Nehalem (2008) — no AVX, broadest compatibility",'
DESC_NEW = ('desc: "x64: Penryn (2008) — SSE4.1 and NO SSE4.2. The Mavericks/Penryn port"\n'
            '    //     " targets a Penryn; no SSE4.2 also rules out AVX.",')

# Every instruction set a Penryn cannot execute. BMI/ADX/RDRAND/AES/SHA are
# included because they are the same class of defect: a floor that is too high
# lets the compiler pick an instruction the CPU has no decoder for.
FORBIDDEN_ISA_GATE = re.compile(
    r"\bpcmpest(?:ri|rm)\b|\bpcmpist(?:ri|rm)\b|\bcrc32[bwlq]?\b|\bmovbe\b|"
    r"\bpopcnt\b|\b(?:[vp]?mulx|andn|bextr|bzhi|pext|pdep|sarx|shlx|shrx|rorx)\b|"
    r"\badcx\b|\badox\b|\brdrand\b|\brdseed\b|"
    r"\b(?:vaesenc|vaesenclast|vaesdec|vaesdeclast|aesenc|aesenclast|aesdec|"
    r"aesdeclast|aesimc|aeskeygenassist)\b|"
    r"\b(?:sha1rnds4|sha256rnds2|sha1msg1|sha1msg2|sha256msg1|sha256msg2|"
    r"vsha1rnds4|vsha256rnds2)\b"
)


def die(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def find_tool(tool):
    """Locate an LLVM tool without assuming an Intel Homebrew layout.

    Search order: BUN_TOOLCHAIN_LLVM, LLVM, Intel Homebrew, Apple Silicon
    Homebrew, then PATH. An env value may be a toolchain directory (tried
    with both bin/<tool> and <tool>) or a direct path to the executable.
    Nothing is trusted unless it exists and is executable; callers still die
    loudly if a tool cannot be found, so the compile check is never skipped.
    """
    candidates = []
    for name in ("BUN_TOOLCHAIN_LLVM", "LLVM"):
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        if os.path.isdir(raw):
            candidates.extend((os.path.join(raw, "bin", tool), os.path.join(raw, tool)))
        else:
            candidates.append(raw)
    candidates.extend((
        "/usr/local/opt/llvm@22/bin/" + tool,      # Intel Homebrew
        "/opt/homebrew/opt/llvm@22/bin/" + tool,   # Apple Silicon Homebrew
        tool,                                       # PATH
    ))
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        w = shutil.which(c) if c else None
        if w:
            return w
    return None


def read_floor(src):
    """The -march this build will actually use for x64, or None."""
    m = re.findall(r'flag:\s*"(-march=[^"]+)"', src)
    x64 = re.findall(r'flag:\s*"(-march=[^"]+)"[\s\S]{0,120}?c\.x64', src)
    if x64:
        return x64[0].split("=", 1)[1]
    if m:
        return m[0].split("=", 1)[1]
    return None


def sse42_count(objdump, obj):
    d = subprocess.run([objdump, "-d", obj], capture_output=True, text=True).stdout
    if not d.strip():
        die("objdump produced no output for %s — the census is blind, not clean" % obj)
    return len(FORBIDDEN_ISA_GATE.findall(d)), len(re.findall(r"^\s*[0-9a-f]+:", d, re.M))


def main():
    if len(sys.argv) < 2:
        die("usage: 38-bun-march-floor-penryn.py <path to bun/scripts/build/flags.ts>")
    flags = pathlib.Path(sys.argv[1])
    if not flags.is_file():
        die("flags.ts not found at %s" % flags)
    repo = flags.resolve().parents[2]          # .../bun/scripts/build/flags.ts
    src = flags.read_text()

    # ── edit ──────────────────────────────────────────────────────────────────
    if '"-march=penryn"' in src:
        sys.stdout.write("flags.ts: already patched (-march=penryn) — OK\n")
    else:
        ANCHOR = 'flag: "-march=nehalem",\n    when: c => c.x64,\n'
        if src.count(ANCHOR) != 1:
            die("expected exactly one x64 -march record; found %d" % src.count(ANCHOR))
        REPLACEMENT = (
            'flag: "-march=penryn",\n'
            '    when: c => c.x64,\n'
            '    // Mavericks/Penryn port (target: a Penryn, i.e. SSE4.1 and NO SSE4.2).\n'
            '    // This used to be nehalem, which was chosen to keep AVX out — and it\n'
            '    // did keep AVX out, while silently setting the floor two generations\n'
            '    // above the CPU. Nehalem is the first uarch with SSE4.2, so __SSE4_2__\n'
            '    // got defined and llhttp.c / picohttpparser.c compiled _mm_cmpestri\n'
            '    // into their HTTP header scan behind a #ifdef with no runtime CPU\n'
            '    // check. On the target that is a SIGILL on the first HTTP request.\n'
            '    // Penryn is exactly the target ISA. It is also the safe direction:\n'
            '    // penryn-built code runs on anything later. See patches/38 docstring.\n'
        )
        src = src.replace(ANCHOR, REPLACEMENT)
        flags.write_text(src)
        sys.stdout.write("flags.ts: patched (-march=nehalem -> -march=penryn)\n")

    # ── text invariants ──────────────────────────────────────────────────────
    if DESC_OLD in src:
        src = src.replace(DESC_OLD, DESC_NEW)
        flags.write_text(src)
        sys.stdout.write("flags.ts: desc still advertised Nehalem; corrected\n")
    if DESC_OLD in src:
        die("the -march record's description still says Nehalem -- it is the sentence that "
            "made the too-high floor look compliant, and leaving it invites the next reader "
            "to trust it")
    floor = read_floor(src)
    if floor is None:
        die("no -march record found in flags.ts after patching")
    if floor not in ISA_ORDER:
        die("unrecognised -march value %r; refusing to guess the ISA order" % floor)
    if ISA_ORDER.index(floor) > ISA_ORDER.index(TARGET_FLOOR):
        die("-march=%s is newer than the target CPU (-march=%s required)" % (floor, TARGET_FLOOR))
    others = set(re.findall(r"-march=([A-Za-z0-9._+-]+)", src)) - {floor}
    strays = [o for o in others if o in ISA_ORDER
              and ISA_ORDER.index(o) > ISA_ORDER.index(TARGET_FLOOR)]
    if strays:
        die("flags.ts still contains an x86 -march above the floor: %s" % strays)
    sys.stdout.write("flags.ts: x64 -march=%s (target floor %s) — OK\n" % (floor, TARGET_FLOOR))

    # ── the precompiled header is pinned to the target CPU ───────────────────
    pch = repo / "build" / "release" / "pch" / "root-pch.h.hxx.pch"
    if pch.is_file():
        try:
            pch.unlink()
            sys.stdout.write("pch: removed stale %s (pinned to the old -march)\n" % pch)
        except OSError as e:
            die("could not remove stale PCH %s: %s\n"
                "  clang refuses a PCH built for a different target CPU, so the build "
                "would fail part-way in. Remove it by hand and re-run." % (pch, e))

    # ── recompile the real parsers at the new floor ──────────────────────────
    clang = find_tool("clang")
    objdump = find_tool("llvm-objdump")
    if not clang:
        die("no clang found; the compile check did not run, and a check that did not "
            "run is not a pass")
    if not objdump:
        die("no llvm-objdump found; the compile check did not run, and a check that "
            "did not run is not a pass")

    sdk = None
    cc_json = repo / "build" / "release" / "compile_commands.json"
    if cc_json.is_file():
        try:
            import json
            for e in json.loads(cc_json.read_text()):
                c = e.get("command") or " ".join(e.get("arguments", []))
                mm = re.search(r"-isysroot\s+(\S+)", c)
                if mm and os.path.isdir(mm.group(1)):
                    sdk = mm.group(1)
                    break
        except Exception:
            sdk = None
    if sdk is None:
        sdk = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True,
                             text=True).stdout.strip() or None
    if sdk is None:
        die("no usable SDK found; the compile check did not run")

    srcs = [repo / "vendor" / "picohttpparser" / "picohttpparser.c",
            repo / "src" / "jsc" / "bindings" / "node" / "http" / "llhttp" / "llhttp.c"]
    srcs = [s for s in srcs if s.is_file()]
    if not srcs:
        die("neither parser source found under %s" % repo)

    tmp = tempfile.mkdtemp(prefix="mojave-floor-")
    try:
        def compile_with(march, src, tag):
            obj = os.path.join(tmp, "%s-%s.o" % (src.stem, tag))
            cmd = [clang, "-march=" + march, "-mmacosx-version-min=10.9",
                   "-isysroot", sdk, "-DNDEBUG", "-O3", "-std=gnu17", "-c",
                   str(src), "-o", obj]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                die("compiling %s with -march=%s failed:\n%s" % (src.name, march, r.stderr[-2000:]))
            n, total = sse42_count(objdump, obj)
            return n, total

        # positive control: the OLD floor must show the defect, or the census is blind
        pos, postot = compile_with("nehalem", srcs[0], "nehalem")
        if pos == 0:
            die("POSITIVE CONTROL FAILED: %s compiled at -march=nehalem produced no "
                "SSE4.2-class instruction. The census cannot detect the defect it is "
                "supposed to detect, so its clean verdict on -march=%s would be "
                "meaningless. Refusing to claim a pass." % (srcs[0].name, floor))
        sys.stdout.write("control: %s at -march=nehalem -> %d forbidden-ISA "
                         "instructions (census is live)\n" % (srcs[0].name, pos))

        # the actual gate
        for s in srcs:
            n, total = compile_with(floor, s, floor)
            if n != 0:
                die("%s still emits %d instruction(s) a Penryn cannot execute at "
                    "-march=%s. The floor is still too high." % (s.name, n, floor))
            sys.stdout.write("OK: %s at -march=%s -> 0 forbidden-ISA of %d instructions\n"
                             % (s.name, floor, total))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    sys.stdout.write("flags.ts: -march=%s verified against %d parser source(s)\n"
                     % (floor, len(srcs)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
