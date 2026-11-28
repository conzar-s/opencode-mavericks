#!/usr/bin/env python3
"""
35-opencode-vendor-native-overrides.py — let rebuilt native payloads win.

THE PROBLEM
===========
34-opentui-macos-target-floor.py pins the deployment target, but that only
matters if the rebuilt dylib is the one that ships. It is not, by default.

packages/opencode/script/build.ts runs, on every build unless --skip-install:

    await $`bun install --os="*" --cpu="*" @opentui/core@...`

That re-fetches the platform packages straight from npm, overwriting
whatever sits in node_modules, and Bun.build then embeds those files as bunfs
assets. So a payload dropped into node_modules by hand silently reverts on the
next build, and the failure mode is the worst kind: the build succeeds, the
gate catches it downstream, and it looks like the rebuild did not work.

So each override is an explicit, opt-in input:

    OPENCODE_LIBOPENTUI_OVERRIDE=/path/to/libopentui.dylib
    OPENCODE_WATCHER_OVERRIDE=/path/to/watcher.node

Set one and it is copied over the resolved copy of that package *after* the
install and *before* the embed. Unset (the default) and upstream behaviour is
byte-for-byte unchanged, so this patch is inert for anyone not doing the
Mojave port.

TWO PAYLOADS, TWO DIFFERENT FIXES
================================
libopentui.dylib   minos 13.0 -> rebuilt from source (patch 34 + Zig).
watcher.node       minos 10.15 -> deployment tag rewritten in place
                   (patch 36). @parcel/watcher ships no source in the npm
                   tarball and node-gyp is a much larger build; the native
                   addon is byte-identical between 2.3.0 and 2.4.1 and only
                   the deployment floor moved in 2.5.1, so there is no
                   FSEvents reason for the 10.15. Patch 36 is honest about
                   what it does and does not prove.

WHY THE VERSION IS RESOLVED FROM THE GRAPH
==========================================
The obvious implementation -- glob @opentui+core-darwin-x64@*/ -- is wrong
twice over here:

  * opencode declares @opentui/core as "catalog:", which is not a version
    string, so a glob built from pkg.dependencies matches nothing;
  * node_modules really does contain two copies (@opentui+core-darwin-x64 at
    both 0.4.5 and 0.5.10). Overriding every version would install a
    0.4.5-built dylib under 0.5.10's JS. That is an ABI mismatch: it does not
    fail at load, it fails later and arbitrarily.

So the version is read from the dependency graph the same way the bundler
resolves it: follow the workspace symlink to the concrete @opentui/core copy,
then read that package's optionalDependencies["@opentui/core-darwin-x64"],
which is where the platform package's version is actually pinned.

WHY THERE IS A CHECK HERE AND NOT JUST A COPY
=============================================
A silent copy is exactly the failure mode this port exists to eliminate: a
gate that looks like it is verifying something and is not. So each override
is re-read after copying and the build refuses to continue if the installed
payload's minos is above MOJAVE_TARGET (default 10.14). That turns "I
rebuilt it" into "the binary will contain a payload dyld can actually load",
checked at the point where the value could still be wrong.

This checks minos only. The full audit (every embedded Mach-O, not just the
outer executable, plus an instruction-set scan) lives in the port's
build-bisect-kit.sh, which is where it belongs: that gate has to survive into
the shipped kit.

Load-command layout, for the record, because getting it wrong is silent:
a 64-bit Mach-O header is 32 bytes (mach_header_64 has a trailing reserved
field; 28 is the 32-bit header), ncmds is at +16, commands start at +32, and
within LC_BUILD_VERSION (0x32) / LC_VERSION_MIN_MACOSX (0x24) the field order
is platform, minos, sdk, ntools -- so minos is at +12, not +8. Reading +8
gives platform (always 1), which decodes as 0.0.1 and compares as harmless,
so the mistake yields a gate that always passes. The magic is read
LITTLE-endian: the bytes are CF FA ED FE, i.e. 0xFEEDFACF.
"""

import os
import sys

# Exact upstream text between the install block and the target loop. Pinned so
# a rebase fails here instead of quietly dropping the override.
ANCHOR = '''  await $`bun install --os="*" --cpu="*" @ff-labs/fff-bun@${pkg.dependencies["@ff-labs/fff-bun"]}`
}
for (const item of targets) {'''

MARKER = "OPENCODE_VENDOR_NATIVE_OVERRIDES_APPLIED"

INSERT = r'''  await $`bun install --os="*" --cpu="*" @ff-labs/fff-bun@${pkg.dependencies["@ff-labs/fff-bun"]}`
}

// ── Mojave port: vendor native payload overrides ───────────────────────────
// Patched by 35-opencode-vendor-native-overrides.py. Inert unless one of the
// env vars below is set. Marker: OPENCODE_VENDOR_NATIVE_OVERRIDES_APPLIED
//
// The `bun install` above restores the npm-published native payloads, which
// carry load-command floors newer than 10.14 (libopentui.dylib minos 13.0,
// watcher.node minos 10.15). dyld refuses to load those on Mojave, and
// @opentui/core's loader has no try/catch, so the TUI aborts at startup.
// rebuild-libopentui.sh and patches/36 produce 10.14 payloads and point here.
const resolveInstalledDir = async (from: string, spec: string) => {
  for (const base of ["node_modules/", "../../node_modules/"]) {
    const candidate = path.resolve(from, base, spec)
    if (await Bun.file(path.join(candidate, "package.json")).exists()) return candidate
  }
  return undefined
}

const vendorOverridePlan = [
  {
    label: "libopentui",
    env: "OPENCODE_LIBOPENTUI_OVERRIDE",
    // Resolved from the graph, not from pkg.dependencies: opencode declares
    // @opentui/core as "catalog:" (not a version), and node_modules holds two
    // @opentui/core-darwin-x64 copies here (0.4.5 and 0.5.10). Globbing every
    // version would let a 0.4.5-built dylib land under 0.5.10's JS -- an ABI
    // mismatch that does not fail at load, it fails later and arbitrarily.
    // The platform package's version is pinned by @opentui/core itself, in
    // optionalDependencies, so read it from there.
    async glob(from: string) {
      const coreDir = await resolveInstalledDir(from, "@opentui/core")
      if (!coreDir) throw new Error("could not resolve @opentui/core from " + from)
      const manifest = await Bun.file(path.join(coreDir, "package.json")).json()
      const platformVersion = manifest?.optionalDependencies?.["@opentui/core-darwin-x64"]
      if (!platformVersion) {
        throw new Error(
          `@opentui/core@${manifest?.version} declares no optionalDependency on ` +
            "@opentui/core-darwin-x64, so the payload to override is unknown",
        )
      }
      return `@opentui+core-darwin-x64@${platformVersion}*/node_modules/@opentui/core-darwin-x64/libopentui.dylib`
    },
  },
  {
    label: "parcel-watcher",
    env: "OPENCODE_WATCHER_OVERRIDE",
    async glob(from: string) {
      const pkgDir = await resolveInstalledDir(from, "@parcel/watcher")
      if (!pkgDir) throw new Error("could not resolve @parcel/watcher from " + from)
      const version = (await Bun.file(path.join(pkgDir, "package.json")).json())?.version
      if (!version) throw new Error("@parcel/watcher has no version in its package.json")
      return `@parcel+watcher-darwin-x64@${version}*/node_modules/@parcel/watcher-darwin-x64/watcher.node`
    },
  },
]

if (vendorOverridePlan.some((spec) => process.env[spec.env])) {
  // minos is packed (X << 16) | (Y << 8) | Z, so packed values compare directly.
  const floorParts = (process.env.MOJAVE_TARGET ?? "10.14").split(".").map(Number)
  const floor = (floorParts[0] << 16) | (floorParts[1] << 8) | (floorParts[2] || 0)

  // LC_BUILD_VERSION is 0x32; LC_VERSION_MIN_MACOSX is 0x24. Both lay out
  // cmd, cmdsize, platform, minos, sdk, ntools -- minos is at +12, not +8.
  // A 64-bit header is 32 bytes, and the magic is little-endian 0xFEEDFACF.
  const readMinos = (buf: Buffer) => {
    if (buf.length < 32 || buf.readUInt32LE(0) !== 0xfeedfacf) return undefined
    const ncmds = buf.readUInt32LE(16)
    let off = 32
    for (let i = 0; i < ncmds; i++) {
      const cmd = buf.readUInt32LE(off)
      const cmdsize = buf.readUInt32LE(off + 4)
      if (cmdsize < 8 || off + cmdsize > buf.length) return undefined
      if (cmd === 0x32 || cmd === 0x24) return buf.readUInt32LE(off + 12)
      off += cmdsize
    }
    return undefined
  }
  const fmt = (m: number) => `${m >> 16}.${(m >> 8) & 0xff}.${m & 0xff}`

  for (const spec of vendorOverridePlan) {
    const raw = process.env[spec.env]
    if (!raw) continue
    const source = path.resolve(raw)
    if (!Bun.file(source).exists()) throw new Error(`${spec.env} does not exist: ${source}`)
    const sourceMinos = readMinos(Buffer.from(await Bun.file(source).arrayBuffer()))
    if (sourceMinos === undefined) throw new Error(`${spec.env} is not a 64-bit Mach-O: ${source}`)

    const pattern = await spec.glob(dir)
    // Both hoisting layouts: node_modules at the package root or the
    // workspace root.
    const installed = ["node_modules/.bun/", "../../node_modules/.bun/"]
      .flatMap((base) => new Bun.Glob(base + pattern))
      .flatMap((glob) => [...glob.scanSync({ cwd: dir, absolute: true })])

    if (installed.length === 0) {
      throw new Error(`${spec.env} is set but no ${spec.label} payload matched ${pattern}`)
    }

    for (const dest of installed) {
      await Bun.write(dest, Bun.file(source))
      const minos = readMinos(Buffer.from(await Bun.file(dest).arrayBuffer()))
      if (minos === undefined) throw new Error(`could not read the load command from ${dest}`)
      if (minos > floor) {
        throw new Error(
          `${spec.label} override still declares minos ${fmt(minos)}, above the ` +
            `${process.env.MOJAVE_TARGET ?? "10.14"} floor: ${dest}`,
        )
      }
      console.log(`vendor override: ${spec.label} ${dest} -> minos ${fmt(minos)}`)
    }
  }
}

for (const item of targets) {'''


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: 35-opencode-vendor-native-overrides.py <packages/opencode/script/build.ts>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    if MARKER in text:
        print("35-opencode-vendor-native-overrides: already applied")
        return 0

    if ANCHOR not in text:
        fail(
            "could not find the install/target-loop boundary in %s.\n"
            "Refusing to guess: the overrides must be installed after the\n"
            "`bun install` that restores the npm payloads and before Bun.build\n"
            "embeds them. Re-read the file and update ANCHOR." % path
        )

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace(ANCHOR, INSERT, 1))

    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    for needed in (
        MARKER,
        "vendorOverridePlan",
        "resolveInstalledDir",
        "OPENCODE_LIBOPENTUI_OVERRIDE",
        "OPENCODE_WATCHER_OVERRIDE",
    ):
        if needed not in check:
            fail("self-verify failed: %s is absent after patching" % needed)
    if ANCHOR in check:
        fail("self-verify failed: the unpatched boundary is still present")
    if check.count("for (const item of targets) {") != 1:
        fail("self-verify failed: the target loop was disturbed")

    print("35-opencode-vendor-native-overrides: override hook installed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
