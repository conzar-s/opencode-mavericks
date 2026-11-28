#!/usr/bin/env python3
"""
27-bun-sys-preadv-pwritev.py — runtime-resolve macOS `preadv`/`pwritev`.

The `bun.sys` gather-IO wrappers call the Darwin `$NOCANCEL` variants
(`preadv$NOCANCEL` / `pwritev$NOCANCEL`) unconditionally on macOS. Unlike
`readv$NOCANCEL` / `writev$NOCANCEL` (which arrived in 10.12 and exist in the
10.15 SDK), `preadv(2)` / `pwritev(2)` are macOS 11.0+ syscalls — the 10.15
SDK's libSystem.tbd exports no form of them, so the final bun link fails with
"symbol(s) not found for architecture x86_64", and a Mavericks runtime could
never provide them anyway.

This mirrors the patch-21 `__ulock_wait2` pattern: resolve the `$NOCANCEL`
symbol once at runtime via `dlsym_with_handle!`; on macOS < 11 the miss falls
back to a per-iovec `pread` / `pwrite` loop with identical offset semantics
(short-write tolerant, EINTR retried). `writev`/`readv` are untouched — their
`$NOCANCEL` symbols are 10.12+, so they link and run everywhere we target.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "fn resolve_preadv_nocancel() -> Option<PreadvFn>"
if MARKER in src:
    sys.stdout.write("lib.rs: already patched — OK\n")
    sys.exit(0)

HELPERS = '''// ──────────────────────────────────────────────────────────────────────────
// `preadv(2)` / `pwritev(2)` — macOS 11.0+ syscalls. The `$NOCANCEL` variants
// are 11.0+ too (unlike `readv$NOCANCEL` / `writev$NOCANCEL`, which arrived in
// 10.12 and exist in the 10.15 SDK), so a Mavericks binary must not reference
// them at all. Resolve at runtime; a miss (macOS < 11) falls back to a
// per-iovec `pread` / `pwrite` loop with identical offset semantics.
// ──────────────────────────────────────────────────────────────────────────
#[cfg(target_os = "macos")]
type PreadvFn = unsafe extern "C" fn(
    core::ffi::c_int,
    *const libc::iovec,
    core::ffi::c_int,
    libc::off_t,
) -> isize;
#[cfg(target_os = "macos")]
type PwritevFn = unsafe extern "C" fn(
    core::ffi::c_int,
    *const libc::iovec,
    core::ffi::c_int,
    libc::off_t,
) -> isize;

#[cfg(target_os = "macos")]
fn resolve_preadv_nocancel() -> Option<PreadvFn> {
    dlsym_with_handle!(PreadvFn, "preadv$NOCANCEL", Some(libc::RTLD_DEFAULT))
}

#[cfg(target_os = "macos")]
fn resolve_pwritev_nocancel() -> Option<PwritevFn> {
    dlsym_with_handle!(PwritevFn, "pwritev$NOCANCEL", Some(libc::RTLD_DEFAULT))
}

#[cfg(target_os = "macos")]
fn preadv_macos(fd: Fd, vecs: &[PlatformIoVec], position: i64) -> Maybe<usize> {
    if let Some(preadv) = resolve_preadv_nocancel() {
        loop {
            // SAFETY: `PlatformIoVec` is `libc::iovec`; the kernel writes
            // through each `iov_base`, never the array itself.
            let rc = unsafe {
                preadv(
                    fd.native(),
                    vecs.as_ptr(),
                    vecs.len() as core::ffi::c_int,
                    position,
                )
            };
            if rc < 0 {
                let e = last_errno();
                if e == libc::EINTR {
                    continue;
                }
                return Err(Error::from_code_int(e, Tag::preadv).with_fd(fd));
            }
            return Ok(rc as usize);
        }
    }
    let mut total: usize = 0;
    let mut pos = position;
    for vec in vecs {
        let rc = loop {
            // SAFETY: `vec.iov_base` / `vec.iov_len` name a writable buffer.
            let rc = unsafe { libc::pread(fd.native(), vec.iov_base, vec.iov_len, pos) };
            if rc >= 0 {
                break rc;
            }
            let e = last_errno();
            if e != libc::EINTR {
                return Err(Error::from_code_int(e, Tag::preadv).with_fd(fd));
            }
        };
        let n = rc as usize;
        total += n;
        pos = pos.wrapping_add(n as i64);
        if n == 0 || n < vec.iov_len {
            break;
        }
    }
    Ok(total)
}

#[cfg(target_os = "macos")]
fn pwritev_macos(fd: Fd, vecs: &[PlatformIoVecConst], offset: i64) -> Maybe<usize> {
    if let Some(pwritev) = resolve_pwritev_nocancel() {
        loop {
            // SAFETY: `PlatformIoVecConst` is layout-identical to `libc::iovec`
            // (asserted above); pwritev(2) only reads each `iov_base`.
            let rc = unsafe {
                pwritev(
                    fd.native(),
                    vecs.as_ptr().cast::<libc::iovec>(),
                    vecs.len() as core::ffi::c_int,
                    offset,
                )
            };
            if rc < 0 {
                let e = last_errno();
                if e == libc::EINTR {
                    continue;
                }
                return Err(Error::from_code_int(e, Tag::pwritev));
            }
            return Ok(rc as usize);
        }
    }
    let mut total: usize = 0;
    let mut pos = offset;
    for vec in vecs {
        let rc = loop {
            // SAFETY: `vec.base` / `vec.len` name a readable buffer.
            let rc = unsafe {
                libc::pwrite(fd.native(), vec.base.cast::<libc::c_void>(), vec.len, pos)
            };
            if rc >= 0 {
                break rc;
            }
            let e = last_errno();
            if e != libc::EINTR {
                return Err(Error::from_code_int(e, Tag::pwritev));
            }
        };
        let n = rc as usize;
        total += n;
        pos = pos.wrapping_add(n as i64);
        if n < vec.len {
            break;
        }
    }
    Ok(total)
}

/// `bun.sys.pwritev` — gather-write at `offset`. Returns bytes written
/// (may be less than the sum of `vecs` lengths on a short write).
pub fn pwritev(fd: Fd, vecs: &[PlatformIoVecConst], offset: i64) -> Maybe<usize> {
'''
ANCHOR_FN = '''/// `bun.sys.pwritev` — gather-write at `offset`. Returns bytes written
/// (may be less than the sum of `vecs` lengths on a short write).
pub fn pwritev(fd: Fd, vecs: &[PlatformIoVecConst], offset: i64) -> Maybe<usize> {
'''
if src.count(ANCHOR_FN) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one pwritev fn header; found {src.count(ANCHOR_FN)}\\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_FN, HELPERS)

ANCHOR_PW = '''        #[cfg(target_os = "macos")]
        loop {
            // macOS: `pwritev$NOCANCEL`, retried on EINTR.
            // SAFETY: `fd` is a live descriptor; `vecs` gives an exact
            // (ptr, len) pair of layout-compatible iovecs (asserted above).
            let rc = unsafe {
                nocancel::pwritev(
                    fd.native(),
                    vecs.as_ptr().cast::<libc::iovec>(),
                    vecs.len() as core::ffi::c_int,
                    offset,
                )
            };
            if rc < 0 {
                let e = last_errno();
                if e == libc::EINTR {
                    continue;
                }
                return Err(Error::from_code_int(e, Tag::pwritev));
            }
            return Ok(rc as usize);
        }
'''
REPL_PW = '''        #[cfg(target_os = "macos")]
        return pwritev_macos(fd, vecs, offset);
'''
if src.count(ANCHOR_PW) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one pwritev macOS arm; found {src.count(ANCHOR_PW)}\\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_PW, REPL_PW)

ANCHOR_PR = '''        #[cfg(target_os = "macos")]
        loop {
            // SAFETY: see `readv`. `preadv$NOCANCEL`, retried on EINTR.
            let rc = unsafe {
                nocancel::preadv(
                    fd.native(),
                    vecs.as_ptr(),
                    vecs.len() as core::ffi::c_int,
                    position,
                )
            };
            if rc < 0 {
                let e = last_errno();
                if e == libc::EINTR {
                    continue;
                }
                return Err(Error::from_code_int(e, Tag::preadv).with_fd(fd));
            }
            return Ok(rc as usize);
        }
'''
REPL_PR = '''        #[cfg(target_os = "macos")]
        return preadv_macos(fd, vecs, position);
'''
if src.count(ANCHOR_PR) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one preadv macOS arm; found {src.count(ANCHOR_PR)}\\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_PR, REPL_PR)

ANCHOR_EXTERN = '''        #[link_name = "pwritev$NOCANCEL"]
        pub(crate) fn pwritev(
            fd: c_int,
            iov: *const libc::iovec,
            iovcnt: c_int,
            off: libc::off_t,
        ) -> isize;
        #[link_name = "preadv$NOCANCEL"]
        pub(crate) fn preadv(
            fd: c_int,
            iov: *const libc::iovec,
            iovcnt: c_int,
            off: libc::off_t,
        ) -> isize;
'''
# remove the two macOS-11-only externs (nothing references them anymore)
if src.count(ANCHOR_EXTERN) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one nocancel preadv/pwritev extern block; found {src.count(ANCHOR_EXTERN)}\\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_EXTERN, "")

p.write_text(src)
sys.stdout.write("lib.rs: patched (preadv/pwritev runtime-resolved + fallback)\n")
sys.exit(0)