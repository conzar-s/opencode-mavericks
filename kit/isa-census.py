#!/usr/bin/env python3
"""
isa-census.py — census a Mach-O for instructions a Penryn cannot execute.

WHY THIS EXISTS
===============
The port's target CPU is a Penryn: SSE, SSE2, SSE3, SSSE3, SSE4.1, EM64T. No
SSE4.2, no POPCNT, no AES-NI, no PCLMULQDQ, no AVX, no BMI, no ADX, no RDRAND.

The build set `-march=nehalem` — chosen to keep AVX out, which it did, while
silently setting the floor *two generations too high*, because Nehalem is the
first uarch with SSE4.2. llhttp.c and picohttpparser.c gate their vectorised
HTTP header scan on `#ifdef __SSE4_2__`, a compile-time check with no runtime
CPU dispatch, so the target SIGILLed on its first HTTP request. The floor was
never compared against the target CPU; it was only checked for the one
property it was chosen for ("no AVX"), which it satisfied.

The AVX check that did exist could not have caught this, for two independent
reasons, both of which are worth keeping in mind:

  * it skipped the main executable entirely, on the grounds that the main
    executable's "instruction set" was checked elsewhere. It was not.
  * SSE4.2 is not AVX. A scan for `v`-prefixed mnemonics cannot see it.

So this tool scans for the whole class, not one member of it.

WHAT IT ASSUMES, AND WHY THAT IS HONEST
=======================================
A binary legitimately contains code the target cannot execute — that is what
runtime dispatch is for. BoringSSL ships `*_avx2` / `*_hw` variants selected via
OPENSSL_ia32cap; Highway ships `N_AVX2` / `N_AVX3*` variants selected via
HWY_DYNAMIC_DISPATCH. None of that is reachable on a Penryn, by construction.

The tool therefore classifies every hit by the symbol that owns it, using the
naming convention those libraries use for dispatched variants, and fails only
on a hit that is NOT so marked — that is an unguarded path, and it is a bug.

This is an assumption, so it is printed: every hit, its owning symbol, and the
verdict appear in the output, for a human to audit. A gate whose reasoning is
visible can be corrected; one that silently trusts a list cannot.

Note that attribution needs symbols. A stripped binary cannot be classified, and
the tool says so rather than reporting a count as if it were a verdict. For a
class whose count is zero, attribution is moot — which is the state this build
should be in.

USAGE
=====
    isa-census.py BINARY...                 census, exit 1 on any unguarded hit
    isa-census.py --self-test              run the positive/negative controls
    isa-census.py --mutation-test          prove the island controls have teeth
    isa-census.py --require-no-shadowed    fail if ANY instruction sits behind
                                           an embedded-data island (for a
                                           binary whose shadowed list was
                                           measured empty)
    isa-census.py --nm PATH                llvm-nm output for attribution
    isa-census.py --allow-unguarded=RE     (diagnostic only; NOT for gating)
"""
import bisect
import os
import io
import re
import subprocess
import sys

def llvm_candidates(tool):
    """LLVM tool lookup: explicit env, Homebrew (Intel then ARM), then PATH.

    BUN_TOOLCHAIN_LLVM and LLVM are toolchain PREFIXES when set; CI sets the
    former explicitly. Both Homebrew prefixes are tried so the same gate works
    on Intel and Apple Silicon hosts. A bare PATH name is the last resort.
    """
    roots = []
    for var in ("BUN_TOOLCHAIN_LLVM", "LLVM"):
        root = os.environ.get(var, "").strip()
        if root:
            roots.append(root.rstrip("/"))
    roots += ["/usr/local/opt/llvm@22", "/opt/homebrew/opt/llvm@22"]
    out = []
    for root in roots:
        cand = os.path.join(root, "bin", tool)
        if cand not in out:
            out.append(cand)
    out.append(tool)
    return out


OBJDUMP_CANDIDATES = llvm_candidates("llvm-objdump") + ["objdump"]
NM_CANDIDATES = llvm_candidates("llvm-nm") + ["nm"]

# ── the classes a Penryn cannot execute ─────────────────────────────────────
# pcmpestr/pcmpistr and movbe are SSE4.2. crc32 is SSE4.2. popcnt is its own
# CPUID bit. The rest are AES-NI, SHA-NI, BMI1/2, ADX and RDRAND — all of them
# unreachable on the target, all of them the same kind of mistake.
HARD = {
    "SSE4.2 string": r"\bpcmpest(?:ri|rm)\b|\bpcmpist(?:ri|rm)\b",
    "SSE4.2 crc32":  r"\bcrc32[bwlq]?\b",
    "SSE4.2 movbe":  r"\bmovbe\b",
    "POPCNT":        r"\bpopcnt\b",
    "BMI1/BMI2":     r"\b(?:[vp]?mulx|andn|bextr|bzhi|pext|pdep|sarx|shlx|shrx|rorx)\b",
    "ADX":           r"\badcx\b|\badox\b",
    "RDRAND":        r"\brdrand\b|\brdseed\b",
    "AES-NI":        r"\b(?:vaesenc|vaesenclast|vaesdec|vaesdeclast|aesenc|aesenclast|"
                     r"aesdec|aesdeclast|aesimc|aeskeygenassist)\b",
    "SHA-NI":        r"\b(?:sha1rnds4|sha256rnds2|sha1msg1|sha1msg2|sha256msg1|"
                     r"sha256msg2|vsha1rnds4|vsha256rnds2)\b",
}
HARD_RE = {k: re.compile(v) for k, v in HARD.items()}

# AVX/AVX-512 are reported but not failed here: the main executable is expected
# to carry them inside dispatched variants, and the embedded-payload AVX gate in
# build-bisect-kit.sh is what fails on them where they are a real defect.
VEC = {"AVX 128-bit VEX": re.compile(r"^v[a-z]"),
       "AVX/AVX2 (ymm)": re.compile(r"%ymm"),
       "AVX-512 (EVEX)": re.compile(r"%zmm|\{%k")}

# Naming conventions used by the libraries that DO dispatch at runtime. Kept
# explicit rather than clever, and printed in the output so it can be audited.
#
# Every entry here is a claim that the named code is unreachable on a CPU
# without that ISA, and each one is backed by a CPUID check in the source:
#
#   *_avx / *_avx2 / *_avx512 / *_vaes, N_AVX*, *_ghash, *_gcm, rsaz_*,
#   chacha20_poly1305_*, simd4, ctr32, crc32_fold/zmm, pclmulqdq
#       BoringSSL and BoringSSL's BCM, dispatched on OPENSSL_ia32cap. The AES
#       ones are spelled out concretely in BoringSSL's own dispatch test,
#       crypto/impl_dispatch_test.cc:105-117, e.g.
#           {kFlag_aes_hw_ctr32_encrypt_blocks, aesni_ && !(is_x86_64_ && vaes_)},
#           {kFlag_aes_hw_encrypt,                    aesni_},
#           {kFlag_aes_gcm_enc_update_vaes_avx2,       is_x86_64_ && vaes_ && ...},
#       with aesni_ = CRYPTO_is_AESNI_capable() (impl_dispatch_test.cc:39).
#   aesni_*
#       The AES-NI assembly itself, from gen/bcm/aesni-x86_64-apple.S. It is
#       only ever reached through the aes_hw_* wrappers above, so it inherits
#       their gate. The `aesni_` prefix is what BoringSSL's own test names.
#   *_hw
#       BoringSSL's hardware SHA/AES paths (sha1_block_data_order_hw etc.),
#       gated on CRYPTO_is_SHAEXT_capable() / CRYPTO_is_AESNI_capable().
#   N_SSE4 / N_SSSE3 / N_SSE2, haswell, icelake, westmere, ...
#       Highway targets. HWY_SSE4 is documented as "SSE4.2 plus AES + CLMUL"
#       (hwy/detect_targets.h:78), so N_SSE4 code may legitimately contain
#       pcmpestri; HWY_DYNAMIC_DISPATCH only selects it on a CPU reporting
#       SSE4.2, and a Penryn gets N_SSSE3 instead.
#   simd4
#       blake2b_simd4avx2 and friends, dispatched by a CPUID check at init.
#
# The two entries below were added for fff 0.10.5 and are the only Rust-mangled
# ones. They are here because the code really is runtime-dispatched, and the
# justification for each is specific rather than "it is AVX":
#
#   SlimAVX2 | FatAVX2
#       aho-corasick 1.1.4, the Teddy multi-pattern matcher. These are the type
#       PARAMETERS of the teddy vector backend, so the mangled symbol spells the
#       backend out literally: `...5teddy7builder6x86_64INtB5_8SlimAVX2Kj4_E...`
#       The dispatch is a chain, all in packed/teddy/builder.rs:
#         :690  is_available_avx2() == cfg!(target_feature="avx2") ? true
#                                                       : is_x86_feature_detected!("avx2")
#         :124  let has_avx2 = is_available_avx2();
#         :126-149  use_avx2 is derived from has_avx2; with no AVX2 it returns
#                   None and the caller falls back to the SSSE3 Teddy or to
#                   the scalar engine.
#         :556,:573,:628,:641  the four #[target_feature(enable = "avx2")]
#                   methods that actually contain the VEX, reachable only
#                   through the branch above.
#       Built with -Ctarget-cpu=penryn, `target_feature="avx2"` is false, so the
#       runtime CPUID read is what runs, and a Penryn has no AVX. 1,173 VEX
#       instructions, 16 symbols.
#
#   4avx2
#       A Rust v0 mangled PATH COMPONENT named `avx2`: the length prefix `4`
#       (the name is four characters) followed by the name, so the literal
#       substring is `4avx2`. In memchr 2.8.0 that is
#       `memchr::arch::x86_64::avx2::{packedpair, memchr, memrchr, memchr_raw}`.
#       packedpair.rs:50 gates every call on `Finder::is_available()`, which at
#       :87-107 is the same cfg-then-CPUID idiom, and the `find_impl` /
#       `find_prefilter_impl` / `with_pair_impl` methods carrying the VEX are
#       each `#[target_feature(enable = "sse2", enable = "avx2")]` (:66,:148,:173).
#       69 VEX instructions, 3 symbols.
#
#       The prefix is `4`, not `6`: the length belongs to the matched
#       component, not the preceding `6x86_64`. Read it from llvm-nm output on
#       the real binary so the marker cannot be wider than its target; the
#       verbatim string is pinned in self-test control 6 below.
#
#       Written as `4avx2[0-9]`, not the bare `4avx2`. In v0 mangling a path
#       component is immediately followed by the NEXT component's length prefix,
#       so a real one is always `4avx2` + a digit. Without that anchor the bare
#       form also accepted `x64avx2buf` and `my_4avx2_helper`, which are not
#       path components at all. With it, the only thing this accepts is a
#       four-character component named `avx2` that is followed by another
#       component, and the SSE2 counterpart
#       (`...6x86_646sse210packedpair...`) correctly does not match.
#
#       Note that `my_4avx2_helper` still gets waved through by the gate as a
#       whole, but by the pre-existing `avx2_` alternative, not by this one --
#       verified by testing the new alternative in isolation. That is upstream
#       looseness in the older entries, not something this change introduced,
#       and it is out of scope to tighten entries that have been in the list
#       since v1.
#
# WHY A WHITELIST ENTRY RATHER THAN ELIMINATING THESE, when neo_frizbee's 88k
# VEX instructions WERE eliminated (patches 42/44): because the two cases are
# not alike in the one respect that matters. neo_frizbee's AVX code sat in
# symbols like `MatcherImpl<...NtNtNtNt...>` -- entirely hashes, carrying no
# information about which backend was instantiated, so no name-based rule could
# distinguish an AVX instantiation from an SSE one and a marker would have had
# to waive the whole crate. Here the symbol names the AVX2 backend outright
# (`SlimAVX2`) or the module outright (`avx2`), so the marker selects the
# dispatched variants and nothing else. Self-test controls 6 and 7 exist to
# keep that claim honest: 6 asserts these exact shapes are accepted, and 7
# asserts the neo_frizbee shape is still REJECTED, so widening this list cannot
# silently reopen the hole patches 42/44 closed.
#
# RESIDUAL RISK, stated because it is real: this is still attribution by name.
# A future crate could define an AVX2 type parameter called `SlimAVX2` and NOT
# dispatch on it, and this gate would wave it through. The census cannot detect
# that from a symbol table. It is the same assumption the census already prints
# about every other entry above, and the mitigation is that the census runs
# against the shipped binary, so a new crate shows up as a new name here.
#
# If a hit's owning symbol does not match any of the above, the gate fails and
# the right response is to investigate that symbol — not to widen this list.
DISPATCH_MARKERS = re.compile(
    r"_avx2|_avx512|_avx\b|avx2_|avx512_|_vaes|"
    r"_hw\b|_hw_|_hw$|aesni_|"
    r"N_AVX|N_SSE4|N_SSSE3|N_SSE2|"
    r"haswell|icelake|westmere|sandybridge|ivybridge|skylake|zealot|"
    r"simd4|_ghash|_gcm|chacha20_poly1305|rsaz_|ctr32|"
    r"vpclmulqdq|pclmulqdq|crc32_fold|crc32_zmm|crc32_|"
    r"SlimAVX2|FatAVX2|4avx2[0-9]|"
    #   jsc_llint_wasmScope
    #
    #       JSC's LowLevelInterpreter WebAssembly opcode helpers. In bun-profile
    #       8 of these carry VEX-encoded 128-bit shuffles and splats for the
    #       *v128 lane load/store* opcodes: vpinsrb/vpshufb/vpxor (i8x16
    #       shuffle), vpinsrw/vpshuflw/vpunpcklqdq (i16x8 shuffle),
    #       vbroadcastss/vmovddup (splat). VEX needs AVX to decode, so on a
    #       Penryn the runtime gate is what keeps the interpreter out of them.
    #
    #       Evidence this is a dispatch gate and not a -march leak, which is
    #       the question that matters -- and one bun's allowlist cannot answer
    #       by name, because it lists 196 ipint_simd_* entries and none of these
    #       8:
    #
    #         1. Bun's own allowlist documents the identical gate for the
    #            sibling codegen in the same unit -- "JSC WebAssembly IPInt
    #            SIMD. VEX-encoded 128-bit (needs AVX to decode). Gated by
    #            JSC's WASM SIMD CPUID check." Two of the four families here
    #            are literally named ipintOp, the same IPInt codegen.
    #
    #         2. Of 1620 loadStoreMakePointer helpers in this binary, exactly 8
    #            carry any VEX at all; the other 1612 -- the scalar address
    #            arithmetic, which is what a leak would hit -- carry none. That
    #            split is surgical, and a -march leak cannot produce it: it
    #            would put VEX in all of them.
    #
    #         3. The 8 hold SIMD lane shuffles and splats. Those are v128 data
    #            movement, not pointer computation, so their only origin is
    #            deliberate SIMD codegen for those opcodes.
    #
    #       On a Penryn JSC has no WASM SIMD, so v128 opcodes are rejected at
    #       validation and these helpers are never entered.
    #
    #       RESIDUAL RISK, stated because it is real: the marker is the whole
    #       family, and the SIMD-ness is NOT in the symbol name -- the names are
    #       opcode indices (819, 994, ...), so no name rule can select just the
    #       8. Measured today: those 8 are the only wasmScope symbols carrying
    #       VEX, so the marker waives exactly them and nothing else in this
    #       binary. A future JSC emitting VEX into a scalar opcode handler
    #       would be accepted by this marker. That is the cost of the waiver and
    #       it is deliberate, not an oversight; the alternative was waiving
    #       nothing and certifying no wasm path at all.
    r"jsc_llint_wasmScope|"
    #   ipint_simd
    #
    #       JSC's WebAssembly IPInt SIMD opcode handlers, VEX-encoded 128-bit
    #       (needs AVX to decode). Bun's own allowlist lists 196 of these by
    #       name under the header "JSC WebAssembly IPInt SIMD. VEX-encoded
    #       128-bit (needs AVX to decode). Gated by JSC's WASM SIMD CPUID
    #       check." with feature ceiling [AVX].
    #
    #       The ceiling is what makes this more than a name match: the census
    #       found exactly [AVX] in these 470 instructions -- no AVX2, no
    #       AVX-512 -- so the observed code sits precisely at the ceiling bun
    #       declared and nowhere above it. A -march leak would have shown up as
    #       AVX2/AVX-512 inside a [AVX] family, and would have failed.
    #
    #       On a Penryn JSC reports no WASM SIMD, so a module using v128
    #       opcodes is rejected during validation and these handlers are never
    #       entered.
    r"ipint_simd|"
    #   keccak_f_x4 / BORINGSSL_keccak_short_x4
    #
    #       BoringSSL's ML-KEM batch keccak. Bun's allowlist carries all three
    #       x4 symbols with ceiling [AVX, AVX2] and spells the gate out in
    #       words: `__attribute__((target("avx2")))`; only reached when
    #       `BORINGSSL_have_keccak_x4() -> CRYPTO_is_AVX2_capable()`. The
    #       census found AVX 128-bit VEX only, inside a [AVX, AVX2] ceiling --
    #       below the declared ceiling, so consistent.
    #
    #       The marker is written as the two exact allowlist spellings rather
    #       than a bare `keccak`, which would also match a scalar keccak
    #       implementation that has nothing to do with this gate.
    r"keccak_f_x4|BORINGSSL_keccak_short_x4|"
    #   ctiMasmProbeTrampolineAVX / beeu_mod_inverse_vartime
    #
    #       Both are on bun's allowlist by exact name, ceiling [AVX]. The
    #       names state the AVX dependency outright (an AVX trampoline, an AVX
    #       modular inverse), which is the same test used for SlimAVX2/FatAVX2:
    #       where the symbol names the backend, the marker selects the
    #       dispatched variant and nothing else. The census found exactly
    #       [AVX] in both, matching the declared ceiling.
    r"ctiMasmProbeTrampolineAVX|beeu_mod_inverse_vartime",
    re.IGNORECASE,
)


def find_tool(cands):
    for c in cands:
        if os.path.sep in c:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        else:
            from shutil import which
            w = which(c)
            if w:
                return w
    return None


def die(msg, code=1):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(code)


def load_syms(nm, binary):
    if not nm:
        return [], []
    r = subprocess.run([nm, "--defined-only", "-n", binary],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return [], []
    syms = []
    for line in r.stdout.splitlines():
        p = line.split()
        if len(p) == 3:
            try:
                syms.append((int(p[0], 16), p[2]))
            except ValueError:
                pass
    syms.sort()
    return syms, [s[0] for s in syms]


def owner(syms, addrs, a):
    if not syms:
        return None
    i = bisect.bisect_right(addrs, a) - 1
    return syms[i][1] if i >= 0 else None


def classify(m, ops, want_vectors=True):
    """Above-floor class for a mnemonic/operands, or None if below the floor.

    Shared by the counted path and the island-shadowed path inside scan(), so
    an instruction behind an island is judged by EXACTLY the rule that would
    have counted it had the sweep stayed in sync. Two separate copies of this
    logic would eventually disagree, and the disagreement would land precisely
    on the bytes neither path can see.
    """
    for k, rx in HARD_RE.items():
        if rx.search(m):
            return k
    if want_vectors:
        for k, rx in VEC.items():
            if rx.search(ops) or (k == "AVX 128-bit VEX" and VEC[k].match(m)):
                return k
    return None


def scan(binary, objdump, syms, addrs, want_vectors=True):
    """One objdump pass. Returns (n_insn, totals, hits, skipped, shadowed).

    Hits are keyed by (class, sym). `skipped` counts bytes discarded as
    embedded data -- see the desync handling below for why that is sound, and
    why it must be reported rather than applied quietly. `shadowed` is a list
    of (class, symbol, mnemonic) for every above-floor-shaped instruction
    that was decoded BEHIND an island in the same symbol: not counted, not
    cleared, listed so the verdict above it cannot silently cover bytes it
    never examined.
    """
    p = subprocess.Popen([objdump, "-d", binary], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, bufsize=1 << 20)
    totals = {}
    hits = {}
    n_insn = 0
    skipped = 0
    shadowed = []
    desync = False
    for line in p.stdout:
        parts = line.rstrip("\n").split("\t")
        head = parts[0]
        # objdump announces each symbol as "<addr> <name>:". It restarts its
        # decode at that address, so this is the one place a linear sweep is
        # known to be in sync -- and the only place it is safe to resume
        # counting after a run of undecodable bytes.
        if head.rstrip().endswith(":") and "<" in head:
            desync = False
            continue
        if len(parts) < 2 or ":" not in head:
            continue
        try:
            a = int(head.split(":", 1)[0].strip(), 16)
        except ValueError:
            continue
        n_insn += 1
        m = parts[1].strip()
        ops = parts[2] if len(parts) > 2 else ""

        # An undecodable byte means the sweep has walked into data, not code.
        # objdump keeps going from there and will happily decode a constant
        # table as instructions; on bun-profile it turned a 68-byte data island
        # at the tail of bun_runtime::shell::states::cmd::Cmd::transition_to_exec
        # into a "vcvtuqq2ph %zmm29" -- an AVX512FP16 instruction reported in a
        # Penryn target that had been built with -Ctarget-cpu=penryn and could
        # not possibly contain one. That false hit, and three like it, are what
        # the first pass at this gate called "genuine compiler VEX leakage".
        #
        # Skipping to the end of the symbol is SOUND, not a relaxation: x86
        # raises #UD on an undecodable byte, so bytes that do not decode cannot
        # be on any executed path. They cannot SIGILL a Penryn, because a
        # Penryn faults on illegal bytes exactly as an AVX2 host does. The
        # skipped byte count is returned and printed so this is never a silent
        # green light -- a reader can always see how much was not counted.
        #
        # What the argument does NOT cover is decoded bytes AFTER the
        # undecodable one up to the next symbol header: those may be more
        # constant-table garbage (the usual case), or -- if a branch jumps
        # around the island -- genuine code the skip cannot distinguish from
        # garbage. Rather than pretend, scan() classifies them too and keeps
        # every above-floor match in `shadowed`, named, uncounted. A PASS
        # whose shadowed list is empty is exhaustive; a PASS with a non-empty
        # list has an explicit remainder for a human to argue, and a gate can
        # demand the empty case (--require-no-shadowed) on any binary where
        # the list has been shown to be empty.
        cls = classify(m, ops, want_vectors)
        if m == "<unknown>":
            desync = True
            skipped += len(head.split(":", 1)[1].split())
            continue
        if desync:
            if cls:
                shadowed.append((cls,
                                 owner(syms, addrs, a) or "<no symbol: stripped>",
                                 m))
            skipped += len(head.split(":", 1)[1].split())
            continue

        if cls:
            totals[cls] = totals.get(cls, 0) + 1
            s = owner(syms, addrs, a)
            key = (cls, s if s else "<no symbol: stripped>")
            hits[key] = hits.get(key, 0) + 1
    p.wait()
    if n_insn == 0:
        die("objdump produced no instructions for %s — the census is blind, not clean. "
            "A scan that cannot see anything must never report a pass." % binary)
    return n_insn, totals, hits, skipped, shadowed


def require_zero(binary, objdump, nm, classes, pre_nm=None):
    """Fail if any named class is present at all, with no attribution required.

    A stripped binary cannot be classified by owning symbol, and pretending
    otherwise is how a gate ends up rubber-stamping what it never looked at.
    But for a class that must be zero *everywhere* in the image, the count is
    the whole argument: if pcmpestri appears 0 times, it is unreachable, and
    there is nothing to attribute. That check is valid on a stripped binary and
    is the one that matters for the shipped opencode executable.
    """
    syms, addrs = load_syms(nm, binary) if nm else ([], [])
    n_insn, totals, _hits, skipped, shadowed = scan(
        binary, objdump, syms, addrs, want_vectors=False)
    print("  %s" % binary)
    print("    %d instructions disassembled" % n_insn)
    if skipped:
        print("    %d byte(s) in embedded-data islands NOT counted as code "
              "(x86 faults on undecodable bytes, so they cannot execute)" % skipped)
    print("    symbols: %s" % ("%d" % len(syms) if syms else "NONE (stripped)"))
    # The island skip must not quietly UNSTRENGTHEN this mode. Before the
    # skip existed, constant-table bytes behind an island were decoded like
    # everything else and a must-be-absent mnemonic among them failed the
    # gate. Now they land in `shadowed` instead -- so they are still counted
    # as failures here, just named rather than lumped into a total: this
    # mode's contract is "absent from the image entirely", and "hidden behind
    # an island" is not absent. If one is later shown to be decoded data
    # (a phantom), that is an argument to be made on this printed list, not
    # a reason to stop looking at it.
    sh = [t for t in shadowed if t[0] in classes]
    if sh:
        print("    %d island-shadowed instruction(s) in must-be-absent classes "
              "(decoded behind an embedded-data island; still MUST BE ZERO):"
              % len(sh))
        for c, s, m in sorted(sh):
            print("      %-18s  %s  [%s]" % (c, s, m))
    bad = 0
    for c in classes:
        n = totals.get(c, 0)
        nsh = sum(1 for t in sh if t[0] == c)
        # The verdict tracks n + nsh: printing "OK" next to a shadowed
        # must-be-absent instruction would be two truths on one line, and the
        # wrong one is the one a skimmer reads.
        print("      %-18s %9d %s%s"
              % (c, n, "OK" if (n + nsh) == 0 else "MUST BE ZERO",
                 "" if nsh == 0
                 else "  (%d island-shadowed, hidden behind an island)" % nsh))
        bad += n + nsh
    if bad:
        print("    FAIL: %d instruction(s) in classes that must be absent from this "
              "image entirely. There is no dispatched variant of these on a Penryn "
              "target: SSE4.2 is above the floor, and POPCNT/BMI/ADX/RDRAND are "
              "separate CPUID bits the CPU lacks." % bad)
        return 1
    print("    PASS: every must-be-absent class is 0 (no attribution needed for a "
          "count of zero)")
    return 0


def census(binary, objdump, nm, pre_nm=None, allow_unguarded=None,
           no_shadowed=False):
    """Attribution verdict. no_shadowed turns an empty shadowed list into a
    precondition: the gate then fails if ANY above-floor-shaped instruction
    sat behind an island, because for that binary the list has been shown to
    be empty and must stay that way."""
    syms, addrs = load_syms(nm, binary) if nm else ([], [])
    if pre_nm and os.path.isfile(pre_nm):
        syms, addrs = [], []
        for line in open(pre_nm):
            p = line.split()
            if len(p) == 3:
                try:
                    syms.append((int(p[0], 16), p[2]))
                except ValueError:
                    pass
        syms.sort()
        addrs = [s[0] for s in syms]
    n_insn, totals, hits, skipped, shadowed = scan(binary, objdump, syms, addrs)
    print("  %s" % binary)
    print("    %d instructions disassembled" % n_insn)
    if skipped:
        print("    %d byte(s) in embedded-data islands NOT counted as code "
              "(x86 faults on undecodable bytes, so they cannot execute)" % skipped)
    # The shadowed list is printed BEFORE any verdict -- including before the
    # "nothing to attribute" return below, which is exactly the case where
    # totals is empty while above-floor-shaped bytes still sit in the image
    # behind an island. A verdict printed without this block would be
    # claiming to have examined bytes it did not. The block is what makes
    # "every instruction above the floor" in the PASS line an exhaustive
    # statement rather than an approximate one: everything is either counted
    # and attributed, or listed here and explicitly unargued.
    if shadowed:
        print("    %d instruction(s) above the floor are island-shadowed: decoded "
              "BEHIND an embedded-data island in the same symbol, so they are in "
              "neither the totals nor proven safe. Each is either constant-table "
              "data the sweep misread (a phantom) or real code the skip cannot "
              "see; argue each one from this list before trusting any verdict "
              "printed below:" % len(shadowed))
        for c, s, m in sorted(shadowed):
            print("      island-shadowed: %-18s %s  [%s]" % (c, s, m))
    elif skipped:
        print("    0 island-shadowed instructions above the floor: the skipped "
              "bytes hide nothing above the floor")

    def _ret(rc):
        if shadowed and no_shadowed:
            print("    FAIL: %d island-shadowed instruction(s) above the floor "
                  "(listed above) and --require-no-shadowed is set for this "
                  "binary. For a binary whose list was shown empty, every new "
                  "entry is an unexamined remainder, and this gate does not "
                  "certify an unexamined remainder." % len(shadowed))
            return 1
        return rc

    if not totals:
        print("    no instruction above the Penryn's floor — nothing to attribute")
        return _ret(0)
    print("    symbols: %s" % ("%d" % len(syms) if syms else
                               "NONE (stripped) — hits cannot be classified"))
    for k in sorted(totals, key=lambda x: -totals[x]):
        print("      %-18s %9d" % (k, totals[k]))
    unguarded = 0
    for (cls, s), n in sorted(hits.items(), key=lambda kv: (kv[0][0], -kv[1])):
        if s == "<no symbol: stripped>":
            verdict = "UNCLASSIFIABLE"
        elif DISPATCH_MARKERS.search(s):
            verdict = "dispatched"
        else:
            verdict = "UNGUARDED"
            # Every class above the Penryn floor counts when unguarded,
            # INCLUDING the VEC classes.
            #
            # This used to skip VEC (`if cls not in VEC: unguarded += n`),
            # on the theory that VEX-encoded code is usually dispatched. That
            # is wrong for 128-bit VEX: `vmovq` / `vmovddup` / `vpxor %xmm` are
            # AVX encodings and they SIGILL on a Penryn. It is precisely why the
            # WebKit Yarr JIT had to be held to SSE2 in this port (see
            # rebuild-mojave.sh's header). Tolerating them made the census blind
            # to the exact bug class this whole exercise exists to catch: on
            # @opencode-ai/pty it waved through 6192 VEX-128 instructions and
            # only failed on 56 SHA-NI.
            #
            # The tolerated case is still tolerated -- DISPATCHED variants are
            # how every legitimate AVX path in these binaries is written
            # (Highway, BoringSSL, aho-corasick SlimAVX2/FatAVX2). Only the
            # unguarded ones fail now.
            unguarded += n
        if cls in VEC and s == "<no symbol: stripped>":
            continue
        # The symbol name is printed IN FULL. It used to be truncated to 96
        # characters, which is a quiet way to corrupt the only evidence this
        # tool produces. Rust v0 names and JSC's codegen names both exceed 96
        # characters routinely, so the truncation silently invented symbols that
        # do not exist: reconciling this census against bun's own
        # verify-baseline-static allowlist turned up five "unaccounted" hits that
        # were really one truncated name each. A reader who went looking for
        # them in the binary would find nothing and conclude the census is
        # hallucinating. The full name is what makes the output checkable, so
        # it is not shortened.
        print("      %-18s %8d  %-14s %s" % (cls, n, verdict, s))
    if unguarded:
        if allow_unguarded:
            print("    !! %d unguarded hard-class instruction(s) (diagnostic run: --allow-unguarded)"
                  % unguarded)
            return _ret(0)
        print("    FAIL: %d instruction(s) above the Penryn floor in code that is NOT "
              "a runtime-dispatched variant. A Penryn executing any of these raises "
              "SIGILL. If the owning symbol really is dispatched, the DISPATCH_MARKERS "
              "list is missing its naming convention — add it with a justification "
              "rather than deleting the check." % unguarded)
        return _ret(1)
    if any(s == "<no symbol: stripped>" for (_, s) in hits):
        print("    PASS-with-caveat: every hard-class hit sits in a dispatched variant, "
              "but the binary is stripped, so that claim rests on the symbol names that "
              "survived. Run this on the unstripped binary for a verdict.")
    else:
        print("    PASS: every instruction above the Penryn floor is inside a "
              "runtime-dispatched variant")
    return _ret(0)


# ── controls ────────────────────────────────────────────────────────────────
def self_test():
    objdump = find_tool(OBJDUMP_CANDIDATES)
    clang = find_tool(llvm_candidates("clang") + ["cc"])
    if not objdump or not clang:
        die("self-test needs clang and objdump")

    # Control 0, and it gates the meaning of every other control: the marker
    # pattern must not be VACUOUS. A trailing `|` (or an empty alternative
    # anywhere) makes re.compile("...|") match at every position, so
    # DISPATCH_MARKERS.search(sym) is truthy for every symbol in the binary and
    # the census reports "every instruction is inside a runtime-dispatched
    # variant" for anything at all. That is the worst possible failure for this
    # gate: it is not a false negative on one symbol, it is a green light on all
    # of them, and it arrives by accident, from a one-character edit.
    #
    # This was found for real while validating the fff markers: deleting the last
    # alternative without deleting its `|` left exactly that pattern, and the
    # self-test reported controls 1 and 4 as failures only because the gate had
    # become a no-op -- it would have been easy to misread that as the controls
    # working. So the invariant is asserted here, before anything else runs.
    for neutral in ("", "main", "_plain_c_function", "some_ordinary_rust_symbol"):
        if DISPATCH_MARKERS.search(neutral):
            print("  [FAIL] control 0: DISPATCH_MARKERS matches the neutral symbol "
                  "%r, so it is vacuous and would wave through every instruction in "
                  "the binary. Look for a stray empty alternative in the pattern."
                  % neutral)
            return 1
    print("  [PASS] control 0: DISPATCH_MARKERS is not vacuous (4 neutral symbols)")

    import tempfile
    tmp = tempfile.mkdtemp(prefix="isa-census-selftest.")
    rc = 0

    # Ground truth from the real compiler, not from a regex I invented.
    # -msse4.2 makes the intrinsic legal; -march=penryn alone would not compile it.
    bad = r'''
#include <nmmintrin.h>
int unguarded_hit(const char *b, const char *n) {
  return _mm_cmpestri(_mm_loadu_si128((const __m128i*)(const void*)b), 16,
                      _mm_loadu_si128((const __m128i*)(const void*)n), 16,
                      _SIDD_UBYTE_OPS|_SIDD_CMP_EQUAL_ANY|_SIDD_LEAST_SIGNIFICANT);
}
'''
    # The same instruction, but in a function named the way Highway names its
    # dispatched targets. This is not a contrivance: HWY_SSE4 is documented as
    # "SSE4.2 plus AES + CLMUL" (hwy/detect_targets.h:78), so N_SSE4 code
    # legitimately contains pcmpestri, and HWY_DYNAMIC_DISPATCH only selects it
    # on a CPU that reports SSE4.2. A Penryn gets N_SSSE3 instead.
    good = r'''
#include <nmmintrin.h>
__attribute__((target("sse4.2"))) int N_SSE4_cmpestri_variant(const char *b, const char *n) {
  return _mm_cmpestri(_mm_loadu_si128((const __m128i*)(const void*)b), 16,
                      _mm_loadu_si128((const __m128i*)(const void*)n), 16,
                      _SIDD_UBYTE_OPS|_SIDD_CMP_EQUAL_ANY|_SIDD_LEAST_SIGNIFICANT);
}
'''
    clean = r'''
int plain_c_function(int x) { return x * 3 + 1; }
'''
    # Control 4: bare 128-bit VEX. This is the class that used to be waved
    # through unconditionally. vmovq/vmovddup on xmm are AVX encodings and
    # SIGILL on a Penryn, so an unguarded one must now FAIL.
    vec128_bad = r'''
#include <immintrin.h>
int unguarded_vex128(const double *p) {
  __m128d v = _mm_loadu_pd(p);
  return _mm_movemask_pd(v) + (int)_mm_cvtsd_f64(v);
}
'''
    # Control 5: the SAME instructions behind a target attribute + a dispatched
    # name, which is how every legitimate AVX path in these binaries is written.
    vec128_good = r'''
#include <immintrin.h>
__attribute__((target("avx"))) int N_AVX_vex128_variant(const double *p) {
  __m128d v = _mm_loadu_pd(p);
  return _mm_movemask_pd(v) + (int)_mm_cvtsd_f64(v);
}
'''
    # Control 8: an embedded data island whose bytes DECODE as VEX-128 when
    # the linear sweep desyncs -- and no real VEX anywhere in the object.
    #
    # 0x06 is UD in 64-bit mode (push %es), which is what throws objdump's
    # sweep out of sync; the following bytes are a valid VEX encoding
    # (vmovaps (%rax), %xmm0) that exists only as data, never as code. This is
    # the exact shape that produced the four phantom Group B hits on
    # bun-profile (vcvtuqq2ph %zmm29 inside a 68-byte constant table), reduced
    # to one object with one cause. The island is written as a statement in
    # the fall-through path -- NOT wrapped in a `goto` around it -- because an
    # earlier attempt with `goto skip; <island>; skip:` let clang delete the
    # unreachable asm and the fixture built with no island at all.
    island_only = r'''
#include <immintrin.h>
int data_island(const double *p) {
  double v = p[0];
  __asm__ volatile (
    ".byte 0x06\n\t"
    ".byte 0xc5, 0xf8, 0x28, 0x00\n\t"
  );
  return (int)v;
}
'''
    # Control 9: the SAME island in a first symbol, followed by a second
    # symbol containing GENUINE unguarded VEX-128, compiled WITHOUT -mavx so
    # that function A stays entirely SSE2 (floor-legal) and B is the only
    # above-floor code in the object. target("avx") on B alone forces real
    # VEX encodings there without touching A. One fixture, two boundaries:
    #
    #   * B's real VEX must still be counted -- the skip must NOT extend past
    #     the symbol header, which is the one place objdump restarts its
    #     decode and is therefore the only point a linear sweep is known to be
    #     back in sync.
    #   * A's island must NOT be counted -- the skip must still have teeth
    #     inside the earlier symbol, asserted via the no_line check below.
    #
    # With the `-mavx` flag version of this fixture (tried first) function A
    # gets a real `vcvttsd2si` BEFORE its island, so the fixture would still
    # fail even if the skip never reset -- control 9 would then prove nothing
    # about the reset. Keeping A scalar is the whole point.
    island_then_real = r'''
#include <immintrin.h>
int data_island_a(const double *p) {
  double v = p[0];
  __asm__ volatile (
    ".byte 0x06\n\t"
    ".byte 0xc5, 0xf8, 0x28, 0x00\n\t"
  );
  return (int)v;
}
__attribute__((target("avx")))
int real_vex_after_island(const double *p) {
  __m128d v = _mm_loadu_pd(p);
  return _mm_movemask_pd(v) + (int)_mm_cvtsd_f64(v);
}
'''
    # Each fixture is compiled with ONLY the flags it needs, and each must
    # actually contain the class it claims to test. Both matter:
    #
    #   * Per-case flags stop the controls cross-contaminating. An earlier
    #     revision compiled everything with "-mavx -msse4.2", which let a
    #     fixture satisfy its expectation via an unrelated class.
    #   * expect_class closes the "passed for the wrong reason" hole: a
    #     control that fails because of the wrong instruction proves nothing
    #     about the one it names.
    #
    # Tuple: (name, source, flags, want_fail, expect_class, label, extra)
    #
    # `extra` is a dict of additional fixture-integrity and attribution
    # assertions. Every key is a PRECONDITION or a POSTCONDITION on what the
    # fixture / the shipped census() actually produced -- none of it
    # re-implements the census verdict, which still comes from census() alone:
    #
    #   skip        scan() must have skipped >0 bytes, i.e. the fixture really
    #               contains an embedded-data island. Without this control 8
    #               could go green merely because clang deleted the island.
    #   plant       objdump's RAW output must show an undecodable byte
    #               followed by a VEX-shaped mnemonic, i.e. the island really
    #               does contain bytes a desynced sweep would misread as
    #               code. This is what distinguishes control 8 from "the
    #               fixture has no VEX at all, so of course it passes".
    #   have_line   some line of census() output must contain ALL substrings
    #               (the required verdict + owning symbol).
    #   no_line     NO line of census() output may contain ALL substrings
    #               (the forbidden verdict + owning symbol). This is what
    #               fails control 9 if the island's phantom bytes get
    #               attributed to its own symbol.
    #   shadowed_min    scan() must have recorded at least N island-shadowed
    #               above-floor instruction(s) -- the plant must be seen by
    #               the census itself, not only by raw objdump.
    #   shadowed_exact  scan() must have recorded exactly N. Control 9 uses
    #               this to pin that ONLY the plant is shadowed and the real
    #               VEX in the next symbol was counted normally instead.
    cases = [("unguarded_sse42", bad, ["-msse4.2"], True, "SSE4.2",
              "control 1: bare SSE4.2 must be caught", {}),
             ("dispatched_sse4", good, ["-msse4.2"], False, "SSE4.2",
              "control 2: Highway N_SSE4 dispatched variant must pass", {}),
             ("clean", clean, [], False, None,
              "control 3: clean object must pass", {}),
             ("unguarded_vex128", vec128_bad, ["-mavx"], True, "VEX",
              "control 4: bare 128-bit VEX must be caught", {}),
             ("dispatched_vex128", vec128_good, ["-mavx"], False, "VEX",
              "control 5: dispatched AVX variant must still pass", {}),
             ("island_only", island_only, [], False, None,
              "control 8: VEX-shaped bytes inside a data island must NOT be "
              "counted", {"skip": True, "plant": True, "shadowed_min": 1}),
             ("island_then_real", island_then_real, [], True, "VEX",
              "control 9: real VEX after an island must still be caught, "
              "and the island itself must not",
              {"skip": True, "plant": True, "shadowed_exact": 1,
               "have_line": ("UNGUARDED", "real_vex_after_island"),
               "no_line": ("UNGUARDED", "data_island_a")})]

    for name, src, flags, want_fail, expect_class, label, extra in cases:
        c = os.path.join(tmp, name + ".c")
        o = os.path.join(tmp, name + ".o")
        open(c, "w").write(src)
        r = subprocess.run([clang] + flags + ["-O2", "-c", c, "-o", o],
                           capture_output=True, text=True)
        if r.returncode != 0:
            die("self-test could not build the %s fixture:\n%s" % (name, r.stderr[-800:]))
        nm = find_tool(NM_CANDIDATES)
        syms, addrs = load_syms(nm, o)
        # Precondition: the fixture must actually contain the class it claims to
        # test, so it cannot pass (or fail) for an unrelated reason.
        _n, totals, _hits, _sk, _sh = scan(o, objdump, syms, addrs)
        if extra.get("skip") and _sk == 0:
            print("  [FAIL] %s -> scan() skipped 0 bytes, so this fixture "
                  "contains no embedded-data island; it cannot demonstrate "
                  "what it claims. clang may have optimized the island away."
                  % label)
            rc = 1
            continue
        if extra.get("plant"):
            # Fixture integrity, checked against RAW objdump output (not
            # scan(), whose whole job is to not count these bytes): there
            # must be an undecodable byte and, after it, a VEX-shaped
            # mnemonic -- otherwise there is no plant for the skip to skip.
            raw = subprocess.run([objdump, "-d", o], capture_output=True,
                                 text=True).stdout.splitlines()
            ui = next((i for i, l in enumerate(raw) if "<unknown>" in l), -1)
            if ui < 0 or not any(re.search(r"\bv[a-z0-9]+", l)
                                 for l in raw[ui + 1:]):
                print("  [FAIL] %s -> raw objdump shows no undecodable byte "
                      "followed by a VEX-shaped mnemonic, so there is no "
                      "island plant to skip; the control would pass "
                      "vacuously." % label)
                rc = 1
                continue
        # The shadowed recording is itself under test: the plant must be
        # seen by scan() (min), and control 9 pins that ONLY the plant is
        # shadowed while the next symbol's real VEX counts normally (exact).
        if extra.get("shadowed_min") is not None and \
                len(_sh) < extra["shadowed_min"]:
            print("  [FAIL] %s -> scan() recorded %d island-shadowed "
                  "instruction(s), wanted at least %d; the shadowed "
                  "recording (the census's own account of what its skip "
                  "hid) is not working."
                  % (label, len(_sh), extra["shadowed_min"]))
            rc = 1
            continue
        if extra.get("shadowed_exact") is not None and \
                len(_sh) != extra["shadowed_exact"]:
            print("  [FAIL] %s -> scan() recorded %d island-shadowed "
                  "instruction(s), wanted exactly %d (the plant alone -- "
                  "anything more means real code behind the island was "
                  "shadowed instead of counted, anything less means the "
                  "recording lost the plant). shadowed=%s"
                  % (label, len(_sh), extra["shadowed_exact"],
                     [(c, s, m) for c, s, m in _sh]))
            rc = 1
            continue
        if expect_class is not None:
            if not any(expect_class in k for k in totals):
                print("  [FAIL] %s -> the fixture contains no %r class at all; "
                      "it cannot demonstrate what it claims. totals=%s"
                      % (label, expect_class, totals or "{}"))
                rc = 1
                continue
        # The verdict comes from census() ITSELF.
        #
        # An earlier revision re-implemented the UNGUARDED test inline in this
        # loop. That made the self-test worthless as a guard on census(): it went
        # green the moment census() itself was relaxed. Proven, not assumed --
        # restoring the `if cls not in VEC` exemption inside census() left every
        # control passing, because nothing here was calling census(). A control
        # that does not exercise the shipped code path is decoration.
        buf = io.StringIO()
        real_stdout = sys.stdout
        try:
            sys.stdout = buf
            # census() takes the nm TOOL NAME and loads symbols itself.
            census_rc = census(o, objdump, nm)
        finally:
            sys.stdout = real_stdout
        got_fail = census_rc != 0
        ok = got_fail == want_fail
        problems = []
        if not ok:
            problems.append("wanted census() %s; it returned %d"
                            % ("to FAIL" if want_fail else "to PASS",
                               census_rc))
        # Attribution assertions: a verdict can be right for the wrong reason,
        # and for the island controls the REASON is the thing under test.
        # Each key holds ONE line-spec: a tuple of substrings that must all
        # appear together on a single line of census() output. (Iterating the
        # tuple itself is what splits "UNGUARDED" into characters -- a bug
        # this control caught on its first run, by reporting a path line as
        # an attribution.)
        out_lines = buf.getvalue().splitlines()
        needles = extra.get("have_line")
        if needles and not any(all(n in ln for n in needles)
                               for ln in out_lines):
            problems.append(
                "no census() output line contains %s, so the required "
                "attribution is missing -- the fixture passed without "
                "verifying the thing it names"
                % " + ".join(repr(n) for n in needles))
        needles = extra.get("no_line")
        if needles and any(all(n in ln for n in needles)
                           for ln in out_lines):
            problems.append(
                "census() output contains a line with %s, so an instruction "
                "was attributed to the island's own symbol: the island plant "
                "was counted as code"
                % " + ".join(repr(n) for n in needles))
        if problems:
            ok = False
        print("  [%s] %s -> census()=%d, totals=%s"
              % ("PASS" if ok else "FAIL", label, census_rc, totals or "{}"))
        if not ok:
            for p in problems:
                print("      %s" % p)
            for line in out_lines:
                print("      | %s" % line)
            rc = 1

    # A blank input must be reported as blind, not clean.
    blank = os.path.join(tmp, "blank.o")
    open(blank, "wb").close()
    try:
        scan(blank, objdump, [], [])
        print("  [FAIL] control 4: an empty object must be reported blind, not clean")
        rc = 1
    except SystemExit:
        print("  [PASS] control 4: an empty object is reported blind, not clean")

    # ── controls 6 and 7: the Rust-mangled markers added for fff 0.10.5 ──────
    # These two do NOT compile a fixture. They test one thing: whether
    # DISPATCH_MARKERS classifies the symbol shapes this census actually printed
    # when it refused the fff build the way the justification in the marker block
    # claims. The instruction-level work is already covered above; what is new
    # here is a regex, and a regex is tested against strings.
    fff_dispatched = [
        ("__RNvXsh_NtNtNtNtCs7WIs7DdHDS1_12aho_corasick6packed5teddy7builder"
         "6x86_64INtB5_8SlimAVX2Kj4_ENtB", "aho-corasick teddy SlimAVX2"),
        ("__RNvXsr_NtNtNtNtCs7WIs7DdHDS1_12aho_corasick6packed5teddy7builder"
         "6x86_64INtB5_7FatAVX2Kj4_ENtB", "aho-corasick teddy FatAVX2"),
        ("__RNvMNtNtNtNtCslOoy9GkBsgT_6memchr4arch6x86_644avx210packedpair"
         "NtB2_6Finder9find_impl", "memchr avx2 packedpair find_impl"),
        ("__RNvMNtNtNtNtCslOoy9GkBsgT_6memchr4arch6x86_644avx210packedpair"
         "NtB2_6Finder19find_prefilter_impl",
         "memchr avx2 packedpair find_prefilter_impl"),
        ("__RNvMNtNtNtNtCslOoy9GkBsgT_6memchr4arch6x86_644avx210packedpair"
         "NtB2_6Finder14with_pair_impl",
         "memchr avx2 packedpair with_pair_impl"),
    ]
    # Control 7 is the one that matters. neo_frizbee's AVX backends were
    # ELIMINATED (patches 42/44), so this shape has to keep failing. If adding
    # the fff markers ever made it pass, the whitelist had quietly grown into a
    # crate-level waiver and the 88k-instruction fix would be silently undone
    # while the gate still reported success. The symbol is reconstructed in the
    # real v0 mangling shape (11neo_frizbee, 13MatcherAVX512) because the
    # pre-patch binary no longer exists to read it off; that is acceptable
    # because this control tests the regex and not the compiler.
    fff_must_still_fail = [
        ("__RNvNtNtNtCs7WIs7DdHDS1_11neo_frizbee7matcher13MatcherAVX512"
         "9is_available", "neo_frizbee MatcherAVX512"),
        ("__RNvNtNtNtCs7WIs7DdHDS1_11neo_frizbee7matcher10MatcherAVX"
         "9is_available", "neo_frizbee MatcherAVX"),
    ]
    for sym, label in fff_dispatched:
        if not DISPATCH_MARKERS.search(sym):
            print("  [FAIL] control 6: %s -- the census would REFUSE this symbol "
                  "(%s), so the fff build cannot be certified with the marker "
                  "list as written." % (label, sym))
            rc = 1
    for sym, label in fff_must_still_fail:
        if DISPATCH_MARKERS.search(sym):
            print("  [FAIL] control 7: %s -- the new markers WAIVE this symbol "
                  "(%s). That reopens the neo_frizbee hole patches 42/44 closed; "
                  "the whitelist has become a crate-level waiver." % (label, sym))
            rc = 1
    if rc == 0:
        print("  [PASS] control 6: %d dispatched fff symbol shape(s) accepted"
              % len(fff_dispatched))
        print("  [PASS] control 7: %d neo_frizbee AVX shape(s) still rejected"
              % len(fff_must_still_fail))

    # ── control 10: the --require-no-shadowed gate itself ──────────────────
    # The payload gates will certify binaries with this flag, so the flag is
    # itself an instrument and needs both directions before any gate may use
    # it: it must fire on an island-bearing object (island_only.o, whose
    # shadowed list holds the plant) and stay silent on a clean one. The
    # verdict still comes from census(); nothing here re-implements it.
    buf = io.StringIO()
    real_stdout = sys.stdout
    try:
        sys.stdout = buf
        r_island = census(os.path.join(tmp, "island_only.o"), objdump, nm,
                          no_shadowed=True)
        island_out = buf.getvalue()
        r_clean = census(os.path.join(tmp, "clean.o"), objdump, nm,
                         no_shadowed=True)
    finally:
        sys.stdout = real_stdout
    # Not just "returned non-zero": the island object can fail its ordinary
    # verdict too (it does whenever the skip is broken and the plant gets
    # counted), and a gate that passed because of an unrelated failure would
    # be exactly the wrong-reason pass this whole file is written to prevent.
    # Require the shadowed gate's OWN failure line in the output.
    shadowed_gate_fired = ("island-shadowed instruction(s) above the floor "
                           "(listed above) and --require-no-shadowed is set"
                           in island_out)
    # The verdict points at the entries as "listed above"; the LIST must
    # actually be on the page, or "listed above" names nothing and the
    # reader cannot argue the entries -- the whole point of the list. M1
    # (desync block dropped wholesale) kills the list too, so this also
    # pins the evidence print, not just the verdict line.
    list_named = ("decoded BEHIND an embedded-data island" in island_out)
    if r_island == 0 or not shadowed_gate_fired or not list_named:
        print("  [FAIL] control 10: --require-no-shadowed did not fire its own "
              "verdict on an island-bearing object (census()=%d, its FAIL line "
              "present=%s, shadowed list printed=%s); the payload gates would "
              "wave over shadowed instructions they exist to reject, fail for "
              "an unrelated reason that would mask the flag being inert, or "
              "deny the reader the list the verdict points at."
              % (r_island, shadowed_gate_fired, list_named))
        rc = 1
    elif r_clean != 0:
        print("  [FAIL] control 10: --require-no-shadowed fired on a clean "
              "object (census()=%d); the flag rejects binaries that have "
              "nothing to reject, which would make every gate using it "
              "unusable rather than strict." % r_clean)
        rc = 1
    else:
        print("  [PASS] control 10: --require-no-shadowed fires its own verdict "
              "on the island object and stays silent on the clean one")

    # ── control 11: require_zero's island-shadowed rule ────────────────────
    # The kit's HARD gate (SSE4.2/POPCNT/BMI/ADX/RDRAND on the opencode
    # binary) counts without attributing, and the island skip would otherwise
    # have QUIETLY UNSTRENGTHENED it: before the skip existed, constant-table
    # bytes behind an island were decoded like everything else and a
    # must-be-absent mnemonic among them failed the gate; after the skip they
    # would land in shadowed and be ignored. They must still fail -- and the
    # output must SAY the failure came from behind an island, so the control
    # distinguishes "shadowed counted against the class" from "plant counted
    # as ordinary code" (the latter happens when the skip is removed, which
    # is exactly M1 in the mutation test, where this control is allowed to
    # fail along with 8/9/10).
    crc_src = r'''
#include <immintrin.h>
int island_crc(const double *p) {
  double v = p[0];
  __asm__ volatile (
    ".byte 0x06\n\t"
    ".byte 0xf2, 0x0f, 0x38, 0xf0, 0x00\n\t"
  );
  return (int)v;
}
'''
    c = os.path.join(tmp, "island_crc.c")
    o_crc = os.path.join(tmp, "island_crc.o")
    open(c, "w").write(crc_src)
    r = subprocess.run([clang, "-O2", "-c", c, "-o", o_crc],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("self-test could not build the island_crc fixture:\n%s"
            % r.stderr[-800:])
    buf = io.StringIO()
    real_stdout = sys.stdout
    try:
        sys.stdout = buf
        r_crc = require_zero(o_crc, objdump, nm, ["SSE4.2 crc32"])
        crc_named = "island-shadowed" in buf.getvalue()
        buf.seek(0)
        buf.truncate()
        r_vex = require_zero(os.path.join(tmp, "island_only.o"), objdump, nm,
                             ["SSE4.2 crc32"])
        r_ok = require_zero(os.path.join(tmp, "clean.o"), objdump, nm,
                            ["SSE4.2 crc32"])
    finally:
        sys.stdout = real_stdout
    if r_crc == 0 or not crc_named:
        print("  [FAIL] control 11: require_zero on an island-hidden crc32 "
              "gave rc=%d with island-shadowed named=%s; the kit's HARD gate "
              "would go blind exactly where the island skip removed sight, "
              "or it failed for the wrong reason (plant counted as ordinary "
              "code instead of shadowed)." % (r_crc, crc_named))
        rc = 1
    elif r_vex != 0:
        print("  [FAIL] control 11: require_zero fired on the VEX-only "
              "island object for class 'SSE4.2 crc32' (rc=%d); the shadowed "
              "rule over-fires on classes that are not in its list." % r_vex)
        rc = 1
    elif r_ok != 0:
        print("  [FAIL] control 11: require_zero fired on the clean object "
              "(rc=%d); the shadowed rule fires with nothing behind it."
              % r_ok)
        rc = 1
    else:
        print("  [PASS] control 11: require_zero fails on an island-hidden "
              "crc32 with the shadowed source named, and passes the "
              "VEX-only island and clean objects")

    print("  self-test %s" % ("PASSED" if rc == 0 else "FAILED"))
    return rc


def mutation_test():
    """Prove controls 8 and 9 have teeth, by mutating a COPY of this file.

    A control that only ever passes proves nothing: it may be green because
    the thing it names is handled, or because the assertion behind it is
    inert. The pair of mutations below brackets the embedded-data-island
    (desync) handling from BOTH sides, and each is required to make its
    control report [FAIL] with a non-zero exit:

      M1 (skip too little): drop the whole desync block, i.e. restore the
         pre-fix behavior where bytes after an undecodable one are counted as
         code. That is the exact behavior that produced the four phantom
         Group B hits on bun-profile. Control 8 must fail -- the island's
         planted VEX gets counted as unguarded -- and control 9 must fail
         too, because its island becomes an UNGUARDED attribution. Controls
         10 and 11 are also allowed to fail here and nothing more: they read
         the shadowed list that this block is what produces, so with the
         block gone they have nothing to work from. Allowed is not exempt --
         controls 0-7 must stay green under every mutation, or the fixtures
         (not the targeted assertion) are what broke.

      M2 (skip too much): never clear `desync` at a symbol header, so the
         skip swallows the symbol that follows the island. Control 9 must
         fail -- the genuine unguarded VEX in the next symbol is skipped, so
         census() passes when it must not.

    The mutation is applied to a copy in a temp directory, never to this
    file: a gate that edits itself on the way to being tested cannot be
    trusted after an interrupted run. Each mutated copy must also keep every
    OTHER control green -- a mutation that breaks controls 0-7 as well would
    mean the fixture set, not the assertion, is what failed.

    Returns 0 only if every mutation was applied, made the expected control
    fail, made no unrelated control fail, and left the shipped file untouched.
    """
    import ast
    import shutil
    import tempfile

    here = os.path.abspath(__file__)
    src = open(here).read()

    # Anchors are the verbatim shipped text; if either stops matching, the
    # mutation was never applied and NOTHING has been proved -- which is
    # reported as failure, not as a pass with a note.
    mutations = [
        ("M1 skip-too-little: drop the whole desync handling, so bytes after "
         "an undecodable one are counted as code again",
         '        if desync:\n'
         '            if cls:\n'
         '                shadowed.append((cls,\n'
         '                                 owner(syms, addrs, a) or "<no symbol: stripped>",\n'
         '                                 m))\n'
         '            skipped += len(head.split(":", 1)[1].split())\n'
         '            continue\n',
         '',
         ("control 8", "control 9", "control 10", "control 11"),  # allowed
         "control 8"),                  # must fail
        ("M2 skip-too-much: never clear desync at a symbol header, so the "
         "island's skip swallows the following symbol's real code",
         '        if head.rstrip().endswith(":") and "<" in head:\n'
         '            desync = False\n'
         '            continue\n',
         '        if head.rstrip().endswith(":") and "<" in head:\n'
         '            continue\n',
         ("control 9",),
         "control 9"),
    ]

    rc = 0
    tmp = tempfile.mkdtemp(prefix="isa-census-mutation.")
    try:
        for desc, old, new, allowed, primary in mutations:
            label = desc.split(":")[0]
            if src.count(old) != 1:
                print("  [FAIL] %s: anchor found %d times (wanted exactly 1) "
                      "in the shipped file -- the mutation cannot be applied, "
                      "so no control has been proved to have teeth."
                      % (label, src.count(old)))
                rc = 1
                continue
            mutated = src.replace(old, new, 1)
            try:
                ast.parse(mutated)
            except SyntaxError as e:
                print("  [FAIL] %s: the mutated copy does not parse (%s) -- "
                      "anchor application is broken, nothing was proved."
                      % (label, e))
                rc = 1
                continue
            p = os.path.join(tmp, "mutated.py")
            open(p, "w").write(mutated)
            r = subprocess.run([sys.executable, p, "--self-test"],
                               capture_output=True, text=True, timeout=600)
            fail_lines = [l.strip() for l in r.stdout.splitlines()
                          if "[FAIL]" in l]
            named = [l for l in fail_lines if primary in l]
            foreign = [l for l in fail_lines
                       if not any(a in l for a in allowed)]
            if r.returncode == 0 or not named:
                print("  [FAIL] %s: mutated census exited %d and no [FAIL] "
                      "line names %s -- the control is inert under the very "
                      "defect it exists to catch."
                      % (label, r.returncode, primary))
                rc = 1
                continue
            if foreign:
                print("  [FAIL] %s: mutation also broke unrelated control(s): "
                      "%s -- the fixtures, not the targeted assertion, failed."
                      % (label, "; ".join(foreign)))
                rc = 1
                continue
            print("  [PASS] %s: mutated census exits %d, %s reports [FAIL]"
                  % (label, r.returncode, primary))
            for l in named:
                print("        %s" % l)
        # The shipped file must be byte-identical to what we started from.
        if open(here).read() != src:
            print("  [FAIL] the shipped census file changed during "
                  "mutation-test -- a gate that edits itself while being "
                  "tested cannot be trusted afterwards.")
            rc = 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("  mutation-test %s" % ("PASSED" if rc == 0 else "FAILED"))
    return rc


def main(argv):
    if "--self-test" in argv:
        return self_test()
    if "--mutation-test" in argv:
        return mutation_test()
    objdump = find_tool(OBJDUMP_CANDIDATES)
    if not objdump:
        die("no objdump found; the census did not run, and a check that did not run "
            "is not a pass")
    nm = find_tool(NM_CANDIDATES)
    pre_nm = None
    allow = False
    no_sh = False
    req = None
    bins = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--nm":
            i += 1; pre_nm = argv[i]
        elif a == "--allow-unguarded":
            allow = True
        elif a == "--require-no-shadowed":
            no_sh = True
        elif a == "--require-zero":
            i += 1
            req = [c.strip() for c in argv[i].split(",") if c.strip()]
        else:
            bins.append(a)
        i += 1
    if not bins:
        die("usage: isa-census.py [--nm FILE] [--allow-unguarded] "
            "[--require-no-shadowed] BINARY...\n"
            "       isa-census.py --require-zero 'A,B,C' BINARY...\n"
            "       isa-census.py --self-test\n"
            "       isa-census.py --mutation-test")
    if req is not None and no_sh:
        die("--require-no-shadowed belongs to attribution mode; --require-zero "
            "already counts island-shadowed must-be-absent instructions as "
            "failures, so passing both would silently ignore one of them")
    print("isa-census: instructions above the Penryn floor (SSE4.1, no SSE4.2)")
    if req is not None:
        print("mode: --require-zero %s" % ",".join(req))
    if no_sh:
        print("mode: --require-no-shadowed (any instruction decoded behind an "
              "embedded-data island fails this binary)")
    print("dispatch markers: %s" % DISPATCH_MARKERS.pattern)
    rc = 0
    for b in bins:
        if not os.path.isfile(b):
            die("no such file: %s" % b)
        if req is not None:
            rc |= require_zero(b, objdump, nm, req, pre_nm=pre_nm)
        else:
            rc |= census(b, objdump, nm, pre_nm=pre_nm, allow_unguarded=allow,
                         no_shadowed=no_sh)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
