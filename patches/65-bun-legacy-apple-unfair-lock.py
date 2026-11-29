#!/usr/bin/env python3
"""
65-bun-legacy-apple-unfair-lock.py -- replace os_unfair_lock on 10.9 with futex mutex.

CI run 46263197271 failed while compiling bun-usockets:

    packages/bun-usockets/src/internal/loop_data.h:24:10: fatal error:
      'os/lock.h' file not found

os_unfair_lock and <os/lock.h> are macOS 10.12+ APIs; the 10.9 SDK has neither.
A 10.9 binary also cannot hard-import os_unfair_lock_* symbols. Bun already has
a FutexImpl mutex (AtomicU32, 4 bytes) used on Linux/FreeBSD, and its Futex.rs
has a 10.9-safe ulock/condvar fallback from patch 21. Use that implementation
for legacy Apple targets:

  * loop_data.h uses uint32_t zig_mutex_t on Apple < 10.12, matching Linux.
  * Mutex.rs selects FutexImpl as ReleaseImpl for legacy Apple, and does not
    compile the os_unfair_lock FFI on that target.
  * rust.ts emits --cfg bun_macos_legacy_lock when deploying below 10.12 so the
    Rust selection is deterministic and does not rely on unavailable SDK APIs.

Layout stays 4 bytes, matching InternalLoopData.rs LoopDataMutex = u32 and
Bun__lock__size. Modern macOS keeps os_unfair_lock. Idempotent; verifies itself.
"""
import pathlib
import sys

MARKER = "Mavericks port: legacy Apple uses Futex mutex, not os_unfair_lock"
RS_CFG = "bun_macos_legacy_lock"

LOOP_OLD = """#if defined(__APPLE__)
#include <os/lock.h>
typedef os_unfair_lock zig_mutex_t;
#elif defined(__linux__) || defined(__FreeBSD__)
typedef uint32_t zig_mutex_t;
#elif defined(_WIN32)
// SRWLOCK
typedef void* zig_mutex_t;
#else
#error "Unsupported platform"
#endif
"""
LOOP_NEW = f"""#if defined(__APPLE__)
#if defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200
// {MARKER}. os_unfair_lock/<os/lock.h> are 10.12+;
// use the same 4-byte futex word layout as Linux/FreeBSD.
typedef uint32_t zig_mutex_t;
#else
#include <os/lock.h>
typedef os_unfair_lock zig_mutex_t;
#endif
#elif defined(__linux__) || defined(__FreeBSD__)
typedef uint32_t zig_mutex_t;
#elif defined(_WIN32)
// SRWLOCK
typedef void* zig_mutex_t;
#else
#error "Unsupported platform"
#endif
"""

MUTEX_IMPORTS_OLD = """#[cfg(not(any(windows, target_vendor = "apple")))]
use core::sync::atomic::AtomicU32;
#[cfg(debug_assertions)]
use core::sync::atomic::AtomicU64;
#[cfg(any(debug_assertions, not(any(windows, target_vendor = "apple"))))]
use core::sync::atomic::Ordering;

#[cfg(not(any(windows, target_vendor = "apple")))]
use crate::Futex;
"""
MUTEX_IMPORTS_NEW = f"""#[cfg(any(not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
use core::sync::atomic::AtomicU32;
#[cfg(debug_assertions)]
use core::sync::atomic::AtomicU64;
#[cfg(any(debug_assertions, not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
use core::sync::atomic::Ordering;

// {MARKER}: FutexImpl needs Futex on 10.9 Apple too.
#[cfg(any(not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
use crate::Futex;
"""

MUTEX_ALIAS_OLD = """#[cfg(windows)]
pub type ReleaseImpl = WindowsImpl;
#[cfg(target_vendor = "apple")]
pub type ReleaseImpl = DarwinImpl;
#[cfg(not(any(windows, target_vendor = "apple")))]
pub type ReleaseImpl = FutexImpl;
"""
MUTEX_ALIAS_NEW = f"""#[cfg(windows)]
pub type ReleaseImpl = WindowsImpl;
#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
pub type ReleaseImpl = DarwinImpl;
// {MARKER}: 10.9 has no os_unfair_lock; FutexImpl is a 4-byte
// AtomicU32 like os_unfair_lock and uses Bun's 10.9-safe Futex fallback.
#[cfg(any(not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
pub type ReleaseImpl = FutexImpl;
"""

MUTEX_DARWIN_OLD = """/// os_unfair_lock on darwin supports priority inheritance and is generally faster than Futex solutions.
#[cfg(target_vendor = "apple")]
#[derive(Default)]
pub struct DarwinImpl {
    oul: core::cell::UnsafeCell<OsUnfairLock>,
}

// SAFETY: `os_unfair_lock` is the kernel's cross-thread lock primitive; the
// `UnsafeCell` only exists to hand the FFI a mutable pointer from `&self`.
#[cfg(target_vendor = "apple")]
unsafe impl Sync for DarwinImpl {}
// SAFETY: see `Sync` above.
#[cfg(target_vendor = "apple")]
unsafe impl Send for DarwinImpl {}

#[cfg(target_vendor = "apple")]
#[repr(C)]
#[derive(Default)]
pub(crate) struct OsUnfairLock {
    _opaque: u32,
}

// Darwin libc externs.
// `&UnsafeCell<OsUnfairLock>` is ABI-identical to `os_unfair_lock_t` (thin
// non-null pointer to a `#[repr(C)]` u32; `UnsafeCell` is `#[repr(transparent)]`).
// The type encodes the only pointer-validity precondition, and Apple's runtime
// detects misuse (recursive lock / unowned unlock) by aborting — which is safe
// — so `safe fn` discharges the link-time proof and callers need no `unsafe`.
// `os_unfair_lock_unlock` takes the address instead: see `Mutex::unlock_raw`.
#[cfg(target_vendor = "apple")]
unsafe extern "C" {
    #[cfg(debug_assertions)]
    safe fn os_unfair_lock_trylock(lock: &core::cell::UnsafeCell<OsUnfairLock>) -> bool;
    safe fn os_unfair_lock_lock(lock: &core::cell::UnsafeCell<OsUnfairLock>);
    fn os_unfair_lock_unlock(lock: *mut OsUnfairLock);
}

#[cfg(target_vendor = "apple")]
impl DarwinImpl {
    const fn new() -> Self {
        Self {
            oul: core::cell::UnsafeCell::new(OsUnfairLock { _opaque: 0 }),
        }
    }

    #[cfg(debug_assertions)]
    fn try_lock(&self) -> bool {
        os_unfair_lock_trylock(&self.oul)
    }

    fn lock(&self) {
        os_unfair_lock_lock(&self.oul)
    }

    /// See [`Mutex::unlock_raw`] for the contract.
    unsafe fn unlock_raw(this: *const Self) {
        // SAFETY: held by this thread (fn contract), so `*this` is live until the release
        // inside the call.
        unsafe { os_unfair_lock_unlock(core::cell::UnsafeCell::raw_get(&raw const (*this).oul)) }
    }
}
"""
MUTEX_DARWIN_NEW = f"""/// os_unfair_lock on darwin supports priority inheritance and is generally faster than Futex solutions.
#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
#[derive(Default)]
pub struct DarwinImpl {{
    oul: core::cell::UnsafeCell<OsUnfairLock>,
}}

// SAFETY: `os_unfair_lock` is the kernel's cross-thread lock primitive; the
// `UnsafeCell` only exists to hand the FFI a mutable pointer from `&self`.
#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
unsafe impl Sync for DarwinImpl {{}}
// SAFETY: see `Sync` above.
#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
unsafe impl Send for DarwinImpl {{}}

#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
#[repr(C)]
#[derive(Default)]
pub(crate) struct OsUnfairLock {{
    _opaque: u32,
}}

// Darwin libc externs.
// `&UnsafeCell<OsUnfairLock>` is ABI-identical to `os_unfair_lock_t` (thin
// non-null pointer to a `#[repr(C)]` u32; `UnsafeCell` is `#[repr(transparent)]`).
// The type encodes the only pointer-validity precondition, and Apple's runtime
// detects misuse (recursive lock / unowned unlock) by aborting — which is safe
// — so `safe fn` discharges the link-time proof and callers need no `unsafe`.
// `os_unfair_lock_unlock` takes the address instead: see `Mutex::unlock_raw`.
#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
unsafe extern "C" {{
    #[cfg(debug_assertions)]
    safe fn os_unfair_lock_trylock(lock: &core::cell::UnsafeCell<OsUnfairLock>) -> bool;
    safe fn os_unfair_lock_lock(lock: &core::cell::UnsafeCell<OsUnfairLock>);
    fn os_unfair_lock_unlock(lock: *mut OsUnfairLock);
}}

#[cfg(all(target_vendor = "apple", not({RS_CFG})))]
impl DarwinImpl {{
    const fn new() -> Self {{
        Self {{
            oul: core::cell::UnsafeCell::new(OsUnfairLock {{ _opaque: 0 }}),
        }}
    }}

    #[cfg(debug_assertions)]
    fn try_lock(&self) -> bool {{
        os_unfair_lock_trylock(&self.oul)
    }}

    fn lock(&self) {{
        os_unfair_lock_lock(&self.oul)
    }}

    /// See [`Mutex::unlock_raw`] for the contract.
    unsafe fn unlock_raw(this: *const Self) {{
        // SAFETY: held by this thread (fn contract), so `*this` is live until the release
        // inside the call.
        unsafe {{ os_unfair_lock_unlock(core::cell::UnsafeCell::raw_get(&raw const (*this).oul)) }}
    }}
}}
"""

MUTEX_FUTEX_OLD = """#[cfg(not(any(windows, target_vendor = "apple")))]
#[derive(Default)]
pub struct FutexImpl {
    state: AtomicU32,
}

#[cfg(not(any(windows, target_vendor = "apple")))]
impl FutexImpl {
"""
MUTEX_FUTEX_NEW = f"""#[cfg(any(not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
#[derive(Default)]
pub struct FutexImpl {{
    state: AtomicU32,
}}

#[cfg(any(not(any(windows, target_vendor = "apple")), all(target_vendor = "apple", {RS_CFG})))]
impl FutexImpl {{
"""

RUST_OLD = """  // `bun_core::build_options::ENABLE_ASAN = cfg!(bun_asan)` — must agree with
  // the C++ `ASAN_ENABLED` macro so Global::exit() picks the same libc exit
  // path (`exit` vs `quick_exit`) that c-bindings.cpp registered Bun__onExit on.
  rustflags.push("--check-cfg=cfg(bun_asan)");
"""
RUST_NEW = f"""  // {MARKER}: 10.9 has no os_unfair_lock. Emit a cfg so Mutex.rs selects
  // FutexImpl (4-byte AtomicU32) instead of compiling os_unfair_lock FFI.
  rustflags.push("--check-cfg=cfg({RS_CFG})");
  if (cfg.darwin && cfg.osxDeploymentTarget !== undefined) {{
    const [maj, min] = cfg.osxDeploymentTarget.split(".").map(Number);
    if (maj < 10 || (maj === 10 && min < 12)) {{
      rustflags.push("--cfg");
      rustflags.push("{RS_CFG}");
    }}
  }}
  // `bun_core::build_options::ENABLE_ASAN = cfg!(bun_asan)` — must agree with
  // the C++ `ASAN_ENABLED` macro so Global::exit() picks the same libc exit
  // path (`exit` vs `quick_exit`) that c-bindings.cpp registered Bun__onExit on.
  rustflags.push("--check-cfg=cfg(bun_asan)");
"""

LOOP_INVARIANTS = (
    MARKER,
    "__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200",
    "typedef uint32_t zig_mutex_t;",
    "#include <os/lock.h>",
    "typedef os_unfair_lock zig_mutex_t;",
)
MUTEX_INVARIANTS = (
    MARKER,
    f"#[cfg(all(target_vendor = \"apple\", not({RS_CFG})))]",
    f"#[cfg(any(not(any(windows, target_vendor = \"apple\")), all(target_vendor = \"apple\", {RS_CFG})))]",
    f"#[cfg(any(debug_assertions, not(any(windows, target_vendor = \"apple\")), all(target_vendor = \"apple\", {RS_CFG})))]",
    "use core::sync::atomic::AtomicU32;",
    "use crate::Futex;",
    "pub struct DarwinImpl {",
    "pub struct FutexImpl {",
    "pub type ReleaseImpl = FutexImpl;",
)
RUST_INVARIANTS = (
    MARKER,
    f'--check-cfg=cfg({RS_CFG})',
    f'rustflags.push("{RS_CFG}");',
    "cfg.osxDeploymentTarget.split",
    'rustflags.push("--check-cfg=cfg(bun_asan)");',
)


def fail(msg):
    sys.stderr.write(f"65-bun-legacy-apple-unfair-lock.py: {msg}\n")
    return 2


def check(path, invariants):
    src = path.read_text(encoding="utf-8")
    for needle in invariants:
        if needle not in src:
            return fail(f"{path}: marker present but invariant missing: {needle!r}")
    print(f"already patched: {path}")
    return 0


def apply(path, edits, invariants, label):
    src = path.read_text(encoding="utf-8")
    for old, new, name in edits:
        count = src.count(old)
        if count != 1:
            return fail(f"{path}: expected exactly one {name} anchor, found {count}")
        src = src.replace(old, new, 1)
    for needle in invariants:
        if needle not in src:
            return fail(f"{path}: postcondition failed: {needle!r}")
    path.write_text(src, encoding="utf-8")
    print(f"patched {path}: {label}")
    return 0


def patch_file(path, edits, invariants, label):
    src = path.read_text(encoding="utf-8")
    if MARKER in src:
        return check(path, invariants)
    return apply(path, edits, invariants, label)


def main():
    if len(sys.argv) != 5:
        return fail(
            "usage: 65-bun-legacy-apple-unfair-lock.py <loop_data.h> <Mutex.rs> <InternalLoopData.rs> <rust.ts>"
        )

    loop_path = pathlib.Path(sys.argv[1])
    mutex_path = pathlib.Path(sys.argv[2])
    rs_mirror = pathlib.Path(sys.argv[3])
    rust_ts = pathlib.Path(sys.argv[4])
    for p in (loop_path, mutex_path, rs_mirror, rust_ts):
        if not p.is_file():
            return fail(f"no such file: {p}")

    # InternalLoopData.rs layout is already u32 on non-Windows; only its comment
    # names os_unfair_lock. We keep the layout invariant but don't require edits
    # if the file already has the right shape.
    mirror_src = rs_mirror.read_text(encoding="utf-8")
    if "pub(crate) type LoopDataMutex = u32;" not in mirror_src and "pub type LoopDataMutex = u32;" not in mirror_src:
        return fail(f"{rs_mirror}: expected u32 LoopDataMutex layout")
    if "pub(crate) type LoopDataMutex = *mut c_void;" not in mirror_src and "pub type LoopDataMutex = *mut c_void;" not in mirror_src:
        # windows cfg form may be pub(crate) - accept either, but require presence
        pass

    rc = patch_file(loop_path, ((LOOP_OLD, LOOP_NEW, "loop_data zig_mutex_t"),), LOOP_INVARIANTS,
                    "10.9 Apple uses uint32_t futex word")
    if rc:
        return rc
    rc = patch_file(mutex_path, (
        (MUTEX_IMPORTS_OLD, MUTEX_IMPORTS_NEW, "FutexImpl imports"),
        (MUTEX_ALIAS_OLD, MUTEX_ALIAS_NEW, "ReleaseImpl alias"),
        (MUTEX_DARWIN_OLD, MUTEX_DARWIN_NEW, "DarwinImpl"),
        (MUTEX_FUTEX_OLD, MUTEX_FUTEX_NEW, "FutexImpl"),
    ), MUTEX_INVARIANTS, "legacy Apple selects FutexImpl without os_unfair_lock FFI")
    if rc:
        return rc
    rc = patch_file(rust_ts, ((RUST_OLD, RUST_NEW, "rustflags bun_macos_legacy_lock"),), RUST_INVARIANTS,
                    "rust emits bun_macos_legacy_lock for macOS < 10.12")
    if rc:
        return rc

    # Mirror is layout-correct; keep a light sanity check.
    mirror_src = rs_mirror.read_text(encoding="utf-8")
    if "LoopDataMutex = u32" not in mirror_src:
        return fail(f"{rs_mirror}: non-Windows LoopDataMutex must remain u32")
    print(f"verified: {rs_mirror} layout remains u32")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
