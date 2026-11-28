#!/usr/bin/env python3
"""
00-webkit-avx.py — make oven-sh/WebKit's MacroAssemblerX86_64.cpp support
x86_64 Macs WITHOUT AVX (e.g. MacPro3,1 / Penryn-era Macs running Mavericks).

Upstream Darwin code assumed "all x86_64 Macs have AVX": collectCPUFeatures()
hardcoded s_avxCheckState = Set, the base Masm probe trampoline was built with
vmovaps unconditionally, and probe() always picked that trampoline. On a Mac
with no AVX that means SIGILL (vmovq/vmovddup) at reply time in the JSC probe.

This patch:
  - drop the #if OS(DARWIN) AVX hardcode so Darwin runs the real CPUID+XCR0
    probe (with readXCR0() unguarded),
  - unguard the movaps XMM save/restore macros and ctiMasmProbeTrampolineAVX
    decl so both trampolines exist on Darwin,
  - probe(): dispatch on supportsAVX() on every platform,
  - define the base (movaps/SSE) trampoline AND the AVX (vmovaps) one, like
    Linux/Windows, selected at runtime by supportsAVX().

Idempotent: applying twice is a no-op; final invariants are verified.
"""
import sys
import pathlib

def find_seq(lines, seq, start=0):
    n = len(seq)
    for i in range(start, len(lines) - n + 1):
        if lines[i:i + n] == seq:
            return i
    return -1

def find_strip_seq(lines, seq, start=0):
    n = len(seq)
    for i in range(start, len(lines) - n + 1):
        if [l.strip() for l in lines[i:i + n]] == seq:
            return i
    return -1

def replace(lines, seq, repl, strip=False):
    i = find_strip_seq(lines, seq) if strip else find_seq(lines, seq)
    if i < 0:
        return lines, 0
    return lines[:i] + repl + lines[i + len(seq):], 1

p = pathlib.Path(sys.argv[1])
lines = p.read_text().splitlines()
applied = 0

# 1) Darwin AVX hardcode in collectCPUFeatures: drop the #if OS(DARWIN)
#    /#else/#endif so the CPUID+XCR0 body runs on Darwin too.
GATED = ["#if OS(DARWIN)", "s_avxCheckState = CPUIDCheckState::Set;", "#else"]
i = find_strip_seq(lines, GATED)
if i >= 0:
    j = i + len(GATED)
    while j < len(lines) and not lines[j].strip().startswith("#endif"):
        j += 1
    if j >= len(lines):
        print("ERROR: no #endif after Darwin AVX hardcode", file=sys.stderr)
        sys.exit(1)
    lines = lines[:i] + lines[i + len(GATED):j] + lines[j + 1:]
    applied += 1

# 2) unguard readXCR0() so the CPUID body compiles on Darwin.
RUN_GUARD = ["#if !OS(DARWIN)", "static inline uint64_t readXCR0()"]
i = find_seq(lines, RUN_GUARD)
if i >= 0:
    j = i + 1
    while j < len(lines) and not lines[j].strip().startswith("#endif"):
        j += 1
    if j >= len(lines):
        print("ERROR: no #endif after readXCR0", file=sys.stderr)
        sys.exit(1)
    lines = lines[:i] + lines[i + 1:j] + lines[j + 1:]
    applied += 1

# 3) Darwin compiles the base (SSE) trampoline too now: unguard the movaps
#    XMM save/restore macros (they were only defined on !OS(DARWIN)).
MOVAPS_GUARD_HEAD = ["#if !OS(DARWIN)", "#define PROBE_XMM_SAVE_MOVAPS \\"]
i = find_strip_seq(lines, MOVAPS_GUARD_HEAD)
if i >= 0:
    j = i + 1
    while j < len(lines) and not lines[j].strip().startswith("#endif"):
        j += 1
    if j >= len(lines) or not lines[j].strip().startswith("#endif"):
        print("ERROR: unmatched #endif after MOVAPS macros", file=sys.stderr)
        sys.exit(1)
    lines = lines[:i] + lines[i + 1:j] + lines[j + 1:]
    applied += 1

# 4) ctiMasmProbeTrampolineAVX is now referenced on Darwin: unguard its decl.
AVX_DECL_GUARD = [
    "#if !OS(DARWIN)",
    "JSC_DECLARE_NOEXCEPT_JIT_OPERATION(ctiMasmProbeTrampolineAVX, void, ());",
    "JSC_ANNOTATE_JIT_OPERATION_PROBE(ctiMasmProbeTrampolineAVX);",
    "#endif",
]
lines, c = replace(lines, AVX_DECL_GUARD, AVX_DECL_GUARD[1:3])
applied += c

# 4) probe(): pick the trampoline by supportsAVX() on every platform.
PROBE_DARWIN = [
    "#if OS(DARWIN)",
    "    move(TrustedImmPtr(reinterpret_cast<void*>(ctiMasmProbeTrampoline)), RegisterID::eax);",
    "#else",
    "    if (supportsAVX())",
    "        move(TrustedImmPtr(reinterpret_cast<void*>(ctiMasmProbeTrampolineAVX)), RegisterID::eax);",
    "    else",
    "        move(TrustedImmPtr(reinterpret_cast<void*>(ctiMasmProbeTrampoline)), RegisterID::eax);",
    "#endif",
]
PROBE_DISPATCH = [
    "    if (supportsAVX())",
    "        move(TrustedImmPtr(reinterpret_cast<void*>(ctiMasmProbeTrampolineAVX)), RegisterID::eax);",
    "    else",
    "        move(TrustedImmPtr(reinterpret_cast<void*>(ctiMasmProbeTrampoline)), RegisterID::eax);",
]
lines, c = replace(lines, PROBE_DARWIN, PROBE_DISPATCH)
applied += c

# 5) Trampolines: Darwin no longer maps the base trampoline to the vmovaps
#    version; define the movaps (SSE) base + the AVX one like Linux/Windows.
VMOV_ONLY = [
    "#if OS(DARWIN)",
    "// On macOS, all x86_64 CPUs support AVX. Use vmovaps unconditionally.",
    "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampoline, PROBE_XMM_SAVE_VMOVAPS, PROBE_XMM_RESTORE_VMOVAPS,",
    "    ctiMasmProbeTrampolineCopyLoop, ctiMasmProbeTrampolineProbeStateIsSafe, ctiMasmProbeTrampolineRestoreRegisters)",
    "#else",
    "// On Linux/Windows, AVX may not be available. Provide two trampolines:",
    "// - ctiMasmProbeTrampoline: uses movaps (SSE, always available on x86_64)",
    "// - ctiMasmProbeTrampolineAVX: uses vmovaps (requires AVX)",
    "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampoline, PROBE_XMM_SAVE_MOVAPS, PROBE_XMM_RESTORE_MOVAPS,",
    "    ctiMasmProbeTrampolineCopyLoop, ctiMasmProbeTrampolineProbeStateIsSafe, ctiMasmProbeTrampolineRestoreRegisters)",
    "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampolineAVX, PROBE_XMM_SAVE_VMOVAPS, PROBE_XMM_RESTORE_VMOVAPS,",
    "    ctiMasmProbeTrampolineAVXCopyLoop, ctiMasmProbeTrampolineAVXProbeStateIsSafe, ctiMasmProbeTrampolineAVXRestoreRegisters)",
    "#endif",
]
BOTH_TRAMPOLINES = [
    "// On Darwin, x86_64 AVX is not guaranteed (e.g. old Xeons). Match the",
    "// Linux/Windows layout: a movaps (SSE, always available) trampoline plus an",
    "// AVX vmovaps trampoline, selected at runtime by supportsAVX().",
    "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampoline, PROBE_XMM_SAVE_MOVAPS, PROBE_XMM_RESTORE_MOVAPS,",
    "    ctiMasmProbeTrampolineCopyLoop, ctiMasmProbeTrampolineProbeStateIsSafe, ctiMasmProbeTrampolineRestoreRegisters)",
    "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampolineAVX, PROBE_XMM_SAVE_VMOVAPS, PROBE_XMM_RESTORE_VMOVAPS,",
    "    ctiMasmProbeTrampolineAVXCopyLoop, ctiMasmProbeTrampolineAVXProbeStateIsSafe, ctiMasmProbeTrampolineAVXRestoreRegisters)",
]
lines, c = replace(lines, VMOV_ONLY, BOTH_TRAMPOLINES)
applied += c

# Final invariants (also covers the already-patched / drift cases).
src = "\n".join(lines)
errs = []
if src.count("s_avxCheckState = CPUIDCheckState::Set;") != 1:
    errs.append("expected exactly one AVX Set store (the real probe)")
if "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampoline, PROBE_XMM_SAVE_MOVAPS" not in src:
    errs.append("missing movaps (SSE) trampoline for non-AVX CPUs")
if "DEFINE_PROBE_TRAMPOLINE(ctiMasmProbeTrampolineAVX, PROBE_XMM_SAVE_VMOVAPS" not in src:
    errs.append("missing AVX trampoline definition")
region = src[src.find("void MacroAssembler::probe("):src.find("void MacroAssembler::probe(") + 2000]
if "#if OS(DARWIN)" in region:
    errs.append("probe() still has an OS(DARWIN) branch")
if "if (supportsAVX())" not in region:
    errs.append("probe() does not dispatch on supportsAVX()")
if "#if !OS(DARWIN)\nJSC_DECLARE_NOEXCEPT_JIT_OPERATION(ctiMasmProbeTrampolineAVX" in src:
    errs.append("ctiMasmProbeTrampolineAVX declaration still guarded")
if "#if !OS(DARWIN)\n#define PROBE_XMM_SAVE_MOVAPS" in src:
    errs.append("MOVAPS XMM save macros still guarded")
if src.count("static inline uint64_t readXCR0()") != 1:
    errs.append("readXCR0() declaration must survive exactly once")
if "#if !OS(DARWIN)\nstatic inline uint64_t readXCR0" in src:
    errs.append("readXCR0 still guarded")
if errs:
    print("ERROR: " + "; ".join(errs), file=sys.stderr)
    sys.exit(1)
p.write_text(src + "\n")
print("patched OK (hunks applied: %d)" % applied)