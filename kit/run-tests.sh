#!/bin/bash
# Mavericks bisect kit. Run from the kit folder on the OS X 10.9 machine.
#
#   tar -xzf mojave-bisect-kit.tar.gz && cd kit && ./run-tests.sh
#
# Every probe runs under a 12 s timeout. Anything that does not finish is a
# HANG and gets sampled with /usr/bin/sample, so a hang is caught even with no
# TTY attached. Send back results.txt and everything under ./samples/.
#
# The CPU matters as much as the OS: this port targets pre-SSE4.2, no-AVX
# machines (Core 2 / Penryn), where WTF's simdutf finds no supported runtime
# implementation and every call lands on the "unsupported" singleton. The
# machine facts are recorded first so the run can be read against them.
cd "$(dirname "$0")" || exit 1

LOG=results.txt
SAMPLE_DIR=samples
mkdir -p "$SAMPLE_DIR"
: > "$LOG"

log() { echo "$1" | tee -a "$LOG"; }

# Append an indented file to the log AND the console. The operator is watching
# the terminal, not tailing a file, so output that only reaches the log looks
# like an empty result. (This is what the original script did with a bare
# `>> "$LOG"`, and it reads as "the probe printed nothing".)
show() { sed 's/^/    /' "$1" 2>/dev/null | tee -a "$LOG"; }

# --- machine facts ---------------------------------------------------------
log "=== MACHINE FACTS ==="
log "sw_vers:"; sw_vers 2>&1 >> "$LOG"
log "uname -a: $(uname -a 2>&1)"
log "cpu.brand_string: $(sysctl -n machdep.cpu.brand_string 2>&1)"
log "cpu.features: $(sysctl -n machdep.cpu.features 2>&1)"
log "hw.ncpu: $(sysctl -n hw.ncpu 2>&1)  hw.memsize: $(sysctl -n hw.memsize 2>&1)"
log "TERM=$TERM"
log "shell=$(basename "$SHELL")"
# `arch` reports the architecture of the *shell*, not of the binaries being
# tested, and on a 64-bit Mavericks box it prints i386. That is misleading
# enough to look like a failure, so record the two unambiguous answers too.
log "arch (of this shell): $(arch 2>&1)"
log "uname -m: $(uname -m 2>&1)"
log "file ./opencode: $(file ./opencode 2>&1)"
log ""

# The whole point of the port. Report the feature verdict explicitly so a run
# on the wrong machine is obvious from the log alone.
FEATURES="$(sysctl -n machdep.cpu.features 2>/dev/null)"
if echo "$FEATURES" | grep -q SSE4.2; then
  log "CPU VERDICT: has SSE4.2 — simdutf's real implementation will run, so the"
  log "             scalar fallback is NOT exercised by this run. The probes"
  log "             below are then only a smoke test. The interesting result is"
  log "             on a machine WITHOUT SSE4.2."
else
  log "CPU VERDICT: no SSE4.2 — this is the target case. simdutf's runtime"
  log "             dispatch finds none of its SIMD implementations (icelake,"
  log "             haswell, westmere) and selects the scalar kernel that"
  log "             patch 33 keeps compiled in. Any hang or wrong output below"
  log "             is a real failure."
fi
log ""

# --- helpers ---------------------------------------------------------------
SAMPLE_BIN=/usr/bin/sample
test_one() {
  local name="$1"; shift
  "$@" > "$name.out" 2>&1 &
  local pid=$!
  # Poll in tenths with integer arithmetic (bash 3.2 on Mavericks has no $EPOCHREALTIME
  # and no float sleep guarantee), so a probe that finishes in 200 ms does not
  # cost a whole second and a 12 s budget means 12 s. Counting whole seconds
  # would report fast probes as having taken a second, which misattributes time
  # in the log.
  local tenths=0
  while kill -0 "$pid" 2>/dev/null && [ "$tenths" -lt 120 ]; do
    sleep 0.1 2>/dev/null || sleep 1
    tenths=$((tenths + 1))
  done
  local elapsed=$((tenths / 10))
  if kill -0 "$pid" 2>/dev/null; then
    local cpu
    cpu=$(ps -o %cpu= -p "$pid" 2>/dev/null | tr -d ' ')
    log "RESULT[$name]: HANG (alive after ${elapsed}s, %CPU=$cpu)"
    if [ -x "$SAMPLE_BIN" ]; then
      log "  sampling pid $pid (top stacks below)..."
      "$SAMPLE_BIN" "$pid" 3 -file "$SAMPLE_DIR/$name.sample.txt" >/dev/null 2>&1 \
        && log "  sample saved: $SAMPLE_DIR/$name.sample.txt" \
        || log "  sample failed"
      if [ -f "$SAMPLE_DIR/$name.sample.txt" ]; then
        head -60 "$SAMPLE_DIR/$name.sample.txt" >> "$LOG"
      fi
    fi
    log "  wchan: $(ps -o wchan= -p "$pid" 2>/dev/null | tr -d ' ')"
    log "  threads: $(ps -M "$pid" 2>/dev/null | wc -l | tr -d ' ')"
    kill -9 "$pid" 2>/dev/null
  else
    log "RESULT[$name]: EXITED — output [$name.out]:"
    show "$name.out"
  fi
  log ""
}

log "NOTE: results are being written to $LOG — send that file (and the files in ./samples/) back."
log "=== TEST 1: plain bun runtime — ./bun --version ==="
test_one "bun-version" ./bun --version

log "=== TEST 2: plain bun JS eval — ./bun -e ==="
test_one "bun-eval" ./bun -e 'console.log("eval-ok", 1+1)'

log "=== TEST 3: minimal compiled standalone — ./minibun ==="
test_one "minibun" ./minibun

log "=== TEST 4: the real opencode binary — ./opencode --version ==="
test_one "opencode-version" ./opencode --version

log "=== TEST 5: opencode under DYLD_PRINT_LIBRARIES (how far does native loading get?) ==="
DYLD_PRINT_LIBRARIES=1 ./opencode --version > dynld.out 2> dyld.log &
pid=$!
tenths=0
while kill -0 "$pid" 2>/dev/null && [ "$tenths" -lt 120 ]; do
  sleep 0.1 2>/dev/null || sleep 1
  tenths=$((tenths + 1))
done
if kill -0 "$pid" 2>/dev/null; then
  log "RESULT[dyld]: HANG — last dylibs loaded (tail of dyld.log):"
  tail -8 dyld.log >> "$LOG"
  if [ -x "$SAMPLE_BIN" ]; then
    "$SAMPLE_BIN" "$pid" 3 -file "$SAMPLE_DIR/opencode-dyld.sample.txt" >/dev/null 2>&1 \
      && log "  sample saved: $SAMPLE_DIR/opencode-dyld.sample.txt"
  fi
  kill -9 "$pid" 2>/dev/null
else
  log "RESULT[dyld]: exited; stdout:"; show dynld.out
fi
log ""

# --- the scalar path, for real --------------------------------------------
# Tests 1-5 pass on any CPU. These two only mean something on a pre-SSE4.2
# machine, where they execute the scalar fallback added by patches 29-32.

log "=== TEST 6: behavioural smoke over every patched surface (62 checks) ==="
test_one "smoke" ./bun ./smoke.mjs

log "=== TEST 7: differential corpus — must match the build host's hash ==="
# The corpus covers all 29 simdutf endpoints the C++ and Rust callers use. On
# the target CPU this is the scalar path; on the build host it was SSE4.2. The
# two must produce identical output, which is what the hash asserts.
WANT="$(cat expected-corpus-hash.txt 2>/dev/null | tr -d '[:space:]')"
./bun ./diffcorpus.mjs > corpus.out 2>&1 &
pid=$!
# The corpus is ~19 MB of generated records; it takes well under a minute on the
# build host but a pre-SSE4.2 CPU runs every one of those conversions in scalar
# code, so the budget is generous. A hang here is the failure mode that matters.
tenths=0
while kill -0 "$pid" 2>/dev/null && [ "$tenths" -lt 3600 ]; do
  sleep 0.1 2>/dev/null || sleep 1
  tenths=$((tenths + 1))
done
elapsed=$((tenths / 10))
if kill -0 "$pid" 2>/dev/null; then
  log "RESULT[corpus]: HANG after ${elapsed}s — the scalar path is stuck"
  [ -x "$SAMPLE_BIN" ] && "$SAMPLE_BIN" "$pid" 3 -file "$SAMPLE_DIR/corpus.sample.txt" >/dev/null 2>&1
  kill -9 "$pid" 2>/dev/null
else
  log "RESULT[corpus]: EXITED — output [corpus.out]:"
  show corpus.out
  GOT="$(awk '/CORPUS_FNV1A64/{print $2}' corpus.out)"
  log ""
  log "  expected corpus hash: $WANT"
  log "  actual   corpus hash: $GOT"
  if [ -z "$GOT" ]; then
    log "  VERDICT: FAIL — no hash produced"
  elif [ "$GOT" = "$WANT" ]; then
    log "  VERDICT: PASS — the scalar path reproduces simdutf exactly"
  else
    log "  VERDICT: FAIL — the scalar path DIVERGES from simdutf on this CPU."
    log "           Do not ship this build; send corpus.out back as-is."
    log "           Read TEST 8 below before digging: it separates a wrong"
    log "           kernel from a kernel that was never selected."
  fi
fi
log ""

# --- which half of it is broken? --------------------------------------------
# Probe 7 failing has two very different causes, and on this machine they look
# identical: the scalar kernel could compute the wrong answers, or it could be
# correct while the CPU dispatch never chose it. simdutf honours
# SIMDUTF_FORCE_IMPLEMENTATION, so re-running the same corpus with the kernel
# named explicitly answers that without any new tooling.
#
#   probe 7 fails, probe 8 passes  -> the kernel is right, dispatch is wrong
#   both fail                      -> the kernel itself is wrong
#   both pass                      -> done
log "=== TEST 8: same corpus with the scalar kernel FORCED (diagnostic) ==="
SIMDUTF_FORCE_IMPLEMENTATION=fallback ./bun ./diffcorpus.mjs > corpus-forced.out 2>&1 &
pid=$!
tenths=0
while kill -0 "$pid" 2>/dev/null && [ "$tenths" -lt 3600 ]; do
  sleep 0.1 2>/dev/null || sleep 1
  tenths=$((tenths + 1))
done
if kill -0 "$pid" 2>/dev/null; then
  log "RESULT[corpus-forced]: HANG after $((tenths / 10))s"
  [ -x "$SAMPLE_BIN" ] && "$SAMPLE_BIN" "$pid" 3 -file "$SAMPLE_DIR/corpus-forced.sample.txt" >/dev/null 2>&1
  kill -9 "$pid" 2>/dev/null
else
  FGET="$(awk '/CORPUS_FNV1A64/{print $2}' corpus-forced.out)"
  # "records: 236464 bytes: 18910874" -- fields 2 and 4, not 1 and 3.
  FREC="$(awk '/^records:/{print $2}' corpus-forced.out)"
  FBYTES="$(awk '/^records:/{print $4}' corpus-forced.out)"
  log "RESULT[corpus-forced]: EXITED — records: ${FREC:-?}  bytes: ${FBYTES:-?}  hash: ${FGET:-none}"
  GOTA="$(awk '/CORPUS_FNV1A64/{print $2}' corpus.out 2>/dev/null)"
  if [ -z "$FGET" ]; then
    log "  VERDICT: FAIL — forcing the kernel produced no hash at all. If the"
    log "           kernel had been compiled out, simdutf resolves the name to"
    log "           its 'unsupported' singleton, which returns 0/false and"
    log "           writes nothing; that is exactly this symptom."
  elif [ "$FGET" = "$WANT" ]; then
    if [ "$GOTA" = "$WANT" ]; then
      log "  VERDICT: PASS — and TEST 7 passed too. The scalar kernel computes"
      log "           the reference answers, and this CPU's automatic dispatch"
      log "           selected a working implementation. On a machine with no"
      log "           SSE4.2 the kernel is the only implementation there is, so"
      log "           both tests together cover the target case."
    else
      log "  VERDICT: PASS (but TEST 7 did not) — the scalar kernel computes the"
      log "           right answers when named, so if TEST 7's hash differs the"
      log "           problem is CPU DISPATCH, not the kernel: dispatch is not"
      log "           selecting the fallback here. Read TEST 7's own verdict"
      log "           above first — a hang there is not a dispatch problem."
    fi
  else
    log "  VERDICT: FAIL — the scalar kernel itself computes different answers"
    log "           than westmere. Both paths are wrong, so this is a genuine"
    log "           algorithmic difference, not a dispatch problem."
  fi
  # Keep the file so a divergence can be diffed record by record.
  [ -s corpus-forced.out ] || rm -f corpus-forced.out
fi
log ""

log "=== DONE — send $LOG and everything under ./samples/ back ==="
