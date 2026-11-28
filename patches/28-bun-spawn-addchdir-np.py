#!/usr/bin/env python3
"""
28-bun-spawn-addchdir-np.py — runtime-resolve `posix_spawn_file_actions_addchdir_np`.

`posix_spawn_file_actions_addchdir_np` is the only way to make `posix_spawn(2)`
start the child in a different working directory, and it is macOS 10.15+ only
(`__API_AVAILABLE(macos(10.15))` in <spawn.h>). bun's spawn actions call it
unconditionally on macOS (`spawn_sys/posix_spawn.rs`), so a Mavericks binary
carried a hard lazy import to a symbol Mavericks' libSystem never exports: any
spawn with a `cwd` would abort dyld resolution on 10.9 (Bun.spawn({cwd}),
spawn_process, package-manager lifecycle — all routine opencode operations).

Following the patch-21/27 house pattern, the extern becomes a runtime
`dlsym_with_handle!` lookup with an `ENOSYS` fallback, plus an "available"
probe. `spawn_z` then routes macOS spawns that need a cwd through
`posix_spawn_bun` (fork + `chdir()` in the child — the same mechanism bun
already uses for ALL Linux spawns and macOS PTY spawns) when the probe says
the syscall is missing, instead of the system-posix_spawn fast path.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "fn posix_spawn_file_actions_addchdir_np_available() -> bool"
if MARKER in src:
    sys.stdout.write("posix_spawn.rs: already patched — OK\n")
    sys.exit(0)

# ── Anchor 1: replace the `addchdir_np` extern with a runtime probe + wrapper.
ANCHOR_EXTERN = '''    unsafe extern "C" {
        pub(super) fn posix_spawn_file_actions_addinherit_np(
            actions: *mut libc::posix_spawn_file_actions_t,
            fd: c_int,
        ) -> c_int;
        pub(super) fn posix_spawn_file_actions_addchdir_np(
            actions: *mut libc::posix_spawn_file_actions_t,
            path: *const c_char,
        ) -> c_int;
    }
'''
REPL_EXTERN = '''    unsafe extern "C" {
        pub(super) fn posix_spawn_file_actions_addinherit_np(
            actions: *mut libc::posix_spawn_file_actions_t,
            fd: c_int,
        ) -> c_int;
    }

    /// `posix_spawn_file_actions_addchdir_np` is macOS 10.15+ only; resolve it
    /// at runtime (house dlsym pattern) so the final binary has no hard import
    /// that Mavericks' libSystem can't satisfy, and let spawners probe whether a
    /// spawn with a cwd must take the `posix_spawn_bun` path instead.
    type AddChdirFn =
        unsafe extern "C" fn(*mut libc::posix_spawn_file_actions_t, *const c_char) -> c_int;

    pub(super) fn posix_spawn_file_actions_addchdir_np_available() -> bool {
        bun_sys::dlsym_with_handle!(
            AddChdirFn,
            "posix_spawn_file_actions_addchdir_np",
            Some(libc::RTLD_DEFAULT)
        )
        .is_some()
    }

    /// Keeps the `unsafe fn` shape of the extern it replaces so existing call
    /// sites compile unchanged. On macOS < 10.15 the caller should have routed
    /// the spawn through `bun_spawn` instead; if one reaches this anyway the
    /// spawn fails with ENOSYS (a clean error, never a dyld load failure).
    pub(super) unsafe fn posix_spawn_file_actions_addchdir_np(
        actions: *mut libc::posix_spawn_file_actions_t,
        path: *const c_char,
    ) -> c_int {
        let Some(chdir_np) = bun_sys::dlsym_with_handle!(
            AddChdirFn,
            "posix_spawn_file_actions_addchdir_np",
            Some(libc::RTLD_DEFAULT)
        ) else {
            return libc::ENOSYS;
        };
        // SAFETY: same contract as the wrapped libc export.
        unsafe { chdir_np(actions, path) }
    }
'''
if src.count(ANCHOR_EXTERN) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one addchdir_np extern decl; found {src.count(ANCHOR_EXTERN)}\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_EXTERN, REPL_EXTERN)

# ── Anchor 2: route macOS spawns that need a cwd through bun_spawn when the
#              syscall is unavailable (< 10.15).
ANCHOR_USE = '''        // Use posix_spawn_bun when:
        // - Linux: always (uses vfork which is fast and safe)
        // - macOS: for PTY spawns (pty_slave_fd >= 0) because PTY setup requires
        //   setsid() + ioctl(TIOCSCTTY) before exec, which system posix_spawn can't do,
        //   and for uid/gid spawns because Darwin's posix_spawn cannot change ids
        //   (libuv makes the same fork() fallback for UV_PROCESS_SETUID/SETGID).
        //   For other spawns on macOS, we use system posix_spawn which is safer
        //   (Apple's posix_spawn uses a kernel fast-path that avoids fork() entirely).
        let use_bun_spawn = cfg!(any(target_os = "linux", target_os = "android"))
            || cfg!(target_os = "freebsd")
            || (cfg!(target_os = "macos") && (pty_slave_fd >= 0 || uid.is_some() || gid.is_some()));
'''
REPL_USE = '''        // Use posix_spawn_bun when:
        // - Linux: always (uses vfork which is fast and safe)
        // - macOS: for PTY spawns (pty_slave_fd >= 0) because PTY setup requires
        //   setsid() + ioctl(TIOCSCTTY) before exec, which system posix_spawn can't do,
        //   for uid/gid spawns because Darwin's posix_spawn cannot change ids
        //   (libuv makes the same fork() fallback for UV_PROCESS_SETUID/SETGID),
        //   and on macOS < 10.15 for spawns with a cwd, because the only way to
        //   chdir inside system posix_spawn (posix_spawn_file_actions_addchdir_np)
        //   is 10.15+, while bun_spawn chdirs in the child.
        //   For other spawns on macOS, we use system posix_spawn which is safer
        //   (Apple's posix_spawn uses a kernel fast-path that avoids fork() entirely).
        #[cfg(target_os = "macos")]
        let chdir_fallback = actions.is_some_and(|a| {
            a.chdir_buf.is_some()
                && !super::darwin_spawn_np::posix_spawn_file_actions_addchdir_np_available()
        });
        #[cfg(not(target_os = "macos"))]
        let chdir_fallback = false;

        let use_bun_spawn = cfg!(any(target_os = "linux", target_os = "android"))
            || cfg!(target_os = "freebsd")
            || (cfg!(target_os = "macos")
                && (pty_slave_fd >= 0 || uid.is_some() || gid.is_some()))
            || chdir_fallback;
'''
if src.count(ANCHOR_USE) != 1:
    sys.stderr.write(
        f"ERROR: expected exactly one use_bun_spawn block; found {src.count(ANCHOR_USE)}\n"
    )
    sys.exit(1)
src = src.replace(ANCHOR_USE, REPL_USE)

p.write_text(src)
sys.stdout.write("posix_spawn.rs: patched (addchdir_np dlsym'd + bun_spawn cwd fallback)\n")
sys.exit(0)