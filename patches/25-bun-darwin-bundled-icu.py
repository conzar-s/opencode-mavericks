#!/usr/bin/env python3
"""
25-bun-darwin-bundled-icu.py — link the bundled static ICU on macOS instead of
the system icucore.

bun.ts systemLibs() links the SYSTEM ICU on Darwin (-licucore). That is the
right call on modern macOS, where the OS ships an ICU new enough to satisfy
every API the JSC/WTF code references (the fork evaluates its ICU-version
gates at COMPILE time against the header version in
deps/WebKit/ICU/Headers, and ICU 74.2 headers were used). But the 10.15 SDK's
icucore is ICU 65 and runtime icucore on Mavericks-era systems is ICU 64 or
older: both lack the ICU-72-era symbols JSC uses (Intl.ListFormat,
NumberRangeFormatter, Temporal/timezone helpers), so the final link fails and
the binary could not run on Mavericks even if it linked.

The recipe (build-icu-mojave.sh) therefore builds ICU 74.2 — the exact
version the WebKit headers describe — statically with the data packaged into
libicudata.a. When the BUN_MACOS_ICU_ROOT env var is set at configure time,
systemLibs() substitutes those three archives for -licucore (same order as
the Linux system-ICU case: data, i18n, uc, since the archives are mutually
dependent). Nothing else references icucore; the binary's only ICU symbols
now come from the bundled archives.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "const bundledIcuRoot = process.env.BUN_MACOS_ICU_ROOT;"
if MARKER in src:
    sys.stdout.write("bun.ts: already patched — OK\n")
    sys.exit(0)

ANCHOR = """  if (cfg.darwin) {
    // icucore: system ICU framework.
    // resolv: DNS resolution (getaddrinfo et al).
    libs.push("-licucore", "-lresolv");
  }
"""
if src.count(ANCHOR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one darwin systemLibs anchor; found {src.count(ANCHOR)}\n"
    )
    sys.exit(1)

REPLACEMENT = """  if (cfg.darwin) {
    // icucore: system ICU framework.
    // resolv: DNS resolution (getaddrinfo et al).
    const bundledIcuRoot = process.env.BUN_MACOS_ICU_ROOT;
    if (bundledIcuRoot) {
      // Mavericks port: the SDK's system icucore cannot provide the ICU-72+ API
      // surface JSC needs (see build-icu-mojave.sh). Link the bundled static
      // ICU 74.2 build instead — same ordering as the Linux system-ICU case.
      libs.push(
        `${bundledIcuRoot}/lib/libicudata.a`,
        `${bundledIcuRoot}/lib/libicui18n.a`,
        `${bundledIcuRoot}/lib/libicuuc.a`,
      );
    } else {
      libs.push("-licucore");
    }
    libs.push("-lresolv");
  }
"""
src = src.replace(ANCHOR, REPLACEMENT)
p.write_text(src)
sys.stdout.write("bun.ts: patched (darwin bundled-ICU link)\\n")
sys.exit(0)