#!/usr/bin/env python3
"""
42-neo-frizbee-avx-compile-gate.py -- make the AVX backends disappear from the
                                   Mavericks build instead of proving they are safe.

THE PROBLEM
===========
Rebuilding fff with -Ctarget-cpu=penryn cut the unguarded-VEX count from
151,226 to 89,420 but did not eliminate it. 88,526 of the survivors are inside
neo_frizbee::matcher::backend::algo11::MatcherImpl, and the census CANNOT decide
whether they are reachable:

  * They are genuinely unreachable on a Penryn. src/matcher/mod.rs selects the
    backend at runtime --
        if MatcherAVX512::is_available() { ... }
        if MatcherAVX::is_available()    { ... }
        if MatcherSSE::is_available()    { ... }
        ... MatcherBackend::Scalar(...)
    -- and impl_specialized! attaches #[target_feature(enable = "avx")] to each
    backend method. A Penryn takes the SSE or Scalar path and never enters the
    AVX instantiation.
  * But "genuinely unreachable" is not a verdict a census can produce from a
    symbol table, because the Rust mangling hashes the generic parameters
    (`MatcherImpl<...NtNtNtNt...>`). The name does not say whether the
    instantiation is the AVX one or the SSE one.

So there were three ways out. Only one is honest:

  A. Add `neo_frizbee` to DISPATCH_MARKERS.      <- REJECTED
     The crate name says nothing about WHICH MatcherImpl is which, so this
     waives the VEX in all of them, AVX and SSE alike, and would do the same to
     every future binary containing this crate. It converts "I read the source
     and it looks dispatched" into a permanent, unaudited exemption.

  B. Certify it in prose.                       <- REJECTED
     Same objection, weaker: a README cannot be re-checked by a script.

  C. Delete the code.                           <- THIS PATCH
     Make the AVX backends not compile when the target CPU has no AVX, so the
     instructions are not in the file. Then the census reports what it can
     actually prove, and no exemption is needed anywhere.

WHY TARGET_FEATURE AND NOT A CARGO FEATURE
==========================================
neo_frizbee exposes no feature to disable its SIMD backends ([features] is just
std / match_end_col / safe_read / serde), and the backends are gated only on
`#[cfg(target_arch = "x86_64")]` -- never on `target_feature`. With patch 41
setting -Ctarget-cpu=penryn, `cfg(target_feature = "avx")` is FALSE, so the whole
AVX and AVX-512 surface compiles away and the SSE + Scalar backends remain.

THE TRADE, STATED PLAINLY
========================
A Penryn is unaffected -- it was going to take the SSE/Scalar path regardless.
The cost falls on machines that DO have AVX: this dylib no longer offers an
AVX path, because it was compiled without one. fff search will be slower there
and remains correct. That is the same bargain as sha2's `force-soft` in patch 40:
give up speed everywhere rather than rely on one argument in one place.

WHAT THE CENSUS WILL AND WILL NOT SHOW AFTERWARDS
=================================================
It will show the neo_frizbee VEX gone. It will NOT go back to zero if aho-
corasick's SlimAVX2/FatAVX2 or blake3's _avx512 variants remain; those are named
in ways DISPATCH_MARKERS already recognises and are genuinely gated by
is_x86_feature_detected!(). Those stay as "dispatched", not as an exemption.

Idempotent and self-verifying. Refuses to guess if upstream reshapes the file.
"""
import os
import re
import sys

MARKER = "Mojave port (patch 42)"
GATED = '#[cfg(target_feature = "avx")]'

OLD_CFG = '#[cfg(target_arch = "x86_64")]'
NEW_CFG = '#[cfg(all(target_arch = "x86_64", target_feature = "avx"))]'

# The note dropped above the first rewritten gate, so a reader of the vendored
# tree learns why it differs from upstream.
NOTE = ("// Mojave port (patch 42): AVX/AVX-512 backends are compiled only when the\n"
        "// *target* CPU has AVX. With -Ctarget-cpu=penryn they vanish entirely, which\n"
        "// removes ~88.5k VEX instructions from libfff_c.dylib. Upstream gates them on\n"
        "// target_arch alone because it wants them present for runtime dispatch on\n"
        "// modern CPUs; we prefer the instruction to not be in the file at all.\n")


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def _item_end(lines, i):
    """Last line index (inclusive) of the item that starts at line i.

    Getting this wrong is silent and destructive, because the caller SPLITS the
    span it returns. An earlier version stopped only at `;`/`}`, which let a
    single-line `use` run past its blank line and swallow the next item; the
    split then re-emitted that swallowed item a second time, producing a
    duplicate `type LiteralAVX512` and a tree that neither matches upstream nor
    compiles. So:

      * a blank line always ends an item;
      * brace/paren depth, not a trailing `;`, decides where an item ends, so
        that `;` inside a function body cannot truncate a block-shaped item;
      * the FIRST line is termination-checked too, so a one-line item is one
        line long and not one-and-a-bit.
    """
    j = i
    depth = 0
    while j < len(lines) and j - i < 60:
        s = lines[j].strip()
        if j > i and s == "":
            break
        depth += s.count("{") - s.count("}") + s.count("(") - s.count(")")
        if depth <= 0:
            return j
        j += 1
    return min(j - 1, len(lines) - 1) if j > i else min(i, len(lines) - 1)


def _item_text(lines, i):
    return " ".join(l.strip() for l in lines[i:_item_end(lines, i) + 1])


def _is_avx_name(name):
    """Does this imported name refer to an AVX/AVX-512 backend?"""
    return bool(re.search(r'AVX', name))


def _split_mixed_use(block):
    """Split `use p::{AVX_A, SSE_B};` into an AVX half and a non-AVX half.

    Necessary, not cosmetic. Upstream writes several imports that name BOTH the
    AVX and the SSE backends in one statement:

        #[cfg(target_arch = "x86_64")]
        use backend::{BackendAVX, BackendAVX512, BackendAVXU8, BackendSSE, BackendSSEU8};

    Gating that statement whole -- the obvious reading of "gate the AVX code" --
    also removes BackendSSE and BackendSSEU8, which the SSE type aliases two
    lines down still refer to. That is not a lint, it is 14 compile errors, and
    the SSE path is precisely the path the T9300 takes. So the names have to be
    separated before either gate can be applied.

    Returns (avx_stmt, keep_stmt) or None if this is not a mixed `use` list.
    """
    txt = "".join(block)
    m = re.match(r'(\s*)use\s', txt)
    if not m or "{" not in txt or "}" not in txt:
        return None
    o, c = txt.index("{"), txt.rindex("}")
    head, tail = txt[:o + 1], txt[c:]
    names = [n.strip() for n in txt[o + 1:c].replace("\n", " ").split(",")
             if n.strip()]
    avx = [n for n in names if _is_avx_name(n)]
    keep = [n for n in names if not _is_avx_name(n)]
    if not avx or not keep:
        return None
    return (head + ", ".join(avx) + tail,
            head + ", ".join(keep) + tail)


def _statement_is_avx(line):
    """An `if <Something>AVX...::is_available()` dispatch check."""
    s = line.strip()
    return s.startswith("if ") and "avx" in s.lower() and "::is_available()" in s


def _item_is_avx(lines, i):
    """Does the item governed by the cfg on line i mention AVX?

    `i` is the GATE's index, not the item's -- every caller has a gate in hand.
    Getting that off by one silently reduces the check to "does the gate itself
    mention AVX", which is always false, which makes a reverted gate
    undetectable. The stale-site detector in main() depends on this.
    """
    return "avx" in _item_text(lines, i + 1).lower()


def rewrite(src):
    """Three edits, all mechanical:

    1. an x86_64-only gate in front of a `use` list that mixes AVX and non-AVX
       names is SPLIT into two imports, one per feature level;
    2. an x86_64-only gate in front of an all-AVX item becomes an
       x86_64-and-AVX gate;
    3. an AVX dispatch `if` statement gets a statement-level cfg, because it sits
       *inside* a block that is still needed for the SSE/Scalar path.
    """
    lines = src.splitlines(keepends=True)
    out, gates, stmts, splits = [], [], [], []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        bare = line.strip()

        if bare in (OLD_CFG, NEW_CFG):
            end = _item_end(lines, i + 1)
            block = lines[i + 1:end + 1]
            indent = line[:len(line) - len(line.lstrip())]
            split = _split_mixed_use(block)
            if split:
                avx_stmt, keep_stmt = split
                out.append(indent + NEW_CFG + "\n" + avx_stmt)
                out.append(indent + OLD_CFG + "\n" + keep_stmt)
                gates.append("split")
                splits.append(avx_stmt.split("{")[0].strip())
                i = end + 1
                continue
            if "avx" in " ".join(b.strip() for b in block).lower():
                if bare == OLD_CFG:
                    out.append(indent + NEW_CFG + "\n")
                    gates.append(bare)
                else:
                    out.append(line)
                i += 1
                continue
            out.append(line)
            i += 1
            continue

        if _statement_is_avx(line) and not (i > 0 and GATED in lines[i - 1]):
            indent = line[:len(line) - len(line.lstrip())]
            out.append(indent + GATED + "\n")
            stmts.append(bare)
        out.append(line)
        i += 1
    return "".join(out), gates, stmts, splits


def verify(text, path):
    if MARKER not in text:
        fail("self-verify failed: marker missing")
    # Two legal shapes for an avx gate, and nothing else:
    #   #[cfg(all(target_arch = "x86_64", target_feature = "avx"))]  item gate
    #   #[cfg(target_feature = "avx")]                                statement gate
    # The second sits inside a block that is already x86_64-only, so it needs no
    # arch pin -- demanding one would reject correct output.
    for m in re.finditer(r'#\[cfg\(([^\n]*?)\)\]', text):
        body = m.group(1)
        if "target_feature" not in body or "avx" not in body.lower():
            continue
        if body.strip() == 'target_feature = "avx"':
            continue
        if 'target_arch = "x86_64"' not in body:
            fail("self-verify failed: an avx gate in %s is neither a bare statement "
                 "gate nor an arch-pinned item gate: %s" % (path, body))
    # And there must be at least one gate, or nothing was done.
    if NEW_CFG not in text:
        fail("self-verify failed: no avx compile gate found in %s" % path)

    # The failure this catches: an import that names BOTH an AVX and a non-AVX
    # backend cannot sit behind a single feature gate, because whichever way it
    # is gated, one half of the SSE/Scalar path loses its name. This walks every
    # remaining mixed list and refuses to accept it under ANY avx gate.
    ls = text.splitlines()
    for j, ln in enumerate(ls):
        if not _split_mixed_use(ls[j:_item_end(ls, j) + 1]):
            continue
        gate = ls[j - 1].strip() if j else "(none)"
        if "target_feature" in gate and "avx" in gate.lower():
            fail("self-verify failed: %s:%d still mixes AVX and non-AVX names "
                 "behind an avx gate -- %r" % (path, j + 1, ln.strip()))

    # Structural invariant: a split must never duplicate a declaration. This is
    # the check that would have caught the swallowed-item bug above on the first
    # run instead of the second. Cheap, and independent of what we edited.
    seen = {}
    for j, ln in enumerate(ls):
        m = re.match(r'\s*(?:pub(?:\(crate\))?\s+)?type\s+([A-Za-z_]\w*)\s*=', ln)
        if not m:
            continue
        name = m.group(1)
        if name in seen:
            fail("self-verify failed: %s declares type %s twice (lines %d and %d). "
                 "A rewritten import must not re-emit the item that followed it."
                 % (path, name, seen[name], j + 1))
        seen[name] = j + 1
    return True


def main():
    if len(sys.argv) != 2:
        fail("usage: 42-neo-frizbee-avx-compile-gate.py <neo_frizbee crate root>")
    root = sys.argv[1]
    src_dir = os.path.join(root, "src")
    if not os.path.isdir(src_dir):
        fail("%s does not look like a neo_frizbee checkout (no src/)" % root)

    total = 0
    already = 0
    touched = []
    for dirpath, _dirnames, filenames in os.walk(src_dir):
        for fn in sorted(filenames):
            if not fn.endswith(".rs"):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            if MARKER in text:
                # A marker is NOT proof. If someone reverted one gate inside an
                # otherwise-marked file, treating it as "already applied" would
                # pass a half-applied tree. This MUST use the same predicates as
                # rewrite(), or it will not notice what rewrite() would fix.
                ls = text.splitlines()
                stale = []
                for j, ln in enumerate(ls):
                    if ln.strip() == OLD_CFG:
                        if _split_mixed_use(ls[j + 1:_item_end(ls, j + 1) + 1]):
                            stale.append("unsplit mixed use list %r"
                                         % ls[j + 1].strip())
                        elif _item_is_avx(ls, j):
                            stale.append("gate before %r" % ls[j + 1].strip())
                    if _statement_is_avx(ln) and not (j > 0 and GATED in ls[j - 1]):
                        stale.append("ungated dispatch %r" % ln.strip())
                if stale:
                    fail("%s carries the patch marker but still has %d ungated "
                         "AVX site(s), e.g. %r. Half-applied: refusing to continue."
                         % (os.path.relpath(path, root), len(stale), stale[0]))
                already += 1
                continue
            new, gates, stmts, splits = rewrite(text)
            if not gates and not stmts:
                continue
            # Put the explanatory note above the first rewritten gate in the file.
            new = new.replace(NEW_CFG, NOTE + NEW_CFG, 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new)
            total += len(gates) + len(stmts)
            touched.append((os.path.relpath(path, root), len(gates), len(stmts),
                            len(splits)))
            verify(open(path, "r", encoding="utf-8").read(), path)

    if total == 0:
        # Zero edits is only legitimate on a tree that is already gated. Guard
        # against confusing "already done" with "upstream moved": the marker is
        # present in the first case and absent in the second.
        if already:
            print("42-neo-frizbee-avx-compile-gate: already applied "
                  "(%d file(s) carry the marker)" % already)
            return 0
        fail("no `#[cfg(target_arch = \"x86_64\")]` gate governing an avx item was "
             "found under %s.\nRefusing to declare success on zero edits: either "
             "upstream restructured the backends, or this crate is not the one the "
             "fff build compiled. Re-read the source and update this patch."
             % src_dir)

    print("42-neo-frizbee-avx-compile-gate: %d site(s) now require "
          'target_feature = "avx"' % total)
    for rel, gates, stmts, splits in touched:
        print("  %-42s gates=%-3d stmts=%-3d split-imports=%d"
              % (rel, gates, stmts, splits))
    return 0


if __name__ == "__main__":
    sys.exit(main())