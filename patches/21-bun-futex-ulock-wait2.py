#!/usr/bin/env python3
"""
21-bun-futex-ulock-wait2.py — make bun's Darwin futex work on macOS < 11.0.1.

Upstream hardcodes `supports_ulock_wait2 = true` (bun's deployment target is
macOS 13+, so the private libSystem symbol __ulock_wait2, added in macOS
11.0.1, is always present). A Mojave (10.14) binary must not reference
__ulock_wait2 at all — a hard undefined reference would make dyld refuse to
launch the process on macOS < 11 ("Symbol not found: __ulock_wait2") even if
the branch is never taken.

This patch resolves __ulock_wait2 at runtime via bun_sys::dlsym_with_handle!
(the same once-cached mechanism used for DNSServiceGetAddrInfoEx, which is
absent on macOS 12) and keeps the existing __ulock_wait (10.12+) fallback
path: on macOS < 11 dlsym returns None, so every futex wait uses __ulock_wait
without ever emitting the post-10.14 symbol reference. An ENOSYS from
__ulock_wait2 (e.g. a syscall filter) also falls through to __ulock_wait,
mirroring memfd_create's latched-ENOSYS pattern.

It touches two files:

  * bun/src/sys/lib.rs — DELETE the `__ulock_wait2_raw` extern and the
    `pub unsafe fn __ulock_wait2` wrapper. House rule for private symbols that
    must not exist on older OSes is "dlsym-only, no extern decl" (cf.
    DNSServiceGetAddrInfoEx); leaving the `#[inline] pub` wrapper in the
    staticlib could still emit a hard undefined reference. Also relax
    `UL::bits` from `pub(crate)` to `pub` so bun_threading can encode the raw
    u32 operation bits for the resolved function pointer (the raw symbol's
    first arg is u32, not the `UL` struct).

  * bun/src/threading/Futex.rs — resolve the fn pointer once, gate the wait2
    branch on it, fall back to __ulock_wait when dlsym is None, and treat
    ENOSYS from wait2 like memfd_create does.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

# ── bun/src/sys/lib.rs ─────────────────────────────────────────────────────
def patch_lib(path):
    p = pathlib.Path(path)
    src = p.read_text()
    applied = 0

    # L1) Comment + remove the __ulock_wait2 raw extern decl.
    OLD_RAW = (
        "        // Private libSystem symbols (stable since 10.12; `__ulock_wait2` since 11.0).\n"
        '        #[link_name = "__ulock_wait"]\n'
        "        fn __ulock_wait_raw(\n"
        "            operation: u32,\n"
        "            addr: *const c_void,\n"
        "            value: u64,\n"
        "            timeout_us: u32,\n"
        "        ) -> core::ffi::c_int;\n"
        '        #[link_name = "__ulock_wait2"]\n'
        "        fn __ulock_wait2_raw(\n"
        "            operation: u32,\n"
        "            addr: *const c_void,\n"
        "            value: u64,\n"
        "            timeout_ns: u64,\n"
        "            value2: u64,\n"
        "        ) -> core::ffi::c_int;\n"
    )
    NEW_RAW = (
        "        // Private libSystem symbols (stable since 10.12). `__ulock_wait2` is\n"
        "        // macOS 11.0.1+ so it is resolved at runtime, never linked directly.\n"
        '        #[link_name = "__ulock_wait"]\n'
        "        fn __ulock_wait_raw(\n"
        "            operation: u32,\n"
        "            addr: *const c_void,\n"
        "            value: u64,\n"
        "            timeout_us: u32,\n"
        "        ) -> core::ffi::c_int;\n"
    )
    if 'fn __ulock_wait2_raw' not in src:
        print("lib.rs: __ulock_wait2_raw already removed — OK")
    else:
        if src.count(OLD_RAW) != 1:
            print(f"ERROR: lib.rs expected exactly one __ulock_wait2_raw anchor; found {src.count(OLD_RAW)}", file=sys.stderr)
            sys.exit(1)
        src = src.replace(OLD_RAW, NEW_RAW)
        applied += 1

    # L2) Remove the __ulock_wait2 wrapper fn (its body is the only thing that
    #     could emit a relocation for the symbol).
    OLD_WRAP = (
        "    /// # Safety\n"
        "    /// See `__ulock_wait`.\n"
        "    #[inline]\n"
        "    pub unsafe fn __ulock_wait2(\n"
        "        flags: UL,\n"
        "        addr: *const c_void,\n"
        "        value: u64,\n"
        "        timeout_ns: u64,\n"
        "        value2: u64,\n"
        "    ) -> i32 {\n"
        "        // SAFETY: caller contract (`# Safety` above) — `addr` is a live futex word.\n"
        "        unsafe { __ulock_wait2_raw(flags.bits(), addr, value, timeout_ns, value2) }\n"
        "    }\n"
    )
    if "pub unsafe fn __ulock_wait2(" not in src:
        print("lib.rs: __ulock_wait2 wrapper already removed — OK")
    else:
        if src.count(OLD_WRAP) != 1:
            print(f"ERROR: lib.rs expected exactly one __ulock_wait2 wrapper anchor; found {src.count(OLD_WRAP)}", file=sys.stderr)
            sys.exit(1)
        src = src.replace(OLD_WRAP, "")
        applied += 1

    # L3) UL::bits: pub(crate) → pub (bun_threading encodes the raw u32 op).
    #     Keys on the UL-specific body (`self.op as u32`) — COPYFILE's bits fn
    #     is already `pub` (its body starts `self.acl as u32`) and must not be
    #     mistaken for the anchor.
    OLD_BITS = (
        "        #[inline]\n"
        "        pub(crate) const fn bits(self) -> u32 {\n"
        "            (self.op as u32)\n"
    )
    NEW_BITS = (
        "        #[inline]\n"
        "        pub const fn bits(self) -> u32 {\n"
        "            (self.op as u32)\n"
    )
    if "pub(crate) const fn bits(self) -> u32 {\n            (self.op as u32)" in src:
        if src.count(OLD_BITS) != 1:
            print(f"ERROR: lib.rs expected exactly one UL::bits anchor; found {src.count(OLD_BITS)}", file=sys.stderr)
            sys.exit(1)
        src = src.replace(OLD_BITS, NEW_BITS)
        applied += 1
    elif "pub const fn bits(self) -> u32 {\n            (self.op as u32)" in src:
        print("lib.rs: UL::bits already public — OK")
    else:
        print("ERROR: lib.rs UL::bits anchor not found", file=sys.stderr)
        sys.exit(1)

    # Invariants for lib.rs.
    errs = []
    if "__ulock_wait2_raw" in src:
        errs.append("__ulock_wait2_raw extern still present")
    if "pub unsafe fn __ulock_wait2(" in src:
        errs.append("__ulock_wait2 wrapper still present")
    if src.count('#[link_name = "__ulock_wait"]') != 1:
        errs.append("expected exactly one __ulock_wait link_name")
    if "pub const fn bits(self) -> u32 {\n            (self.op as u32)" not in src:
        errs.append("UL::bits not public")
    if "pub(crate) const fn bits(self) -> u32 {\n            (self.op as u32)" in src:
        errs.append("UL::bits still pub(crate)")
    if errs:
        print("ERROR: lib.rs — " + "; ".join(errs), file=sys.stderr)
        sys.exit(1)
    p.write_text(src)
    return applied


# ── bun/src/threading/Futex.rs ─────────────────────────────────────────────
def patch_futex(path):
    p = pathlib.Path(path)
    src = p.read_text()
    applied = 0

    if "resolve_ulock_wait2" in src:
        if src.count("fn resolve_ulock_wait2()") == 1 and "let supports_ulock_wait2: bool = true;" not in src:
            print("Futex.rs: already patched — OK")
            return 0
        print("ERROR: Futex.rs partially patched", file=sys.stderr)
        sys.exit(1)

    # F1) Resolver before wait(), anchored on the darwin module header (the
    #     bare `pub(super) fn wait(ptr, expect, timeout)` head is shared by the
    #     windows/linux/freebsd impls — scoping via `mod darwin_impl {` +
    #     `use bun_sys::darwin as c;` keeps this unique).
    OLD_HEAD = (
        "#[cfg(target_vendor = \"apple\")]\n"
        "mod darwin_impl {\n"
        "    use super::*;\n"
        "    use bun_core::time::NS_PER_US;\n"
        "    use bun_sys::darwin as c;\n"
        "    use core::ffi::c_void;\n"
        "\n"
        "    pub(super) fn wait(\n"
        "        ptr: &AtomicU32,\n"
        "        expect: u32,\n"
        "        timeout: Option<u64>,\n"
        "    ) -> Result<(), TimeoutError> {"
    )
    NEW_HEAD = (
        "#[cfg(target_vendor = \"apple\")]\n"
        "mod darwin_impl {\n"
        "    use super::*;\n"
        "    use bun_core::time::NS_PER_US;\n"
        "    use bun_sys::darwin as c;\n"
        "    use core::ffi::c_void;\n"
        "\n"
        "    /// `__ulock_wait2` is a private libSystem symbol added in macOS 11.0.1;\n"
        "    /// a Mojave (10.14) binary must not hard-reference it (dyld would refuse\n"
        "    /// to launch on macOS < 11). Resolve at runtime; None on older systems\n"
        "    /// routes futex waits through `__ulock_wait` (macOS 10.12+).\n"
        "    type UlockWait2Fn = unsafe extern \"C\" fn(u32, *const c_void, u64, u64, u64) -> i32;\n"
        "\n"
        "    fn resolve_ulock_wait2() -> Option<UlockWait2Fn> {\n"
        "        // dlsym_with_handle! caches per (type, name) — a None (macOS < 11.0.1)\n"
        "        // stays cached, so the fallback path is free after the first call.\n"
        "        bun_sys::dlsym_with_handle!(UlockWait2Fn, \"__ulock_wait2\", Some(libc::RTLD_DEFAULT))\n"
        "    }\n"
        "\n"
        "    pub(super) fn wait(\n"
        "        ptr: &AtomicU32,\n"
        "        expect: u32,\n"
        "        timeout: Option<u64>,\n"
        "    ) -> Result<(), TimeoutError> {"
    )
    if src.count(OLD_HEAD) != 1:
        print(f"ERROR: Futex.rs expected exactly one darwin wait() head; found {src.count(OLD_HEAD)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_HEAD, NEW_HEAD)
    applied += 1

    # F2) Replace the hardcoded support flag.
    OLD_FLAG = (
        "        // ulock_wait() uses 32-bit micro-second timeouts where 0 = INFINITE or no-timeout\n"
        "        // ulock_wait2() uses 64-bit nano-second timeouts (with the same convention)\n"
        "        // Bun's deployment target is macOS 13+, so ulock_wait2 is always available.\n"
        "        let supports_ulock_wait2: bool = true;"
    )
    NEW_FLAG = (
        "        // ulock_wait() uses 32-bit micro-second timeouts where 0 = INFINITE or no-timeout\n"
        "        // ulock_wait2() uses 64-bit nano-second timeouts (with the same convention)\n"
        "        // ulock_wait2 is macOS 11.0.1+; older systems resolve it at runtime\n"
        "        // (dlsym -> None) and use the __ulock_wait fallback below.\n"
        "        let ulock_wait2: Option<UlockWait2Fn> = resolve_ulock_wait2();"
    )
    if src.count(OLD_FLAG) != 1:
        print(f"ERROR: Futex.rs expected exactly one supports flag; found {src.count(OLD_FLAG)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_FLAG, NEW_FLAG)
    applied += 1

    # F3) Call through the resolved pointer, falling back on ENOSYS.
    OLD_CALL = (
        "        let status = unsafe {\n"
        "            'blk: {\n"
        "                if supports_ulock_wait2 {\n"
        "                    break 'blk c::__ulock_wait2(flags, addr, expect as u64, timeout_ns, 0);\n"
        "                }\n"
        "\n"
        "                let timeout_us = match u32::try_from(timeout_ns / NS_PER_US) {"
    )
    NEW_CALL = (
        "        let status = unsafe {\n"
        "            'blk: {\n"
        "                if let Some(wait2) = ulock_wait2 {\n"
        "                    let rc = wait2(flags.bits(), addr, expect as u64, timeout_ns, 0);\n"
        "                    // ENOSYS (e.g. a syscall filter) is not a real error: fall\n"
        "                    // through to the __ulock_wait path, like memfd_create does.\n"
        "                    if !(rc < 0 && c::E::from_raw((-rc) as u16) == c::E::ENOSYS) {\n"
        "                        break 'blk rc;\n"
        "                    }\n"
        "                }\n"
        "\n"
        "                let timeout_us = match u32::try_from(timeout_ns / NS_PER_US) {"
    )
    if src.count(OLD_CALL) != 1:
        print(f"ERROR: Futex.rs expected exactly one call block; found {src.count(OLD_CALL)}", file=sys.stderr)
        sys.exit(1)
    src = src.replace(OLD_CALL, NEW_CALL)
    applied += 1

    # Invariants for Futex.rs.
    errs = []
    if src.count("fn resolve_ulock_wait2()") != 1:
        errs.append("expected exactly one resolve_ulock_wait2")
    if "let supports_ulock_wait2: bool = true;" in src:
        errs.append("hardcoded supports_ulock_wait2 still present")
    if "c::__ulock_wait2(flags, addr" in src:
        errs.append("direct (hard-linked) __ulock_wait2 call still present")
    if src.count('"__ulock_wait2"') != 1:
        errs.append("expected exactly one dlsym of __ulock_wait2")
    if "wait2(flags.bits(), addr" not in src:
        errs.append("missing flags.bits() call through the resolved fn")
    if errs:
        print("ERROR: Futex.rs — " + "; ".join(errs), file=sys.stderr)
        sys.exit(1)
    p.write_text(src)
    return applied


if len(sys.argv) != 3:
    print("usage: 21-bun-futex-ulock-wait2.py <bun/src/sys/lib.rs> <bun/src/threading/Futex.rs>", file=sys.stderr)
    sys.exit(1)

n = patch_lib(sys.argv[1]) + patch_futex(sys.argv[2])
print(f"patched OK (hunks applied: {n})")