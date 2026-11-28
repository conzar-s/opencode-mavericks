#!/usr/bin/env python3
"""\
05-webkit-jsc-shell-icu.py — let the JSC dev shells (bin/jsc, bin/mya,
bin/testFFI) link against an older SDK (e.g. the MacOSX10.15.sdk fallback).

JSC's Intl/Temporal code references ICU-72+ C APIs that the 10.15 SDK's system
libicucore does not export — ulistfmt_openForType, unumrf_close/Result,
ucal_getHostTimeZone, ucal_getTimeZoneOffsetFromLocal, udtitvfmt_formatCalendarToResult,
ubrk_clone, ... — so the shell executables in JavaScriptCore/shell cannot link
against the 10.15 system ICU (a fresh SDK's libicucore does export them, which
is why no-AVX-on-a-new-macOS builds fine).

These shells are build-only for this port: the shipped artifact is the
`opencode` executable, which links Bun's own bundled ICU (built from source
with the same SDK, so all the new symbols exist there). Let the linker leave
any still-unresolved symbols (ICU + the external-mimalloc mi_* in mya, whose
link line upstream never gained the mimalloc-obj append) as runtime lookups
instead of failing the link. The shells are never run on Mavericks.

Directory-local: everything add_link_options() touches here is a dev shell.
The three static archives (libWTF/libJavaScriptCore/libbmalloc) keep their
archive builds untouched.

Idempotent: applying twice is a no-op; the add_link_options line is the
invariant.
"""
import sys
import pathlib

ANCHOR = 'set(jsc_SOURCES ../jsc.cpp ../tools/JSDollarVMShell.cpp)'

GUARD = [
    'if (APPLE)',
    '    # Mavericks port (older SDK, e.g. 10.15 fallback): JSC Intl/Temporal needs ICU-72+ symbols that the',
    '    # 10.15 system libicucore does not export, so the dev shells in this',
    '    # directory cannot link against it. They are build-only here (the opencode',
    "    # binary links Bun's own bundled ICU), so allow unresolved symbols instead of",
    '    # failing the link. Never run on Mavericks.',
    '    add_link_options(-Wl,-undefined,dynamic_lookup)',
    'endif ()',
    '',
    '',
]


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: 05-webkit-jsc-shell-icu.py <JavaScriptCore/shell/CMakeLists.txt>\n")
        return 2
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.stderr.write(f"05-webkit-jsc-shell-icu.py: missing {path}\n")
        return 2
    lines = path.read_text().splitlines()

    if any('add_link_options(-Wl,-undefined,dynamic_lookup)' in l for l in lines):
        sys.stdout.write(f"{path}: already patched — OK\n")
        return 0

    for idx, l in enumerate(lines):
        if l.strip() == ANCHOR:
            lines = lines[:idx] + GUARD + lines[idx:]
            path.write_text('\n'.join(lines) + '\n')
            sys.stdout.write(f"{path}: patched (shells link with -undefined dynamic_lookup)\n")
            return 0

    sys.stderr.write(f"{path}: expected '{ANCHOR}' not found\n")
    return 2


if __name__ == '__main__':
    sys.exit(main())