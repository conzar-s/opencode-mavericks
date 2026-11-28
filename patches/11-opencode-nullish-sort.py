#!/usr/bin/env python3
"""
11-opencode-nullish-sort.py — nullish-safe environment-reference sort
(backport of a runtime crash fix, independent of the Mavericks work).

On project data whose reference `name` failed to resolve (entries carrying
undefined fields), `toSorted((a, b) => a.name.localeCompare(b.name))` throws
`TypeError: undefined is not an object (evaluating 'a.name')` at init and on
every prompt, killing the session. Compare with nullish fallbacks and drop
entries without a usable name before rendering.

TARGETS
=======
Discovered by path CANDIDATE LIST, because the file moved between revisions:

  reference sort   packages/core/src/reference/guidance.ts     (v1)
                   packages/core/src/reference/instructions.ts (v2)
  prompt sort      packages/opencode/src/session/system.ts     (v1 only)

The v1 `system.ts` sort was REMOVED upstream in v2 (SystemPrompt is now a small
template with no reference enumeration), so on v2 that target is legitimately
absent. That is reported as OBSOLETE -- never as a silent skip. See below for
why the distinction matters.

WHY THIS PATCH REQUIRES AT LEAST ONE LIVE TARGET
=================================================
The previous version did `if not p.exists(): print("SKIP"); return`. That made
"upstream deleted or renamed this file" indistinguishable from "already
patched" and from "never applied" -- all three exited 0 silently. If a future
revision renames the file again, the crash fix would quietly stop being applied
and nothing would say so. Same failure class as the `if (!raw) continue` in
build.ts and the unset-env skip in the orchestrator.

So: every target resolves to APPLIED / ALREADY / OBSOLETE (each reported), and
if EVERY target is obsolete the patch exits non-zero. A revision that drops
every site of this bug pattern is drift we want to hear about, not absorb.

Idempotent.
"""
import sys
import pathlib

SORT_OLD = '          .toSorted((a, b) => a.name.localeCompare(b.name))\n'
SORT_NEW = ('          .toSorted((a, b) => (a?.name ?? "").localeCompare(b?.name ?? ""))\n'
            '          .filter((reference) => typeof reference?.name === "string")\n')

PROMPT_OLD = ('                  .toSorted((a, b) => a.name.localeCompare(b.name))\n'
              '                  .flatMap((reference) => [')
PROMPT_NEW = ('                  .toSorted((a, b) => (a?.name ?? "").localeCompare(b?.name ?? ""))\n'
              '                  .filter((reference) => typeof reference?.name === "string")\n'
              '                  .flatMap((reference) => [')

# (label, candidate relative paths, old anchor, new text)
TARGETS = [
    ("reference sort",
     ["packages/core/src/reference/instructions.ts",   # v2
      "packages/core/src/reference/guidance.ts"],       # v1
     SORT_OLD, SORT_NEW),
    ("prompt sort",
     ["packages/opencode/src/session/system.ts"],      # v1 only; gone in v2
     PROMPT_OLD, PROMPT_NEW),
]


def apply_target(root, label, candidates, old, new):
    """Returns 'applied' | 'already' | 'obsolete'."""
    present = [root / c for c in candidates if (root / c).exists()]
    if not present:
        print(f"OBSOLETE: {label} — none of {', '.join(candidates)} present in this revision")
        return "obsolete"
    # >1 candidate present would mean the rename left both copies behind.
    if len(present) > 1:
        print(f"ERROR: {label} — multiple candidates present: "
              f"{', '.join(str(p.relative_to(root)) for p in present)}", file=sys.stderr)
        sys.exit(1)
    p = present[0]
    rel = p.relative_to(root)
    src = p.read_text()
    if new in src:
        print(f"{label} ({rel}): already patched — OK")
        return "already"
    n = src.count(old)
    if n != 1:
        print(f"ERROR: {label} ({rel}) expected exactly one anchor; found {n}", file=sys.stderr)
        sys.exit(1)
    p.write_text(src.replace(old, new))
    print(f"{label} ({rel}): patched OK")
    return "applied"


def main():
    if len(sys.argv) != 2:
        print("usage: 11-opencode-nullish-sort.py <opencode-repo-root>", file=sys.stderr)
        sys.exit(2)
    root = pathlib.Path(sys.argv[1])
    if not root.is_dir():
        print(f"ERROR: not a directory: {root}", file=sys.stderr)
        sys.exit(1)

    results = [apply_target(root, *t) for t in TARGETS]
    live = sum(1 for r in results if r in ("applied", "already"))
    if live == 0:
        print("ERROR: every target is obsolete in this revision — the nullish-sort "
              "fix is no longer being applied anywhere", file=sys.stderr)
        sys.exit(1)
    print(f"summary: {live} live target(s), "
          f"{results.count('obsolete')} obsolete")


if __name__ == "__main__":
    main()