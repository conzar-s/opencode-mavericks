#!/usr/bin/env python3
"""
33-webkit-simdutf-keep-fallback.py — keep simdutf's scalar fallback kernel.

THE BUG THIS FIXES (found by the first real T9300 run of kit probe 6/7:
"2 SMOKE TESTS FAILED", String.prototype.toWellFormed returning uninitialized
memory; corpus byte count 18866534 instead of 18910874).

WTF vendors simdutf as one amalgamated header. On x86-64 it enables three
implementations -- icelake (AVX-512), haswell (AVX2) and westmere (SSE4.2) --
each guarded by a `target(...)` attribute, and then decides whether the scalar
`fallback` kernel is needed from this rule (simdutf_impl.cpp.h):

    #ifndef SIMDUTF_IMPLEMENTATION_FALLBACK
      #if SIMDUTF_CAN_ALWAYS_RUN_*            // any arch that can just run
        #define SIMDUTF_IMPLEMENTATION_FALLBACK 0
      #else
        #define SIMDUTF_IMPLEMENTATION_FALLBACK 1
      #endif
    #endif

This port compiles with `-march=nehalem`, and nehalem *is* SSE4.2, so
`__SSE4_2__` is defined and `SIMDUTF_CAN_ALWAYS_RUN_WESTMERE` is 1. The rule
therefore compiles the scalar fallback OUT and leaves only icelake/haswell/
westmere. A Core 2 Duo (T9300) has none of those, so at runtime
`detect_best_supported()` matches nothing and `simdutf::` lands on
`unsupported_implementation` -- which returns false for every validate_*,
0 for every length/conversion, `error_code::OTHER` for every *_with_errors,
and, worst, silently writes NOTHING for to_well_formed_utf16.

That last one is the visible failure: WTF::toWellFormedUTF16 (StringCommon.cpp)
hands `to_well_formed_utf16` an uninitialized `Vector<char16_t>` buffer, gets
no writes at all, and String.prototype.toWellFormed returns stack garbage.
isWellFormedUTF16 returns false unconditionally, so every 16-bit string takes
that path. `utf8_length_from_utf16le` returning 0 is why the corpus came out
44340 bytes short.

Note what this is NOT: it is not a per-caller problem. Patches 29-32 rewire
bun's own 11 call sites, and patch 29 asserts that "WebKit's own simdutf
callers already fall back defensively and need no change". That assertion is
false -- WTF has 35 unrewired simdutf:: calls across UTF8Conversion.cpp,
StringImpl.cpp, StringCommon.cpp and Base64.cpp, and they sit underneath
nearly every JSC string operation. Reimplementing the fallback a 36th time in
bun would fix atob/btoa and leave toWellFormed, TextDecoder and JSON alone.

The fix is one define, restoring what simdutf's own comment two lines above
promises: "The simdutf users should still have the fallback kernel. It is
slower, but it should run everywhere." The runtime detector is upstream code
and already prefers the best match -- icelake, then haswell, then westmere,
then fallback -- so an SSE4.2+ CPU still gets the same westmere/haswell code
it gets today (zero cost), and only a CPU with none of the three now resolves
to the scalar kernel instead of to a stub that returns zeroes.

Verified on the build host with the lever this fix creates: before it,
`SIMDUTF_FORCE_IMPLEMENTATION=fallback` resolves to the unsupported singleton
and reproduces the T9300 failure byte for byte (2 smoke failures, corpus
18866534 bytes); after it, the same env var runs the real scalar kernel and
must produce the westmere reference hash 7011811abb470a0d over all 236464
records.

Idempotent: applying twice is a no-op; the forced define is the invariant.
"""
import sys
import pathlib

# The decision block the fix overrides. Pinned verbatim, all continuations
# included -- if simdutf is ever re-vendored with different whitespace the
# patch refuses rather than guessing.
DECISION = [
    '// Default Fallback to on unless a builtin implementation has already been',
    '// selected.',
    '#ifndef SIMDUTF_IMPLEMENTATION_FALLBACK',
]

MARKER = 'Mojave port: force simdutf\'s scalar fallback kernel'

FORCE = [
    '// ' + MARKER + '.',
    '//',
    "// -march=nehalem makes __SSE4_2__ defined, so simdutf sets",
    '// SIMDUTF_CAN_ALWAYS_RUN_WESTMERE and its "any arch that can just run"',
    '// rule below compiles the scalar fallback OUT. Runtime dispatch on an',
    '// SSE4.1-and-older CPU (Core 2 / Penryn) then matches none of',
    '// icelake/haswell/westmere and lands on unsupported_implementation,',
    '// whose to_well_formed_utf16 writes nothing at all into the buffer',
    '// WTF hands it -- String.prototype.toWellFormed returns uninitialized',
    '// memory. Keep the kernel: the detector still prefers the best',
    '// available implementation, so SSE4.2+ CPUs are unaffected.',
    '#define SIMDUTF_IMPLEMENTATION_FALLBACK 1',
    '',
]

# What the file must still look like for the fix to be meaningful. Checked
# after patching so the patch cannot silently succeed on a tree where the
# override would have no effect.
INVARIANTS = [
    ('the scalar kernel is still emitted under an #if', '#if SIMDUTF_IMPLEMENTATION_FALLBACK'),
    ('westmere still advertises SSE4.2 to the runtime detector',
     'internal::instruction_set::SSE42'),
    ('the fallback kernel still requires no CPU features',
     'simdutf::implementation("fallback", "Generic fallback implementation",'),
    ('dispatch still consults the runtime detector',
     'detect_best_supported_implementation_on_first_use'),
]


def fail(msg):
    sys.stderr.write(f"33-webkit-simdutf-keep-fallback.py: {msg}\n")
    return 2


def verify(lines, path):
    """Re-derive the postconditions from the file itself."""
    text = '\n'.join(lines)

    for what, needle in INVARIANTS:
        if needle not in text:
            return fail(f"{path}: invariant broken after patch: {what} "
                        f"(expected {needle!r})")

    # The override has to land before the #ifndef it is meant to satisfy,
    # otherwise the define is dead and the fix does nothing.
    try:
        force_at = next(i for i, l in enumerate(lines) if l.startswith('#define SIMDUTF_IMPLEMENTATION_FALLBACK'))
        guard_at = lines.index('#ifndef SIMDUTF_IMPLEMENTATION_FALLBACK')
    except StopIteration:
        return fail(f"{path}: the SIMDUTF_IMPLEMENTATION_FALLBACK override is missing")
    if force_at > guard_at:
        return fail(f"{path}: the override at line {force_at + 1} is shadowed by "
                    f"the '#ifndef' at line {guard_at + 1}")

    return 0


def main():
    if len(sys.argv) != 2:
        return fail("usage: 33-webkit-simdutf-keep-fallback.py "
                    "<Source/WTF/wtf/simdutf/simdutf_impl.cpp.h>")

    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        return fail(f"missing {path}")

    lines = path.read_text().splitlines()

    # Already applied? The marker is the idempotence invariant, and we
    # re-verify rather than trusting it, so a hand-mangled file is caught.
    if any(MARKER in l for l in lines):
        rc = verify(lines, path)
        if rc == 0:
            sys.stdout.write(f"{path}: already patched — OK "
                             f"(scalar fallback kernel forced on)\n")
        return rc

    n = len(DECISION)
    idx = next((i for i in range(len(lines) - n + 1)
                if lines[i:i + n] == DECISION), -1)
    if idx == -1:
        return fail(f"{path}: pinned simdutf fallback decision block not found; "
                    f"simdutf was re-vendored -- re-pin before patching")

    lines = lines[:idx] + FORCE + lines[idx:]

    rc = verify(lines, path)
    if rc != 0:
        return rc

    path.write_text('\n'.join(lines) + '\n')
    sys.stdout.write(f"{path}: patched (SIMDUTF_IMPLEMENTATION_FALLBACK forced to 1; "
                     f"icelake/haswell/westmere still preferred when present)\n")
    return 0


if __name__ == '__main__':
    sys.exit(main())
