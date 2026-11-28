#!/bin/bash
# ill-report.sh -- read a macOS crash report for a SIGILL and print the fields
# that a bare "Illegal instruction at address 0x..." cannot give you.
#
# WHY THIS EXISTS
#   The T9300 reports only "Illegal instruction at address 0x10CA9EEA2".
#   That address is a RUNTIME address. The binary is stripped (one text symbol)
#   and ASLR adds an unknown slide, so it cannot be mapped back to link-time
#   code by reading the file offline. macOS already writes a crash report on
#   SIGILL with no cooperation from the target, and that report contains the
#   one fact that makes the fault actionable: WHICH IMAGE owns the pc, plus
#   the base-address table needed to recover the file offset.
#
# DEAD ENDS THIS REPLACED (kept so they are not retried)
#   - lldb --batch with `--` before the target: "attach failed (attached to
#     process, but could not pause execution)". Omitting `--` attaches fine, so
#     disabled developer mode is a red herring, not the cause.
#   - lldb --batch with diagnostics after `run`: `run` is terminal in batch
#     mode, so post-stop commands never execute and the report comes back
#     empty. Reordering does not help; the diagnostics must be injected
#     differently.
#   - a hand-rolled ptrace tracer: PT_CONTINUE needs addr==1 on BSD/macOS
#     (addr 0 hangs), PT_READ_D returned EINVAL, PT_GETREGS is not in the
#     public SDK, and WIFSTOPPED/WEXITSTATUS are gated behind C-level feature
#     macros whose absence fights <sys/resource.h>. Do not rebuild this; the
#     crash report already contains everything it would produce.
#
# USAGE
#   ill-report.sh                 newest report for "opencode", if any
#   ill-report.sh <path-to.ips>   a specific report
#   ill-report.sh --latest-dir    print the report directory, for the target
#
# VALIDATED against a control, not against the thing being measured: a
# hand-written zmm+kmovw program on a host without AVX-512. It must report
# EXC_BAD_INSTRUCTION / SIGILL and name the faulting image. A reader that
# cannot parse a known SIGILL report proves nothing about a real one.
set -uo pipefail

DIR="${HOME}/Library/Logs/DiagnosticReports"
PROG="${OPENCODE_PROG:-opencode}"

usage() { sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; }

if [ "${1:-}" = "--latest-dir" ]; then echo "$DIR"; exit 0; fi
if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then usage; exit 0; fi

REPORT="${1:-}"
if [ -z "$REPORT" ]; then
  # .ips may be paired with a .crash/.spin on older systems; take the newest
  # report whose filename mentions the program.
  REPORT="$(ls -t "$DIR" 2>/dev/null \
            | grep -i -- "$PROG" \
            | grep -E '\.(ips|crash)$' \
            | head -1)"
  if [ -z "$REPORT" ]; then
    echo "No crash report for '$PROG' in $DIR" >&2
    echo "On the target, run the binary until it traps, then re-run this." >&2
    echo "Reports can take a few seconds to appear." >&2
    exit 1
  fi
  REPORT="$DIR/$REPORT"
fi
[ -r "$REPORT" ] || { echo "cannot read $REPORT" >&2; exit 1; }

python3 - "$REPORT" <<'PY'
import json, sys, os, re

path = sys.argv[1]
raw = open(path, "r", errors="replace").read()

def num(v):
    if v is None:
        return 0
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 0)
    except ValueError:
        return 0

def report_classic(path, raw):
    """Classic .crash text report -- the format OS X 10.9 (Mavericks) writes."""
    print("=== crash report: %s (classic .crash text format) ===" % os.path.basename(path))
    hdr = {}
    # Header fields sit at COLUMN 0 ("Process:  opencode [1346]"), while the
    # thread tables below them are indented. Requiring leading whitespace here
    # silently matched nothing and reported every field as "?" -- which looks
    # exactly like a report that omits them. Anchor on column 0 instead, and
    # stop at the first blank line so the thread tables cannot be mistaken for
    # header fields.
    # The header is NOT one contiguous block: older macOS interleaves blank lines and
    # "Time Awake Since Boot" / "System Integrity Protection" between the
    # fields, so splitting at the first blank line truncates it exactly where
    # "Crashed Thread" and "Exception Type" live. Walk the top region instead,
    # stopping at the first thread table.
    head_block = []
    for line in raw.splitlines():
        if re.match(r"^Thread \d+", line) or line.startswith("Binary Images:"):
            break
        head_block.append(line)
    head_block = "\n".join(head_block)
    for line in head_block.splitlines():
        m = re.match(r"^([A-Za-z][A-Za-z /()]*?):\s+(.+?)\s*$", line)
        if m:
            hdr.setdefault(m.group(1).strip(), m.group(2).strip())
    for k in ("Process", "Code Type", "OS Version", "Date/Time",
              "System Integrity Protection", "Parent Process",
              "Anonymous UUID", "Report Version", "Path", "Identifier",
              "User ID", "Version"):
        if k in hdr:
            print("  %-22s %s" % (k.lower() + ":", hdr[k]))

    ct = hdr.get("Crashed Thread", "")
    m = re.match(r"(\d+)\s*(.*)", ct)
    tidx = int(m.group(1)) if m else 0
    tname = (m.group(2) if m else "").strip()
    print("  %-22s %s%s" % ("crashed thread:",
                            tidx, (" (%s)" % tname) if tname else ""))

    print("")
    print("--- WHY IT DIED ---")
    print("  %-22s %s" % ("exception:", hdr.get("Exception Type", "?")))
    print("  %-22s %s" % ("codes:", hdr.get("Exception Codes", "?")))
    print("  %-22s %s" % ("error code:", hdr.get("Error Code", "?")))
    print("  %-22s %s" % ("trap number:", hdr.get("Trap Number", "?")))
    note = hdr.get("Exception Note", "")
    if note:
        print("  %-22s %s" % ("note:", note))
    if "EXC_BAD_INSTRUCTION" in hdr.get("Exception Type", ""):
        print("  NOTE: codes 0x...1/0x0 is EXC_I386_INVOP -- an opcode this CPU")
        print("        cannot decode. It is NOT 'address 1' and NOT a null deref.")

    # ── frames ────────────────────────────────────────────────────────────────
    # The re-raise trap, in the order it must appear at the top of the stack.
    RERAISE = ("__pthread_kill", "pthread_kill", "raise", "abort")
    # Frame lines start at COLUMN 0 too ("0   libsystem_kernel.dylib<TAB>0x..."),
    # so a continuation pattern that requires leading whitespace matches nothing
    # and the thread prints as having no frames at all.
    tm = re.search(r"^Thread %d Crashed::[^\n]*\n((?:[ \t]*\d+[ \t]+\S+[^\n]*\n)+)"
                   % tidx, raw, re.M)
    frame_txt = tm.group(1) if tm else ""
    fr = []
    for line in frame_txt.splitlines():
        # The pc is 0x-prefixed for real frames, but an unresolved frame reads
        # "000000000000000000 0 + 0" with no 0x. Accept both.
        mm = re.match(r"\s*(\d+)\s+(\S+)\s+(?:0x)?([0-9a-fA-F]{4,})\s*(.*)$", line)
        if mm:
            fr.append((int(mm.group(1)), mm.group(2), int(mm.group(3), 16),
                       mm.group(4).strip()))

    print("")
    print("--- FAULTING THREAD (who was executing) ---")
    if fr:
        for idx, img, pc, sym in fr[:10]:
            print("  %2d  %-26s 0x%012x  %s" % (idx, img.split("/")[-1], pc, sym))
    else:
        print("  (no frames for thread %d)" % tidx)

    # ── the re-raise caveat, which is the whole reason this exists ────────────
    top_syms = [f[3].split()[0] if f[3] else "" for f in fr[:3]]
    reraised = [x for x in RERAISE if x in top_syms]
    print("")
    print("--- READ THIS BEFORE TRUSTING ANY ADDRESS ABOVE ---")
    if reraised:
        print("  This stack begins with %s." % ", ".join(reraised))
        print("  That is Bun's OWN crash handler re-raising SIGILL after it already")
        print("  caught it: %s -> %s -> %s, then _sigtramp below." % tuple(reraised[:3]))
        print("")
        print("  CONSEQUENCE: the pc in the thread state is _sigtramp, NOT the")
        print("  faulting instruction. The original fault address is NOT in this")
        print("  report at all -- it was printed to stderr as")
        print("      '!Illegal instruction at address 0x...'")
        print("  before the handler ran, and stderr is usually not in the .crash.")
        print("  So the address to recover from THIS file is the first frame that")
        print("  is NOT part of the re-raise and NOT _sigtramp, and you must still")
        print("  ask the user for the stderr line to confirm it.")
        for idx, img, pc, sym in fr:
            if (sym.split()[0] if sym else "") not in RERAISE + ("_sigtramp",):
                print("")
                print("  FIRST NON-RE-RAISE FRAME: frame %d" % idx)
                print("    %-26s 0x%012x  %s" % (img.split("/")[-1], pc, sym))
                print("    Note this is the handler's own code path, NOT the")
                print("    faulting instruction. Do not disassemble it as if it")
                print("    were. The stderr address is what identifies the opcode.")
                break
    else:
        print("  The top of this stack is not a re-raise, so frame 0's pc is")
        print("  plausibly the faulting instruction itself.")

    # ── image table + slide arithmetic ───────────────────────────────────────
    print("")
    print("--- IMAGE TABLE ---")
    imgs = []
    bm = re.search(r"^Binary Images:\n((?:\s+0x.*\n)+)", raw, re.M)
    if bm:
        for line in bm.group(1).splitlines():
            im = re.match(r"\s+0x([0-9a-f]+)\s+-\s+0x([0-9a-f]+)\s+\+?(\S+)", line)
            if im:
                lo = int(im.group(1), 16)
                hi = int(im.group(2), 16)
                imgs.append((lo, hi, im.group(3)))
        seen = set()
        for lo, hi, nm in imgs:
            short = nm.split("/")[-1]
            if short in seen:
                continue
            seen.add(short)
            flag = ""
            if "/var/folders/" in nm or "/tmp/" in nm:
                flag = "   ^ extracted at runtime (embedded payload)"
            print("  %#018x - %#018x  %-32s%s" % (lo, hi, short, flag))

    # For each opencode frame, print the file offset. The classic format gives
    # "<image base> + <offset>" in the symbol column, which is exactly the
    # file offset -- no slide arithmetic needed, and no guessing.
    print("")
    print("--- FILE OFFSETS (from the '<base> + <offset>' column) ---")
    if fr:
        for idx, imgname, pc, sym in fr[:12]:
            mo = re.match(r"0x([0-9a-f]+)\s*\+\s*(\d+)", sym)
            if mo:
                print("  frame %-2d %-26s file offset 0x%-9s  vmaddr ~0x%x"
                      % (idx, imgname.split("/")[-1], mo.group(2),
                         0x100000000 + int(mo.group(2))))
                print("             llvm-objdump -d --start-address=0x%x "
                      "--stop-address=0x%x <image>"
                      % (0x100000000 + int(mo.group(2)),
                         0x100000000 + int(mo.group(2)) + 16))

    # Which image owns which pc, from the table rather than from the frame label.
    print("")
    print("--- OWNERSHIP (pc vs the image table, not the frame label) ---")
    for idx, imgname, pc, sym in fr[:12]:
        owner = None
        for lo, hi, nm in imgs:
            if lo <= pc < hi:
                owner = (lo, nm)
                break
        tag = owner[1].split("/")[-1] if owner else "<none>"
        # An unresolved frame ("???" 000000000000000000 0 + 0) has no address to
        # check and no image to own it. Labelling that MISMATCH manufactures a
        # contradiction out of missing data, which is how a reader learns to
        # ignore the column that does carry signal.
        if pc == 0 or imgname == "???":
            mark = "unresolved (no address)"
        elif owner and owner[1].split("/")[-1] == imgname.split("/")[-1]:
            mark = "ok"
        else:
            mark = "MISMATCH -- trust the table, not the label"
        print("  frame %-2d pc 0x%012x  labelled %-24s owned by %-24s %s"
              % (idx, pc, imgname.split("/")[-1], tag, mark))

    print("")
    print("=== end report ===")
    return 0

# ── format detection ──────────────────────────────────────────────────────────
# OS X 10.9 (Mavericks) emits the classic .crash TEXT format. The .ips JSON pair
# did not exist until 10.15. So on the actual target the JSON path below can NEVER fire,
# and a tool that only speaks .ips exits 2 on every crash it is handed -- which
# makes it useless exactly where it is needed. Detect by content, not suffix:
# a classic report's first line is "Process:" and it carries no JSON at all.
is_classic = bool(re.match(r"^\s*Process:\s", raw)) and "Crashed Thread:" in raw

if is_classic:
    sys.exit(report_classic(path, raw))

# An .ips is a JSON header line, a blank line, then a JSON body. Older .crash
# files are a single plist-ish text blob; those are reported, not mis-parsed.
if "\n" in raw.strip():
    head, _, body = raw.partition("\n")
else:
    head, body = raw, "{}"
try:
    meta = json.loads(head)
    rep = json.loads(body)
except Exception:
    print("Could not parse %s as an .ips JSON pair." % path)
    print("If this is an older .crash text report, send it verbatim; the")
    print("exception type, faulting frames and image table are all readable.")
    sys.exit(2)

print("=== crash report: %s ===" % os.path.basename(path))
print("  process   : %s %s" % (rep.get("procName", "?"), rep.get("procPath", "")))
print("  os version: %s" % rep.get("osVersion", "?"))

exc = rep.get("exception", {})
term = rep.get("termination", {})
print("")
print("--- WHY IT DIED ---")
print("  exception : %s (%s)" % (exc.get("type", "?"), exc.get("signal", "?")))
print("  codes     : %s" % exc.get("codes", "?"))
print("  indicator : %s" % term.get("indicator", "?"))
print("  namespace : %s   code: %s" % (term.get("namespace", "?"),
                                       term.get("code", "?")))
print("  NOTE: termination.code 4 == SIGILL. A trailing '4' in a report of the")
print("        form 'Illegal instruction: 4' is the signal number, not a new")
print("        kind of failure and not a fourth fault.")

# The decisive part: which image owns the faulting pc, and its base.
imgs = rep.get("usedImages", [])
names = [im.get("name", "?") for im in imgs]

def num(v):
    """Crash reports encode numbers as int OR as a hex string depending on
    field and OS version; normalise both, and never assume a type."""
    if v is None:
        return 0
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 0)
    except ValueError:
        return 0

def frame_line(f):
    sym = f.get("symbol") or ""
    off = f.get("imageOffset", "?")
    idx = f.get("imageIndex")
    img = names[idx].split("/")[-1] if isinstance(idx, int) and idx < len(names) else "?"
    return "  %-28s %s+%s" % (img, (sym + " " if sym else ""), off)

# The pc lives in threadState's sibling "instructionState" on modern reports,
# and older ones use "registers". Check both rather than assume a shape.
# Each frame also carries imageOffset, which is the file offset directly and
# needs no slide arithmetic -- so we cross-check the two against each other.
ft = rep.get("faultingThread")
if not isinstance(ft, int):
    ft = next((i for i, t in enumerate(rep.get("threads", []))
               if t.get("triggered")), 0)
threads = rep.get("threads", [])
pc = None
pc_src = None
if isinstance(ft, int) and 0 <= ft < len(threads):
    ts = threads[ft]
    for key in ("instructionState", "registers"):
        st = ts.get(key) or {}
        if "pc" in st:
            pc, pc_src = num(st["pc"]), key
            break

top_frames = threads[ft].get("frames", []) if isinstance(ft, int) and ft < len(threads) else []

faulted = None
for t in rep.get("threads", []):
    if t.get("triggered"):
        faulted = t
        break
frames = top_frames or (faulted or rep.get("threads", [{}])[0]).get("frames", [])

print("")
print("--- FAULTING THREAD (who was executing) ---")
if frames:
    for f in frames[:8]:
        print(frame_line(f))
else:
    print("  (no frames recorded)")

print("")
print("--- IMAGE TABLE (needed to turn pc into a file offset) ---")
seen = set()
for i, im in enumerate(imgs):
    nm = im.get("name", "?")
    short = nm.split("/")[-1]
    if short in seen:
        continue
    seen.add(short)
    lo = num(im.get("base"))
    sz = num(im.get("size"))
    print("  [%2d] %-34s %#018x .. %#018x" % (i, short, lo, lo + sz))
    # An embedded payload extracted by bun shows a temp path; call that out,
    # because it identifies which vendored dylib is actually loaded.
    if "/var/folders/" in nm or "/tmp/" in nm:
        print("        ^ extracted at runtime (embedded payload)")

if pc is not None or top_frames:
    print("")
    print("--- PC RESOLUTION ---")
    # Prefer frame[0]'s imageOffset: it is the file offset, needing no slide.
    f0 = top_frames[0] if top_frames else {}
    f0_idx = f0.get("imageIndex")
    f0_off = num(f0.get("imageOffset"))

    if pc is not None:
        print("  pc          : %#x   (from threadState.%s)" % (pc, pc_src))
        print("  page offset : %#x" % (pc & 0xFFF))
        print("  NOTE: an identical page offset across two crashes means the same")
        print("        instruction in the same image, reached under a different")
        print("        ASLR slide. It does not by itself identify the image.")
    else:
        print("  pc          : <not present in this report; using frame 0>")

    if top_frames:
        img = names[f0_idx].split("/")[-1] if isinstance(f0_idx, int) and f0_idx < len(names) else "?"
        sym = f0.get("symbol") or "<no symbol (stripped)>"
        symloc = num(f0.get("symbolLocation"))
        print("  frame 0     : %s  %s" % (img, sym))
        print("  FILE OFFSET : %#x  in %s" % (f0_off, img))
        if symloc:
            print("  offset in fn: %#x  (%s + %#x)" % (f0_off - symloc, sym, symloc))
        print("  To disassemble it, objdump wants the VMADDR, not the file")
        print("  offset. Add the image's __TEXT vmaddr (usually 0x100000000 for")
        print("  an executable or a dylib):")
        print("    llvm-objdump -d --no-show-raw-insn <image> \\")
        print("      | grep -A3 -i '<symbol>'")
        print("  or directly:")
        print("    llvm-objdump -d --start-address=%#x --stop-address=%#x <image>"
              % (0x100000000 + f0_off, 0x100000000 + f0_off + 16))

    if pc is not None:
        hit = None
        for i, im in enumerate(imgs):
            lo = num(im.get("base"))
            hi = lo + num(im.get("size"))
            if lo <= pc < hi:
                hit = (i, im, lo)
                break
        if hit:
            i, im, lo = hit
            print("")
            print("  OWNING IMAGE: %s" % im.get("name"))
            print("  image base  : %#x  (index %d)" % (lo, i))
            print("  SLIDE       : %#x" % (lo - 0x100000000))
            if isinstance(f0_idx, int) and f0_idx == i and f0_off:
                via_frame = f0_off
                via_pc = pc - lo
                agree = "AGREE" if via_frame == via_pc else \
                        "DISAGREE (frame %#x vs pc-base %#x)" % (via_frame, via_pc)
                print("  CROSS-CHECK : frame offset %#x vs (pc - base) %#x -> %s"
                      % (via_frame, via_pc, agree))
                if via_frame != via_pc:
                    print("  The pc may be mid-instruction or the frame may be a")
                    print("  caller; trust the frame offset for symbolication.")
            print("")
            print("  This is the fact the bare address cannot give you: whether the")
            print("  fault is in the main executable, in an embedded payload")
            print("  (fff / libopentui / bun-pty / watcher), or in a system library.")
        else:
            print("")
            print("  OWNING IMAGE: <pc is in no listed image -- JIT or unmapped>")

print("")
print("=== end report ===")
PY
