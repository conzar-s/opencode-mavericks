#!/usr/bin/env python3
"""
21-bun-futex-ulock-wait2.py — make bun's Darwin futex work on OS X 10.9.

Upstream hardcodes `supports_ulock_wait2 = true` and links all three private
libSystem symbols (`__ulock_wait2`, `__ulock_wait`, `__ulock_wake`). The oldest
one is macOS 11.0.1+, and the other two appeared in macOS 10.12. A binary
linked for 10.9 must not have ANY of them as undefined symbols: dyld resolves
lazy imports at process start and would refuse to launch with "Symbol not
found" before a fallback could run.

This patch therefore:

  * bun/src/sys/lib.rs — deletes the extern declarations and inline wrappers
    for all three symbols. Leaving even an unused `#[inline] pub` wrapper can
    emit a hard relocation from the Rust staticlib. `UL::bits` is made public
    so the runtime-resolved function pointers can take the packed u32 flags.
    The `bun.darwin` module's `c_void` import is dropped with the wrappers,
    because this crate is built with `-D unused-imports`.

  * bun/src/threading/Futex.rs — resolves all three symbols with
    `bun_sys::dlsym_with_handle!`, uses wait2 when present (10.12 fallback to
    wait when it is not), and when neither private syscall is available uses a
    pthread mutex/condvar registry keyed by futex address. The fallback keeps
    wake/wait ordering, broadcast, timeouts, and spurious-wake semantics.

Idempotent; verifies its own invariants.
"""
import re
import sys
import pathlib

LIB_MARKER = "MCAVERICKS_FUTEX_ULOCK_RUNTIME_ONLY"
FUTEX_MARKER = "MAVERICKS_FUTEX_CONDVAR_FALLBACK"

# ── bun/src/sys/lib.rs ─────────────────────────────────────────────────────
def patch_lib(path):
    p = pathlib.Path(path)
    src = p.read_text()
    applied = 0

    # Delete the private-symbol extern block. The comment anchor is specific to
    # the ulock block, so no other `unsafe extern "C"` block can be caught.
    extern_re = re.compile(
        r'    unsafe extern "C" \{\n'
        r'        // Private libSystem symbols[^\n]*\n'
        r'.*?'
        r'^    \}\n',
        re.S | re.M,
    )
    if re.search(r'#\[link_name = "__ulock', src):
        src, n = extern_re.subn(
            "    // Mavericks port: every __ulock_* private libSystem symbol is\n"
            "    // resolved at runtime by threading::Futex. No extern declaration\n"
            "    // may remain here: even an unused one emits a dyld-visible import.\n",
            src,
            count=1,
        )
        if n != 1:
            print("ERROR: lib.rs ulock extern block did not match exactly once", file=sys.stderr)
            sys.exit(1)
        applied += n

    # Delete all three inline wrappers. This regex covers both the pristine
    # tree (three wrappers) and an already-partially-patched tree from the
    # earlier wait2-only patch (two wrappers).
    wrapper_re = re.compile(
        r'    /// # Safety\n'
        r'    /// `addr` must point to readable memory of at least 4 bytes \(the futex word\)\.\n'
        r'.*?'
        r'unsafe \{ __ulock_wake_raw\(flags\.bits\(\), addr, wake_value\) \}\n'
        r'    \}\n',
        re.S,
    )
    if re.search(r'pub unsafe fn __ulock_(?:wait|wait2|wake)\(', src):
        src, n = wrapper_re.subn("", src, count=1)
        if n != 1:
            print("ERROR: lib.rs ulock wrapper block did not match exactly once", file=sys.stderr)
            sys.exit(1)
        applied += n

    # UL::bits: pub(crate) → pub (Futex.rs encodes the raw u32 operation bits).
    old_bits = (
        "        #[inline]\n"
        "        pub(crate) const fn bits(self) -> u32 {\n"
        "            (self.op as u32)"
    )
    new_bits = (
        "        #[inline]\n"
        "        pub const fn bits(self) -> u32 {\n"
        "            (self.op as u32)"
    )
    if old_bits in src:
        if src.count(old_bits) != 1:
            print("ERROR: lib.rs expected exactly one UL::bits anchor", file=sys.stderr)
            sys.exit(1)
        src = src.replace(old_bits, new_bits)
        applied += 1
    elif new_bits not in src:
        print("ERROR: lib.rs UL::bits anchor not found", file=sys.stderr)
        sys.exit(1)

    # Once the ulock externs/wrappers are gone, c_void is no longer used in
    # bun.darwin. The crate is built with -D unused-imports, so keep only c_char.
    # There are other `use core::ffi::{c_char, c_void};` lines in this file;
    # scope the replacement to the darwin module to avoid touching them.
    darwin_start = src.find('#[cfg(target_os = "macos")]\npub mod darwin {')
    darwin_end = src.find('\n#[cfg(not(target_os = "macos"))]\npub mod darwin {}', darwin_start)
    if darwin_start < 0 or darwin_end < 0:
        print("ERROR: lib.rs darwin module boundaries not found", file=sys.stderr)
        sys.exit(1)
    darwin = src[darwin_start:darwin_end]
    old_darwin_import = "    use core::ffi::{c_char, c_void};\n"
    new_darwin_import = "    use core::ffi::c_char;\n"
    if old_darwin_import in darwin:
        if darwin.count(old_darwin_import) != 1:
            print("ERROR: lib.rs expected exactly one darwin c_void import", file=sys.stderr)
            sys.exit(1)
        darwin = darwin.replace(old_darwin_import, new_darwin_import, 1)
        src = src[:darwin_start] + darwin + src[darwin_end:]
        applied += 1

    if LIB_MARKER not in src:
        marker = (
            "    // " + LIB_MARKER + ": all __ulock_* symbols are dlsym-only.\n"
            "    // A hard import makes OS X 10.9's dyld reject the process at launch.\n"
        )
        anchor = "    /// Darwin `struct kevent64_s` (extended kevent with 2-slot `ext[]`).\n"
        if src.count(anchor) != 1:
            print("ERROR: lib.rs kevent64 anchor not found", file=sys.stderr)
            sys.exit(1)
        src = src.replace(anchor, marker + anchor)
        applied += 1

    errs = []
    if LIB_MARKER not in src:
        errs.append("runtime-only marker missing")
    for needle in (
        '#[link_name = "__ulock',
        "fn __ulock_wait_raw",
        "fn __ulock_wait2_raw",
        "fn __ulock_wake_raw",
        "pub unsafe fn __ulock_wait(",
        "pub unsafe fn __ulock_wait2(",
        "pub unsafe fn __ulock_wake(",
    ):
        if needle in src:
            errs.append("leftover " + needle)
    if new_bits not in src:
        errs.append("UL::bits not public")
    if old_bits in src:
        errs.append("UL::bits still pub(crate)")
    darwin_start = src.find('#[cfg(target_os = "macos")]\npub mod darwin {')
    darwin_end = src.find('\n#[cfg(not(target_os = "macos"))]\npub mod darwin {}', darwin_start)
    darwin = src[darwin_start:darwin_end] if darwin_start >= 0 and darwin_end > darwin_start else ""
    if new_darwin_import not in darwin:
        errs.append("darwin import not narrowed to c_char")
    if "c_void" in darwin:
        errs.append("darwin still imports/uses c_void")
    if errs:
        print("ERROR: lib.rs — " + "; ".join(errs), file=sys.stderr)
        sys.exit(1)

    p.write_text(src)
    return applied


# ── bun/src/threading/Futex.rs ─────────────────────────────────────────────
NEW_DARWIN_MODULE = r'''#[cfg(target_vendor = "apple")]
mod darwin_impl {
    use super::*;
    use bun_core::time::NS_PER_US;
    use bun_sys::darwin as c;
    use core::ffi::{c_int, c_void};
    use core::sync::atomic::AtomicUsize;
    use std::collections::HashMap;
    use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, Weak};
    use std::time::{Duration, Instant};

    // MAVERICKS_FUTEX_CONDVAR_FALLBACK: OS X 10.9 has none of the private
    // __ulock_* symbols. Resolve all three at runtime; if even __ulock_wait /
    // __ulock_wake are absent, use a pthread mutex/condvar keyed by address.
    type UlockWait2Fn = unsafe extern "C" fn(u32, *const c_void, u64, u64, u64) -> c_int;
    type UlockWaitFn = unsafe extern "C" fn(u32, *const c_void, u64, u32) -> c_int;
    type UlockWakeFn = unsafe extern "C" fn(u32, *const c_void, u64) -> c_int;

    fn resolve_ulock_wait2() -> Option<UlockWait2Fn> {
        // dlsym_with_handle! caches per (type, name) — a None stays cached.
        bun_sys::dlsym_with_handle!(UlockWait2Fn, "__ulock_wait2", Some(libc::RTLD_DEFAULT))
    }

    fn resolve_ulock_wait() -> Option<UlockWaitFn> {
        bun_sys::dlsym_with_handle!(UlockWaitFn, "__ulock_wait", Some(libc::RTLD_DEFAULT))
    }

    fn resolve_ulock_wake() -> Option<UlockWakeFn> {
        bun_sys::dlsym_with_handle!(UlockWakeFn, "__ulock_wake", Some(libc::RTLD_DEFAULT))
    }

    // ── 10.9 fallback: one condvar per futex address ──────────────────────
    #[derive(Default)]
    struct FallbackState {
        // The mutex covers the value check and the generation increment, so a
        // wake cannot slip between "value still equals expect" and condvar wait.
        gate: Mutex<u64>,
        condvar: Condvar,
        waiters: AtomicUsize,
    }

    static FALLBACK_STATES: OnceLock<Mutex<HashMap<usize, Weak<FallbackState>>>> = OnceLock::new();

    fn registry() -> &'static Mutex<HashMap<usize, Weak<FallbackState>>> {
        FALLBACK_STATES.get_or_init(|| Mutex::new(HashMap::new()))
    }

    fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
        mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    struct FallbackWaiter {
        key: usize,
        state: Arc<FallbackState>,
    }

    impl FallbackWaiter {
        fn new(key: usize) -> Self {
            let mut map = lock(registry());
            map.retain(|_, weak| weak.strong_count() > 0);
            let state = match map.get(&key).and_then(|weak| weak.upgrade()) {
                Some(state) => state,
                None => {
                    let state = Arc::new(FallbackState::default());
                    map.insert(key, Arc::downgrade(&state));
                    state
                }
            };
            state.waiters.fetch_add(1, Ordering::AcqRel);
            Self { key, state }
        }
    }

    impl Drop for FallbackWaiter {
        fn drop(&mut self) {
            if self.state.waiters.fetch_sub(1, Ordering::AcqRel) == 1 {
                let mut map = lock(registry());
                let stale = map.get(&self.key).map_or(false, |weak| {
                    weak.upgrade().map_or(true, |state| !Arc::ptr_eq(&state, &self.state))
                });
                if stale {
                    map.remove(&self.key);
                }
            }
        }
    }

    fn fallback_wait(ptr: &AtomicU32, expect: u32, timeout: Option<u64>) -> Result<(), TimeoutError> {
        let key = ptr.as_ptr() as usize;
        let waiter = FallbackWaiter::new(key);
        let started = timeout.map(|_| Instant::now());
        let mut gate = lock(&waiter.state.gate);

        loop {
            if ptr.load(Ordering::SeqCst) != expect {
                return Ok(());
            }
            let observed = *gate;

            gate = if let (Some(timeout_ns), Some(started)) = (timeout, started) {
                let elapsed = started.elapsed().as_nanos();
                let remaining = (timeout_ns as u128).saturating_sub(elapsed);
                if remaining == 0 {
                    return Err(TimeoutError::Timeout);
                }
                let duration = Duration::from_nanos(remaining.min(u64::MAX as u128) as u64);
                let (next, result) = waiter
                    .state
                    .condvar
                    .wait_timeout(gate, duration)
                    .unwrap_or_else(|poisoned| poisoned.into_inner());
                if result.timed_out() {
                    if ptr.load(Ordering::SeqCst) != expect || *next != observed {
                        return Ok(());
                    }
                    return Err(TimeoutError::Timeout);
                }
                next
            } else {
                waiter
                    .state
                    .condvar
                    .wait(gate)
                    .unwrap_or_else(|poisoned| poisoned.into_inner())
            };

            // A wake is a legitimate return even when the word was not changed
            // (wake_raw is used for words the woken side may already have freed).
            if *gate != observed {
                return Ok(());
            }
        }
    }

    fn fallback_wake(ptr: *const AtomicU32, max_waiters: u32) {
        let key = ptr as usize;
        let state = {
            let map = lock(registry());
            map.get(&key).and_then(|weak| weak.upgrade())
        };
        let Some(state) = state else { return; };

        let mut gate = lock(&state.gate);
        *gate = gate.wrapping_add(1);
        if max_waiters > 1 {
            state.condvar.notify_all();
        } else {
            state.condvar.notify_one();
        }
    }

    pub(super) fn wait(
        ptr: &AtomicU32,
        expect: u32,
        timeout: Option<u64>,
    ) -> Result<(), TimeoutError> {
        let ulock_wait2 = resolve_ulock_wait2();
        let ulock_wait = resolve_ulock_wait();

        let mut timeout_ns: u64 = 0;
        if let Some(delay) = timeout {
            debug_assert!(delay != 0); // handled by timedWait()
            timeout_ns = delay;
        }

        // __ulock_wait uses a u32 microsecond timeout (0 = infinite). Cap long
        // waits and remember that we did so, so ETIMEDOUT is not reported as a
        // real user-visible timeout.
        let mut timeout_overflowed = false;
        let addr: *const c_void = ptr.as_ptr().cast();
        let flags = c::UL {
            op: c::ULOp::COMPARE_AND_WAIT,
            no_errno: true,
            ..Default::default()
        };

        let status = unsafe {
            'blk: {
                if let Some(wait2) = ulock_wait2 {
                    let rc = wait2(flags.bits(), addr, expect as u64, timeout_ns, 0);
                    // ENOSYS from a syscall filter is not a real error.
                    if rc != -libc::ENOSYS {
                        break 'blk Some(rc);
                    }
                }

                if let Some(wait) = ulock_wait {
                    let timeout_us = match u32::try_from(timeout_ns / NS_PER_US) {
                        Ok(value) => value,
                        Err(_) => {
                            timeout_overflowed = true;
                            u32::MAX
                        }
                    };
                    let rc = wait(flags.bits(), addr, expect as u64, timeout_us);
                    if rc != -libc::ENOSYS {
                        break 'blk Some(rc);
                    }
                }

                // No private ulock syscall on this OS: use the condvar fallback.
                break 'blk None;
            }
        };

        let Some(status) = status else {
            return fallback_wait(ptr, expect, timeout);
        };

        if status >= 0 {
            return Ok(());
        }
        // ULF_NO_ERRNO: kernel returns `-errno` directly.
        match c::E::from_raw((-status) as u16) {
            c::E::EINTR => Ok(()),
            c::E::EFAULT => Ok(()),
            c::E::ETIMEDOUT => {
                debug_assert!(timeout.is_some());
                if !timeout_overflowed {
                    return Err(TimeoutError::Timeout);
                }
                Ok(())
            }
            e if e == c::E::from_raw(libc::ENOSYS as u16) => fallback_wait(ptr, expect, timeout),
            _ => panic!("Unexpected ulock wait return code"),
        }
    }

    pub(super) fn wake(ptr: *const AtomicU32, max_waiters: u32) {
        let wake = resolve_ulock_wake();
        let Some(wake) = wake else {
            fallback_wake(ptr, max_waiters);
            return;
        };

        let flags = c::UL {
            op: c::ULOp::COMPARE_AND_WAIT,
            no_errno: true,
            wake_all: max_waiters > 1,
            ..Default::default()
        };
        let addr: *const c_void = ptr.cast();

        loop {
            let status = unsafe { wake(flags.bits(), addr, 0) };
            if status >= 0 {
                return;
            }
            match c::E::from_raw((-status) as u16) {
                c::E::EINTR => continue,
                c::E::ENOENT => return,
                e if e == c::E::from_raw(libc::ENOSYS as u16) => {
                    fallback_wake(ptr, max_waiters);
                    return;
                }
                c::E::EFAULT => panic!("ulock wake returned EFAULT unexpectedly"),
                c::E::EALREADY => panic!("ulock wake returned EALREADY unexpectedly"),
                _ => panic!("Unexpected ulock wake return code"),
            }
        }
    }
}
'''

def patch_futex(path):
    p = pathlib.Path(path)
    src = p.read_text()

    if FUTEX_MARKER in src:
        errs = []
        for needle in ("c::__ulock_wait2(", "c::__ulock_wait(", "c::__ulock_wake("):
            if needle in src:
                errs.append("leftover call " + needle)
        for needle in (
            'dlsym_with_handle!(UlockWait2Fn, "__ulock_wait2"',
            'dlsym_with_handle!(UlockWaitFn, "__ulock_wait"',
            'dlsym_with_handle!(UlockWakeFn, "__ulock_wake"',
            "fn fallback_wait(",
            "fn fallback_wake(",
        ):
            if needle not in src:
                errs.append("missing " + needle)
        if errs:
            print("ERROR: Futex.rs — " + "; ".join(errs), file=sys.stderr)
            sys.exit(1)
        print("Futex.rs: already patched — OK")
        return 0

    start_marker = '#[cfg(target_vendor = "apple")]\nmod darwin_impl {\n'
    end_marker = "\n// https://man7.org/linux/man-pages/man2/futex.2.html"
    if src.count(start_marker) != 1:
        print(f"ERROR: Futex.rs expected exactly one darwin_impl; found {src.count(start_marker)}", file=sys.stderr)
        sys.exit(1)
    start = src.index(start_marker)
    try:
        end = src.index(end_marker, start)
    except ValueError:
        print("ERROR: Futex.rs darwin_impl end marker not found", file=sys.stderr)
        sys.exit(1)

    src = src[:start] + NEW_DARWIN_MODULE.rstrip("\n") + "\n" + src[end:]
    p.write_text(src)
    return 1


if len(sys.argv) != 3:
    print("usage: 21-bun-futex-ulock-wait2.py <bun/src/sys/lib.rs> <bun/src/threading/Futex.rs>", file=sys.stderr)
    sys.exit(1)

n = patch_lib(sys.argv[1]) + patch_futex(sys.argv[2])
print(f"patched OK (hunks applied: {n})")
