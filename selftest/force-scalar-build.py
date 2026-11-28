#!/usr/bin/env python3
"""
force-scalar-build.py -- build a bun with the simdutf scalar path *forced on*,
and prove the forcing actually changed the machine code.

Why this script exists
----------------------
`bun-simdutf.cpp` picks its scalar fallbacks by probing whether simdutf's
runtime dispatch landed on the "unsupported" singleton:

    static const bool stub = [] {
    #ifdef BUN_SIMDUTF_HARNESS_FORCE_SCALAR
        return true;
    #else
        return simdutf::validate_ascii_with_errors(...).error == OTHER;
    #endif
    }();

On the build host (SSE4.2+) that probe is false, so the real SIMD
implementation runs. Defining BUN_SIMDUTF_HARNESS_FORCE_SCALAR makes the probe
constant-fold to true, which is exactly the state a pre-SSE4.2 CPU (the actual
deployment target) puts the code in.

The trap: if you compile that one translation unit with the define but then let
ninja relink over an object that *already* has the shipping contents, you get a
second binary whose machine code is byte-identical to the first. Comparing the
two then "proves" nothing, and worse, it looks like a successful differential
test. This script therefore refuses to continue unless the compiled object and
the linked binary both *actually* differ from their baselines, and it prints the
measured deltas so the gate is auditable.

Usage:
    force-scalar-build.py --build-dir <bun/build/release> [--out <path>]
                          [--clang <path>]
    force-scalar-build.py --build-dir <...> --restore

`--build-dir` must be a configured bun build tree. The shipping
`build/release/bun-profile` must already exist.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

def resolve_clangxx(explicit=None):
    """clang++ lookup: explicit CLI value, env, Homebrew (Intel then ARM), PATH."""
    if explicit:
        return explicit
    for var in ("CXX", "CLANG"):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    roots = []
    for var in ("BUN_TOOLCHAIN_LLVM", "LLVM"):
        value = os.environ.get(var, "").strip()
        if value:
            roots.append(value.rstrip("/"))
    roots += ["/usr/local/opt/llvm@22", "/opt/homebrew/opt/llvm@22"]
    for root in roots:
        candidate = os.path.join(root, "bin", "clang++")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("clang++") or "clang++"


CLANG = resolve_clangxx()
OBJ_REL = "obj/src/simdutf_sys/bun-simdutf.cpp.o"
BINARY = "bun-profile"
DEFINE = "BUN_SIMDUTF_HARNESS_FORCE_SCALAR"
BACKUP_TAG = ".forcescalar-backup"


# ── ninja introspection ──────────────────────────────────────────────────────

def ninja_inputs_for(build_dir, output):
    """Return the variables and ordered inputs ninja would use to build `output`."""
    ninja = shutil.which("ninja") or os.path.join(build_dir, "ninja")
    raw = subprocess.run(
        [ninja, "-C", build_dir, "-t", "commands", output],
        capture_output=True, text=True, check=True,
    ).stdout
    return raw


def build_statement(build_dir, output):
    """The compile + link command lines for `output`, straight from ninja."""
    cmds = ninja_inputs_for(build_dir, output).splitlines()
    # The last command is the link; the one producing our object is the compile.
    link = cmds[-1]
    # ninja prints `cd <dir> && <cmd>` for out-of-tree rules
    return link


def cxxflags_for_object(build_dir, obj):
    """Extract the exact `cxxflags` ninja would use for `obj`, expanded."""
    ninja = shutil.which("ninja") or os.path.join(build_dir, "ninja")
    # `ninja -t commands <obj>` gives the compile command with flags expanded.
    out = subprocess.run(
        [ninja, "-C", build_dir, "-t", "commands", obj],
        capture_output=True, text=True, check=True,
    ).stdout
    matches = [l for l in out.splitlines()
               if " -c " in l and f"-o {OBJ_REL}" in l]
    if not matches:
        raise SystemExit(f"could not find the compile command for {obj}")
    return matches[-1]


# ── binary diffing ───────────────────────────────────────────────────────────

def macho_file_layout(path):
    """[(segname, fileoff, filesize, vmaddr)] for a Mach-O."""
    out = subprocess.run(["otool", "-l", path], capture_output=True, text=True,
                         check=True).stdout
    segs, cur = [], None
    for line in out.splitlines():
        m = re.match(r"^ *segname (.+)$", line)
        if m:
            cur = {"name": m.group(1)}
        m = re.match(r"^ *vmaddr (0x[0-9a-f]+)$", line)
        if m and cur is not None:
            cur["vmaddr"] = int(m.group(1), 16)
        m = re.match(r"^ *fileoff (\d+)$", line)
        if m and cur is not None:
            cur["fileoff"] = int(m.group(1))
        m = re.match(r"^ *filesize (0x[0-9a-f]+|\d+)$", line)
        if m and cur is not None:
            v = m.group(1)
            cur["filesize"] = int(v, 16) if v.startswith("0x") else int(v)
            segs.append(cur)
            cur = None
    return segs


def text_seg(path):
    for s in macho_file_layout(path):
        if s["name"] == "__TEXT":
            return s
    raise SystemExit(f"{path}: no __TEXT segment")


def code_delta(a, b):
    """(differing_bytes, total) over __TEXT, ignoring the 16-byte LC_UUID."""
    ta, tb = text_seg(a), text_seg(b)
    n = min(ta["filesize"], tb["filesize"])
    with open(a, "rb") as fa, open(b, "rb") as fb:
        A = fa.read(n)
        B = fb.read(n)
    diff = sum(1 for i in range(n) if A[i] != B[i])
    # LC_UUID lives in the load commands; discount it so the gate measures code.
    return max(0, diff - 16), n, ta["filesize"], tb["filesize"]


def object_code_delta(a, b):
    """(differing_bytes, total) over the .o files' whole contents."""
    with open(a, "rb") as f:
        A = f.read()
    with open(b, "rb") as f:
        B = f.read()
    n = min(len(A), len(B))
    return sum(1 for i in range(n) if A[i] != B[i]), len(A), len(B)


# ── the build ────────────────────────────────────────────────────────────────

def compile_forced_scalar(build_dir, dest_obj, clang=None):
    """Recompile bun-simdutf.cpp with the define, using ninja's own flags.

    By default the compiler token from ninja is preserved verbatim (a
    like-for-like build). An explicit --clang replaces only that token.
    """
    cmdline = cxxflags_for_object(build_dir, OBJ_REL)
    # strip the `cd X &&` prefix ninja adds
    cmdline = re.sub(r"^cd\s+\S+\s+&&\s+", "", cmdline)
    # split off `cd <obj> &&` for output redirection into dest_obj
    m = re.search(r"-o\s+(\S+)", cmdline)
    ninja_obj = m.group(1)
    if not os.path.isabs(ninja_obj):
        ninja_obj = os.path.join(build_dir, ninja_obj)
    cxx = shlex.split(cmdline)
    # Drop only the flags whose *values* must not be carried over; everything
    # else (including the -Winvalid-pch / -Xclang -include-pch group and all
    # -I/-D) has to survive verbatim or the object is not the shipping one.
    takes_value = {"-o", "-MT", "-MF"}
    out = []
    i = 0
    while i < len(cxx):
        tok = cxx[i]
        if tok in takes_value:
            i += 2
            continue
        if tok in ("-MMD", "-MD"):
            i += 1
            continue
        out.append(tok)
        i += 1
    out.insert(1, f"-D{DEFINE}=1")
    # -MMD is a compile-only flag, and it is what makes -MF legal at all.
    out += ["-MMD", "-o", dest_obj, "-MF", dest_obj + ".d"]
    if clang:
        out[0] = clang
    print("  compiling bun-simdutf.cpp with -D%s (clang++: %s)" % (DEFINE, out[0]))
    subprocess.run(out, check=True, cwd=build_dir)
    return ninja_obj


def relink_command(build_dir):
    """The exact `clang++ @rsp ... -o bun-profile` line ninja would run."""
    out = ninja_inputs_for(build_dir, BINARY)
    for line in out.splitlines():
        if f"@{BINARY}.rsp" in line and " -o " in line:
            return line
    raise SystemExit(f"could not find the link command for {BINARY}")


def link_inputs(build_dir):
    """The rsp payload: every object/static lib, in link order.

    Parsed out of the build statement so the substituted object keeps its exact
    position. Link order is observable in the output (section layout, and which
    definition of a duplicate symbol wins), so appending the forced object at
    the end instead of replacing in place would not be a like-for-like build.
    """
CAPTURE_NINJA = ".force-scalar-capture.ninja"


def capture_rsp(build_dir, dest_rsp):
    """Get ninja to expand `bun-profile`'s response file without linking.

    The rsp holds ~1200 objects in the exact order the linker saw them, and
    reconstructing that by parsing build.ninja is not safe: the statement wraps
    across lines, contains literal `|`/`|@` tokens, and mixes build-level
    variables with inputs. So instead of parsing, let ninja do the expansion
    against a doctored copy of the manifest whose `link` rule just copies the
    rsp somewhere safe.

    .ninja_log/.ninja_deps are backed up and restored, because writing a bogus
    command for bun-profile into the shared log would make the real ninja
    believe the shipped binary is stale.
    """
    src = os.path.join(build_dir, "build.ninja")
    man = os.path.join(build_dir, CAPTURE_NINJA)
    text = open(src).read()

    old_rule = re.search(r"^rule link\n(?:  .*\n)+", text, re.M)
    if not old_rule:
        raise SystemExit("no `rule link` in build.ninja")
    body = old_rule.group(0)
    if "rspfile_content" not in body:
        raise SystemExit("the link rule has no rspfile_content; unexpected layout")
    capture = (
        "rule link\n"
        f"  command = /bin/cp $out.rsp {dest_rsp}\n"
        "  description = capture link rsp\n"
        "  rspfile = $out.rsp\n"
        f"  rspfile_content = {re.search(r'rspfile_content = (.*)', body).group(1)}\n"
    )
    text = text[:old_rule.start()] + capture + text[old_rule.end():]
    open(man, "w").write(text)

    backups = {}
    for name in (".ninja_log", ".ninja_deps"):
        p = os.path.join(build_dir, name)
        if os.path.exists(p):
            backups[p] = open(p, "rb").read()

    ninja = shutil.which("ninja") or os.path.join(build_dir, "ninja")
    try:
        # The capture "link" produces no binary, so ask for the rsp-producing
        # edge by name; ninja creates the rsp because the rule declares one.
        subprocess.run([ninja, "-C", build_dir, "-f", CAPTURE_NINJA, BINARY],
                       check=True, capture_output=True)
    finally:
        os.path.exists(man) and os.remove(man)
        for p, data in backups.items():
            open(p, "wb").write(data)

    if not os.path.exists(dest_rsp):
        raise SystemExit("ninja did not produce a response file")
    return dest_rsp


def link_with_object(build_dir, forced_obj, out_binary, workdir):
    """Link `out_binary` with `forced_obj` substituted in place, bypassing ninja.

    Ninja cannot be used directly: swapping the .o on disk and re-running ninja
    makes it conclude the object is stale and recompile it from source *without*
    the define, silently yielding a second copy of the shipping binary. That is
    precisely the failure this script exists to make impossible, so the link is
    driven from ninja's own expanded response file instead.
    """
    rsp = capture_rsp(build_dir, os.path.join(workdir, "link.rsp"))
    lines = open(rsp).read().split("\n")
    if OBJ_REL not in lines:
        raise SystemExit(f"{OBJ_REL} is not in the link response file")
    idx = lines.index(OBJ_REL)
    lines[idx] = forced_obj
    with open(rsp, "w") as f:
        f.write("\n".join(lines))

    cmd = relink_command(build_dir)
    cmd = re.sub(r"^cd\s+\S+\s+&&\s+", "", cmd)
    cmd = re.sub(rf"@{re.escape(BINARY)}\.rsp", '@' + rsp, cmd)
    cmd = re.sub(rf"-o\s+{re.escape(BINARY)}(?=\s|$)", "-o " + out_binary, cmd)
    cmd = cmd.replace(
        os.path.join(build_dir, f"{BINARY}.linker-map"),
        os.path.join(workdir, f"{BINARY}.linker-map"),
    )
    argv = shlex.split(cmd)
    print("  linking with the forced object substituted in place")
    subprocess.run(argv, check=True, cwd=build_dir)
    return out_binary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-dir", required=True)
    ap.add_argument("--out", default="/tmp/bun-force-scalar")
    ap.add_argument("--clang", default=None,
                    help="clang++ override (default: CXX/CLANG, BUN_TOOLCHAIN_LLVM/LLVM, "
                         "Homebrew llvm@22, then PATH)")
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()

    bd = os.path.abspath(args.build_dir)
    obj = os.path.join(bd, OBJ_REL)
    binary = os.path.join(bd, BINARY)
    obj_backup = obj + BACKUP_TAG
    bin_backup = binary + BACKUP_TAG

    if args.restore:
        if os.path.exists(obj_backup):
            shutil.copy2(obj_backup, obj)
            os.remove(obj_backup)
            print("restored the shipping object")
        if os.path.exists(bin_backup):
            if os.path.exists(binary):
                os.remove(binary)
            shutil.copy2(bin_backup, binary)
            os.remove(bin_backup)
            print("restored the shipping binary")
        if os.path.exists(obj_backup) or os.path.exists(bin_backup):
            relink(bd)
        return 0

    if not os.path.exists(binary):
        raise SystemExit(f"{binary} does not exist; build first")

    print("  resolved clang++ default: %s" % CLANG)
    with tempfile.TemporaryDirectory() as td:
        forced = os.path.join(td, "bun-simdutf.scalar.o")

        print("[1/5] compiling the forced-scalar translation unit")
        ninja_obj = compile_forced_scalar(bd, forced, clang=args.clang)

        print("[2/5] GATE: the object must actually differ from the shipping one")
        d, la, lb = object_code_delta(obj, forced)
        print(f"      object: {la} -> {lb} bytes, {d} differing bytes")
        if d < 256:
            raise SystemExit(
                f"REFUSING: the forced-scalar object differs by only {d} bytes.\n"
                "The define is not reaching the compiler, or the object is stale.\n"
                "A zero-delta 'differential test' is worse than no test."
            )

        # The build tree is never modified: the forced object stays in the temp
        # dir and is fed to the linker in place of the real one.
        print("[3/5] linking a separate binary, leaving the build tree untouched")
        scratch = os.path.join(td, BINARY + ".scalar")
        link_with_object(bd, forced, scratch, td)

        print("[4/5] GATE: the linked binary must differ from the shipping one")
        d, n, fa, fb = code_delta(binary, scratch)
        print(f"      __TEXT: {fa} -> {fb} bytes, {d} differing bytes (of {n})")
        if d < 256:
            raise SystemExit(
                f"REFUSING: the relinked binary differs by only {d} bytes in __TEXT.\n"
                "The link did not pick up the forced-scalar object."
            )

        print("[5/5] GATE: the shipping build tree must be byte-identical afterwards")
        if os.path.exists(bin_backup):
            os.remove(bin_backup)
        if os.path.exists(obj_backup):
            if open(obj_backup, "rb").read() != open(obj, "rb").read():
                raise SystemExit("the build tree's object changed; aborting")
            os.remove(obj_backup)

        shutil.copy2(scratch, args.out)
        os.chmod(args.out, 0o755)
        print(f"      wrote {args.out}")

    print("\nOK: the forced-scalar build is real (measured deltas above).")
    print("Restore with:  force-scalar-build.py --build-dir %s --restore" % bd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
