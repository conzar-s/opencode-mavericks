#!/usr/bin/env python3
"""
64-bun-boringssl-legacy-getentropy.py -- backfill getentropy for BoringSSL on 10.9.

CI run 46260883320 failed with:

    ../../vendor/boringssl/crypto/rand/getentropy.cc:43:9: error: use of
      undeclared identifier 'getentropy'

BoringSSL's crypto/rand/internal.h selects OPENSSL_RAND_GETENTROPY for macOS,
but getentropy() was added in OS X 10.12 and the 10.9 SDK does not declare it.
Declaring it would only create a hard dyld import, so install a dependency
patch that gives the pinned BoringSSL checkout a local /dev/urandom-backed
getentropy() implementation for deployment targets below 10.12. It honours the
256-byte limit BoringSSL expects and reports failures through errno. Modern
macOS keeps upstream's libc getentropy().

The generated patch is registered in Bun's boringssl dependency and applied by
Bun's fetch step after the pinned archive is unpacked. Idempotent; verifies
itself.
"""
import difflib
import pathlib
import sys

MARKER = "Mavericks port: BoringSSL getentropy backfill"
PATCH_REL = pathlib.Path("patches/boringssl/mavericks-getentropy.patch")

OLD_SOURCE = """// Copyright 2023 The BoringSSL Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#if !defined(_DEFAULT_SOURCE)
#define _DEFAULT_SOURCE  // Needed for getentropy on musl and glibc
#endif

#include <openssl/rand.h>

#include "../bcm_support.h"
#include "internal.h"

#if defined(OPENSSL_RAND_GETENTROPY)

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#if defined(OPENSSL_MACOS) || defined(OPENSSL_FUCHSIA)
#include <sys/random.h>
#endif

using namespace bssl;

void bssl::CRYPTO_init_sysrand() {}

// CRYPTO_sysrand puts `requested` random bytes into `out`.
void bssl::CRYPTO_sysrand(uint8_t *out, size_t requested) {
  while (requested > 0) {
    // `getentropy` can only request 256 bytes at a time.
    size_t todo = requested <= 256 ? requested : 256;
    if (getentropy(out, todo) != 0) {
      perror("getentropy() failed");
      abort();
    }

    out += todo;
    requested -= todo;
  }
}

#endif  // OPENSSL_RAND_GETENTROPY
"""

NEW_SOURCE = """// Copyright 2023 The BoringSSL Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#if !defined(_DEFAULT_SOURCE)
#define _DEFAULT_SOURCE  // Needed for getentropy on musl and glibc
#endif

#include <openssl/rand.h>

#include "../bcm_support.h"
#include "internal.h"

#if defined(OPENSSL_RAND_GETENTROPY)

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#if defined(OPENSSL_MACOS) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200
#include <errno.h>
#include <fcntl.h>
#endif

#if defined(OPENSSL_MACOS) || defined(OPENSSL_FUCHSIA)
#include <sys/random.h>
#endif

namespace {

#if defined(OPENSSL_MACOS) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200
// Mavericks port: getentropy() arrived in macOS 10.12. BoringSSL assumes it
// exists on macOS, so provide a local equivalent backed by /dev/urandom for
// 10.9 deployment targets. It honours getentropy's 256-byte limit and sets
// errno on failure, matching the libc contract BoringSSL expects.
int mavericks_getentropy(void *buffer, size_t size) {
  if (size > 256) {
    errno = EINVAL;
    return -1;
  }

  int fd;
  do {
    fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
  } while (fd == -1 && errno == EINTR);
  if (fd < 0)
    return -1;

  size_t done = 0;
  while (done < size) {
    ssize_t bytes = read(fd, static_cast<char *>(buffer) + done, size - done);
    if (bytes > 0) {
      done += static_cast<size_t>(bytes);
      continue;
    }
    if (bytes == -1 && errno == EINTR)
      continue;
    int saved_errno = errno;
    close(fd);
    errno = saved_errno;
    return -1;
  }

  close(fd);
  return 0;
}
#endif  // OPENSSL_MACOS && legacy deployment target

}  // namespace

using namespace bssl;

void bssl::CRYPTO_init_sysrand() {}

// CRYPTO_sysrand puts `requested` random bytes into `out`.
void bssl::CRYPTO_sysrand(uint8_t *out, size_t requested) {
  while (requested > 0) {
    // `getentropy` can only request 256 bytes at a time.
    size_t todo = requested <= 256 ? requested : 256;
#if defined(OPENSSL_MACOS) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ < 101200
    if (mavericks_getentropy(out, todo) != 0) {
#else
    if (getentropy(out, todo) != 0) {
#endif
      perror("getentropy() failed");
      abort();
    }

    out += todo;
    requested -= todo;
  }
}

#endif  // OPENSSL_RAND_GETENTROPY
"""

OLD_DEPS = """  source: () => ({
    kind: "github-archive",
    repo: "oven-sh/boringssl",
    commit: BORINGSSL_COMMIT,
  }),

  build: cfg => {
"""
NEW_DEPS = f"""  source: () => ({{
    kind: "github-archive",
    repo: "oven-sh/boringssl",
    commit: BORINGSSL_COMMIT,
  }}),

  // {MARKER}: BoringSSL assumes getentropy() exists on macOS, but 10.9 does
  // not have it. Apply our /dev/urandom backfill after fetching the pin.
  patches: ["patches/boringssl/mavericks-getentropy.patch"],

  build: cfg => {{
"""

DEPS_INVARIANTS = (
    MARKER,
    'patches: ["patches/boringssl/mavericks-getentropy.patch"],',
    'commit: BORINGSSL_COMMIT,',
)
PATCH_INVARIANTS = (
    MARKER,
    "--- a/crypto/rand/getentropy.cc",
    "+++ b/crypto/rand/getentropy.cc",
    "int mavericks_getentropy(void *buffer, size_t size)",
    'open("/dev/urandom", O_RDONLY | O_CLOEXEC)',
    "if (mavericks_getentropy(out, todo) != 0)",
    "if (getentropy(out, todo) != 0)",
)


def fail(msg):
    sys.stderr.write(f"64-bun-boringssl-legacy-getentropy.py: {msg}\n")
    return 2


def make_patch():
    diff = difflib.unified_diff(
        OLD_SOURCE.splitlines(keepends=True),
        NEW_SOURCE.splitlines(keepends=True),
        fromfile="a/crypto/rand/getentropy.cc",
        tofile="b/crypto/rand/getentropy.cc",
    )
    return f"{MARKER}: OS X 10.9 getentropy() backfill for BoringSSL.\n" + "".join(diff)


def main():
    if len(sys.argv) != 2:
        return fail("usage: 64-bun-boringssl-legacy-getentropy.py <bun-repo>")

    root = pathlib.Path(sys.argv[1])
    deps = root / "scripts/build/deps/boringssl.ts"
    patch = root / PATCH_REL
    if not deps.is_file():
        return fail(f"no such file: {deps}")

    deps_text = deps.read_text(encoding="utf-8")
    deps_marked = MARKER in deps_text
    patch_marked = patch.is_file() and MARKER in patch.read_text(encoding="utf-8")

    if deps_marked or patch_marked:
        if not (deps_marked and patch_marked):
            return fail("patch registered/generated inconsistently; restore Bun and rerun")
        for needle in DEPS_INVARIANTS:
            if needle not in deps_text:
                return fail(f"{deps}: invariant missing: {needle!r}")
        patch_text = patch.read_text(encoding="utf-8")
        for needle in PATCH_INVARIANTS:
            if needle not in patch_text:
                return fail(f"{patch}: invariant missing: {needle!r}")
        print(f"already patched: {deps} and {patch}")
        return 0

    count = deps_text.count(OLD_DEPS)
    if count != 1:
        return fail(f"{deps}: expected exactly one boringssl source anchor, found {count}")

    patch_text = make_patch()
    for needle in PATCH_INVARIANTS:
        if needle not in patch_text:
            return fail(f"generated patch missing {needle!r}")

    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text(patch_text, encoding="utf-8")
    deps.write_text(deps_text.replace(OLD_DEPS, NEW_DEPS, 1), encoding="utf-8")

    final_deps = deps.read_text(encoding="utf-8")
    final_patch = patch.read_text(encoding="utf-8")
    for needle in DEPS_INVARIANTS:
        if needle not in final_deps:
            return fail(f"{deps}: postcondition failed: {needle!r}")
    for needle in PATCH_INVARIANTS:
        if needle not in final_patch:
            return fail(f"{patch}: postcondition failed: {needle!r}")
    print(f"patched {deps}: BoringSSL will receive a 10.9 getentropy backfill")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
