#!/usr/bin/env python3
"""
56-bun-libarchive-no-at-apis-legacy-sdk.py — keep libarchive on 10.9 APIs.

CI run 46237049710 failed with:

    ../../vendor/libarchive/libarchive/archive_read_disk_entry_from_file.c:272:13:
      error: call to undeclared function 'readlinkat';
      ISO C99 and later do not support implicit function declarations

Bun's libarchive dependency writes a static config.h for every POSIX target.
It unconditionally defines HAVE_FDOPENDIR, HAVE_FSTATAT, HAVE_FUTIMENS,
HAVE_LINKAT, HAVE_OPENAT, HAVE_READLINKAT, HAVE_UNLINKAT and HAVE_UTIMENSAT,
but those *at/fdopendir/futimens APIs arrived in OS X 10.10 and are absent
from the 10.9 SDK. A bare declaration would only trade the compile error for
a hard dyld import, so force libarchive's portable readlink/chdir/fopen
fallbacks when the deployment target is 10.9.

Modern macOS and Linux targets keep the fast paths unchanged. Idempotent;
verifies its own invariants.
"""
import pathlib
import sys

MARKER = "Mavericks port: macOS 10.9 lacks the *at APIs"

OLD_POSIX = '''  "HAVE_FCHDIR", "HAVE_FCHMOD", "HAVE_FCHOWN", "HAVE_FCNTL", "HAVE_FDOPENDIR",
  "HAVE_FNMATCH", "HAVE_FORK", "HAVE_FSEEKO", "HAVE_FSTATAT", "HAVE_FSTATVFS",
  "HAVE_FTRUNCATE", "HAVE_FUTIMENS", "HAVE_FUTIMES", "HAVE_GETEGID", "HAVE_GETEUID",
  "HAVE_GETGRGID_R", "HAVE_GETGRNAM_R", "HAVE_GETLINE", "HAVE_GETPWNAM_R",
  "HAVE_GETPWUID_R", "HAVE_GMTIME_R", "HAVE_LCHOWN", "HAVE_LINK", "HAVE_LINKAT",
  "HAVE_LOCALTIME_R", "HAVE_LSTAT", "HAVE_LUTIMES", "HAVE_MKFIFO", "HAVE_MKNOD",
  "HAVE_MKSTEMP", "HAVE_NL_LANGINFO", "HAVE_OPENAT", "HAVE_PIPE", "HAVE_POLL",
  "HAVE_POSIX_SPAWNP", "HAVE_READLINK", "HAVE_READLINKAT", "HAVE_SELECT",
  "HAVE_SETENV", "HAVE_SIGACTION", "HAVE_STATVFS", "HAVE_STRERROR_R",
  "HAVE_SYMLINK", "HAVE_SYSCONF", "HAVE_TCGETATTR", "HAVE_TCSETATTR", "HAVE_TIMEGM",
  "HAVE_UNLINKAT", "HAVE_UNSETENV", "HAVE_UTIME", "HAVE_UTIMENSAT", "HAVE_UTIMES",
'''

NEW_POSIX = '''  "HAVE_FCHDIR", "HAVE_FCHMOD", "HAVE_FCHOWN", "HAVE_FCNTL",
  "HAVE_FNMATCH", "HAVE_FORK", "HAVE_FSEEKO", "HAVE_FSTATVFS",
  "HAVE_FTRUNCATE", "HAVE_FUTIMES", "HAVE_GETEGID", "HAVE_GETEUID",
  "HAVE_GETGRGID_R", "HAVE_GETGRNAM_R", "HAVE_GETLINE", "HAVE_GETPWNAM_R",
  "HAVE_GETPWUID_R", "HAVE_GMTIME_R", "HAVE_LCHOWN", "HAVE_LINK",
  "HAVE_LOCALTIME_R", "HAVE_LSTAT", "HAVE_LUTIMES", "HAVE_MKFIFO", "HAVE_MKNOD",
  "HAVE_MKSTEMP", "HAVE_NL_LANGINFO", "HAVE_PIPE", "HAVE_POLL",
  "HAVE_POSIX_SPAWNP", "HAVE_READLINK", "HAVE_SELECT",
  "HAVE_SETENV", "HAVE_SIGACTION", "HAVE_STATVFS", "HAVE_STRERROR_R",
  "HAVE_SYMLINK", "HAVE_SYSCONF", "HAVE_TCGETATTR", "HAVE_TCSETATTR", "HAVE_TIMEGM",
  "HAVE_UNSETENV", "HAVE_UTIME", "HAVE_UTIMES",
'''

OLD_PLATFORM = r'''  const platform = cfg.windows ? WINDOWS : `${POSIX}\n${cfg.darwin ? DARWIN : cfg.freebsd ? FREEBSD : LINUX}`;
'''

NEW_PLATFORM = r'''  // Mavericks port: macOS 10.9 lacks the *at APIs and fdopendir/futimens.
  // Bun's static config.h used to define them for every POSIX target, which
  // made libarchive emit calls the 10.9 SDK cannot declare and dyld cannot
  // resolve. Keep the portable fallbacks for 10.9 only.
  const osxParts = (cfg.osxDeploymentTarget ?? "").split(".").map(Number);
  const legacyMacOS = cfg.darwin && (osxParts[0] < 10 || (osxParts[0] === 10 && osxParts[1] < 10));
  const modernAtApis = legacyMacOS ? "" : def1([
    "HAVE_FDOPENDIR", "HAVE_FSTATAT", "HAVE_FUTIMENS", "HAVE_LINKAT",
    "HAVE_OPENAT", "HAVE_READLINKAT", "HAVE_UNLINKAT", "HAVE_UTIMENSAT",
  ]) + "\n";
  const platform = cfg.windows ? WINDOWS : `${POSIX}${modernAtApis}\n${cfg.darwin ? DARWIN : cfg.freebsd ? FREEBSD : LINUX}`;
'''

INVARIANTS = (
    MARKER,
    '"HAVE_FCHDIR", "HAVE_FCHMOD", "HAVE_FCHOWN", "HAVE_FCNTL",',
    '"HAVE_POSIX_SPAWNP", "HAVE_READLINK", "HAVE_SELECT",',
    "const osxParts = (cfg.osxDeploymentTarget ?? \"\").split(\".\").map(Number);",
    "const legacyMacOS = cfg.darwin",
    "const modernAtApis = legacyMacOS ?",
    "${POSIX}${modernAtApis}",
    '"HAVE_READLINKAT"',
)


def fail(msg):
    sys.stderr.write(f"56-bun-libarchive-no-at-apis-legacy-sdk.py: {msg}\n")
    return 2


def main():
    if len(sys.argv) != 2:
        return fail("usage: 56-bun-libarchive-no-at-apis-legacy-sdk.py <bun/scripts/build/deps/libarchive.ts>")

    p = pathlib.Path(sys.argv[1])
    if not p.is_file():
        return fail(f"no such file: {p}")

    src = p.read_text(encoding="utf-8")
    if MARKER in src:
        for needle in INVARIANTS:
            if needle not in src:
                return fail(f"{p}: marker present but invariant missing: {needle!r}")
        print(f"already patched: {p}")
        return 0

    for old, new, label in (
        (OLD_POSIX, NEW_POSIX, "POSIX config.h list"),
        (OLD_PLATFORM, NEW_PLATFORM, "configH platform selection"),
    ):
        count = src.count(old)
        if count != 1:
            return fail(f"{p}: expected exactly one {label} anchor, found {count}")
        src = src.replace(old, new, 1)

    for needle in INVARIANTS:
        if needle not in src:
            return fail(f"{p}: postcondition failed: {needle!r} missing")

    p.write_text(src, encoding="utf-8")
    print(f"patched {p}: 10.9 libarchive uses portable path fallbacks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
