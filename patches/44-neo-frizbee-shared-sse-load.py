#!/usr/bin/env python3
"""
44-neo-frizbee-shared-sse-load.py -- move one pure-SSE helper out of a module
                                    that patch 42 gates away.

THE PROBLEM
===========
Patch 42 makes `mod avx;` compile only when the target CPU has AVX, which is
what removes the ~88.5k VEX instructions from libfff_c.dylib. Doing that
exposes one cross-module reference that upstream did not intend to be load
bearing:

    smith_waterman/backend/sse.rs:439
        unsafe { Self(super::avx::load_partial_m128i(data, start, len)) }

`sse.rs`'s 16-lane vector type borrows its partial loader from the AVX module,
so gating `mod avx;` removes a function the SSE path needs and the crate stops
compiling. The compiler found this; the fix is not to un-gate anything.

WHY MOVING IS CORRECT AND NOT A WORKAROUND
===========================================
`load_partial_m128i` is not AVX code that happens to be reachable. Read it
(avx.rs:126-160) and it is baseline SSE2 throughout:

    _mm_setzero_si128  _mm_loadl_epi64  _mm_loadu_si128
    _mm_set_epi64x     _mm_and_si128    _mm_srli_si128

and its only callee is `load_partial_safe`, which `sse.rs` ALREADY DEFINES at
its own line 93. So the helper is an SSE helper filed under the wrong module,
and `sse.rs` is where both its caller and its callee already live. Moving it
puts the code in the module that is always compiled on x86_64, so the SSE path
gets exactly the code it had before -- no behaviour change, and the census can
finally prove there is no AVX in the file.

The alternative -- leaving `mod avx;` compiled and gating only the AVX items
inside avx.rs -- would also silence the error, but it would keep every
`#[target_feature(enable = "avx")]` method in the crate reachable to codegen
and put the burden of proving absence back on the census. Moving one function
is the smaller, more provable change.

SCOPE IS AN EXPLICIT LIST, NOT A HEURISTIC
==========================================
This patch moves exactly the names in MOVES below. It does not try to infer
"which AVX-module functions are secretly SSE" -- that inference is what would
silently move something that really does need AVX. If upstream later adds a
second SSE->AVX reference, this patch does not find it and the build fails with
E0433, which is the correct outcome: a loud failure rather than a quiet
half-port.

Idempotent, self-verifying, refuses on drift.
"""
import os
import re
import sys

MARKER = "Mojave port (patch 44)"

# name -> (source module file, destination module file, callee to qualify,
#          the type in the destination that provides that callee)
MOVES = [
    ("load_partial_m128i", "avx.rs", "sse.rs", "load_partial_safe", "SseBytes"),
]

NOTE = ("// Mojave port (patch 44): %s was filed in the AVX backend module but is\n"
        "// pure SSE2 (see the intrinsic list in patch 44's header) and is called by\n"
        "// the SSE backend. Patch 42 gates `mod avx;` on target_feature = \"avx\", which\n"
        "// would otherwise remove a function the SSE path needs. It lives here\n"
        "// because both its caller and its callee (%s) are here.\n")


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def backend_dir(root):
    d = os.path.join(root, "src", "smith_waterman", "backend")
    if not os.path.isdir(d):
        fail("expected a smith_waterman/backend/ layout under %s" % root)
    return d


def _line_of(lines, needle):
    for i, l in enumerate(lines):
        if l.strip() == needle:
            return i
    return None


def extract_fn(lines, name):
    """Lines of `fn <name>` including its doc comment and attributes, or None.

    Brace-matched rather than pattern-matched, so a nested block inside the
    body cannot end the extraction early.
    """
    sig = re.compile(r'^(\s*)((?:pub(?:\([a-z]+\))?\s+)?(?:unsafe\s+)?)fn\s+%s\b'
                     % re.escape(name))
    start = None
    for i, l in enumerate(lines):
        if sig.match(l):
            start = i
            break
    if start is None:
        return None
    # walk back over the attribute / doc-comment prologue
    first = start
    while first - 1 >= 0:
        s = lines[first - 1].strip()
        if s.startswith("///") or s.startswith("#[") or s.startswith("#!["):
            first -= 1
        else:
            break
    depth = 0
    seen = False
    for j in range(start, len(lines)):
        depth += lines[j].count("{") - lines[j].count("}")
        if "{" in lines[j]:
            seen = True
        if seen and depth == 0:
            return first, j
    return None


def promote(root, name, src_file, dst_file, callee, callee_owner):
    d = backend_dir(root)
    sp, dp = os.path.join(d, src_file), os.path.join(d, dst_file)
    for p in (sp, dp):
        if not os.path.isfile(p):
            fail("%s not found" % p)
    S = open(sp, encoding="utf-8").read().splitlines(keepends=True)
    D = open(dp, encoding="utf-8").read().splitlines(keepends=True)

    moved = extract_fn(S, name)
    if moved is None:
        fail("no `fn %s` found in %s. Either upstream renamed or moved it, or this "
             "is not the crate the fff build compiled. Re-read the source and update "
             "this patch." % (name, src_file))
    a, b = moved
    body = S[a:b + 1]

    # The callee has to resolve in the destination module. In avx.rs it is a free
    # function; in sse.rs the equivalent is an associated fn of SseBytes, so a bare
    # call would not compile. Qualify it, and say so, rather than editing the moved
    # text behind the reader's back.
    qualified = callee_owner + "::" + callee
    if not re.search(r'impl\s+%s\b' % re.escape(callee_owner), "\n".join(D)) or \
       callee not in "\n".join(D):
        fail("%s does not define `%s`, which the moved %s calls. Refusing to guess "
             "where the destination's %s lives." % (dst_file, qualified, name, callee))
    patched = [re.sub(r'(?<![:\w])%s\s*\(' % re.escape(callee), qualified + "(", l)
                if qualified not in l else l for l in body]
    requalified = sum(1 for x, y in zip(body, patched) if x != y)

    # The call site we are fixing must exist and must still point at the old path.
    callsite = None
    for i, l in enumerate(D):
        if re.search(r'(super|crate)::[a-z_]*avx[0-9]*::%s\b' % re.escape(name), l):
            callsite = i
            break
    if callsite is None:
        fail("%s has no `%s` call site to rewrite in %s. Refusing to move a "
             "function whose only reason for moving has gone -- this patch is "
             "probably obsolete for the current upstream." % (dp, name, dst_file))

    # Insert at MODULE level. Searching backwards for the enclosing `fn` lands
    # inside the impl block, and a free `fn` inside an impl is a hard error (E0407)
    # that then also breaks every call to it (E0425). So walk back to the last
    # line that starts in column 0 -- that is the enclosing item.
    modline = None
    for i in range(callsite, -1, -1):
        s = D[i]
        if s.strip() == "":
            continue
        if not s[0].isspace():
            modline = i
            break
    if modline is None:
        fail("could not find the module-level item enclosing the %s call site in %s"
             % (name, dst_file))

    block = [NOTE % (name, qualified)] + patched

    out = []
    for i, l in enumerate(D):
        if i == modline:
            out.extend(block)
            out.append("\n")
        out.append(re.sub(r'(super|crate)::[a-z_]*avx[0-9]*::%s\b' % re.escape(name),
                          name, l))
    open(dp, "w", encoding="utf-8").write("".join(out))

    # Source module keeps using it too, so give it an import.
    S2 = open(sp, encoding="utf-8").read().splitlines(keepends=True)
    if S2[a:b + 1] != body:
        fail("%s changed underneath the move (expected %r at %d-%d, found %r)"
             % (sp, body[0].strip(), a + 1, b + 1, "".join(S2[a:b + 1])[:60]))
    del S2[a:b + 1]
    if not re.search(r'use\s+super::sse::%s\b' % re.escape(name), "\n".join(S2)):
        last = None
        for i, l in enumerate(S2):
            if l.startswith("use "):
                last = i
        if last is None:
            fail("%s has no `use` line to anchor an import on" % sp)
        S2.insert(last + 1, "use super::sse::%s;\n" % name)
    open(sp, "w", encoding="utf-8").write("".join(S2))
    return len(body), requalified


def verify(root, name, callee, callee_owner):
    d = backend_dir(root)
    sp = os.path.join(d, "avx.rs")
    dp = os.path.join(d, "sse.rs")
    S = open(sp, encoding="utf-8").read()
    D = open(dp, encoding="utf-8").read()
    blob = S + D
    if MARKER not in blob:
        fail("self-verify failed: marker missing")
    if re.search(r'(super|crate)::[a-z_]*avx[0-9]*::%s\b' % re.escape(name), blob):
        fail("self-verify failed: %s is still reached through the AVX module" % name)
    defs = len(re.findall(r'^[\s]*pub\(crate\)[\s]+unsafe[\s]+fn[\s]+%s\b'
                          % re.escape(name), blob, re.M))
    if defs != 1:
        fail("self-verify failed: expected exactly 1 definition of %s, found %d "
             "(the move must not duplicate it)" % (name, defs))
    if ("fn %s" % name) not in D:
        fail("self-verify failed: %s is not defined in sse.rs" % name)
    if not re.search(r'use\s+super::sse::%s\b' % re.escape(name), S):
        fail("self-verify failed: avx.rs does not import %s from sse.rs" % name)
    # It must be a module-level item, not stranded inside an impl block. A `fn`
    # nested in an impl is E0407 and takes its callers down with it.
    for i, l in enumerate(D.splitlines()):
        if re.match(r'\s*pub\(crate\) unsafe fn %s\b' % re.escape(name), l):
            if l[0].isspace():
                fail("self-verify failed: %s is defined at %d inside an indented "
                     "block (indent %r); it must be a module-level item"
                     % (name, i + 1, len(l) - len(l.lstrip())))
            break
    # And its callee must resolve, which is the other thing that just broke.
    if callee_owner + "::" + callee not in D:
        fail("self-verify failed: the moved %s still calls `%s` unqualified, but "
             "sse.rs defines that as an associated fn of %s. It will not compile."
             % (name, callee, callee_owner))
    return True


def main():
    if len(sys.argv) != 2:
        fail("usage: 44-neo-frizbee-shared-sse-load.py <neo_frizbee crate root>")
    root = sys.argv[1]
    if not os.path.isdir(os.path.join(root, "src")):
        fail("%s does not look like a neo_frizbee checkout (no src/)" % root)

    done, already = [], 0
    for name, src, dst, callee, owner in MOVES:
        if MARKER in open(os.path.join(backend_dir(root), dst),
                          encoding="utf-8").read():
            verify(root, name, callee, owner)
            already += 1
            continue
        n, rq = promote(root, name, src, dst, callee, owner)
        verify(root, name, callee, owner)
        done.append((name, n, rq, callee, owner))

    if not done:
        print("44-neo-frizbee-shared-sse-load: already applied (%d function(s))"
              % already)
        return 0
    for name, n, rq, callee, owner in done:
        print("44-neo-frizbee-shared-sse-load: moved %s (%d lines) into the SSE "
              "backend so it survives patch 42's AVX gate" % (name, n))
        if rq:
            print("  %d call site(s) to `%s` qualified as %s::%s, because sse.rs "
                  "defines it as an associated fn rather than a free one"
                  % (rq, callee, owner, callee))
    return 0


if __name__ == "__main__":
    sys.exit(main())