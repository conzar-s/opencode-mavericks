#!/usr/bin/env python3
"""
35-opencode-libopentui-override.py — let a rebuilt libopentui.dylib win.

THE PROBLEM
===========
34-opentui-macos-target-floor.py pins the deployment target, but that only
matters if the rebuilt dylib is the one that ships. It is not, by default.

packages/opencode/script/build.ts runs, on every build unless --skip-install:

    await $`bun install --os="*" --cpu="*" @opentui/core@...`

That re-fetches @opentui/core-darwin-x64 straight from npm, overwriting
whatever sits in node_modules, and Bun.build then embeds that file as a bunfs
asset. So a dylib dropped into node_modules by hand silently reverts on the
next build, and the failure mode is the worst kind: the build succeeds, the
gate catches it, and it looks like the rebuild did not work.

The rebuild is therefore an explicit, opt-in input:

    OPENCODE_LIBOPENTUI_OVERRIDE=/path/to/libopentui.dylib

Set it and the override is copied over every resolved
@opentui/core-darwin-x64 payload *after* the install and *before* the embed.
Unset it (the default) and upstream behaviour is byte-for-byte unchanged, so
this patch is inert for anyone who is not doing the Mavericks port.

WHY THERE IS A CHECK HERE AND NOT JUST A COPY
=============================================
A silent copy is exactly the failure mode this port exists to eliminate: a
gate that looks like it is verifying something and is not. So the override
re-reads the installed dylib's LC_BUILD_VERSION after copying and refuses to
continue if minos is above MOJAVE_TARGET (default 10.9). That turns "I
rebuilt it" into "the binary will contain a dylib that dyld will actually
load", checked at the point where the value could still be wrong.

This checks minos only. The full payload audit (every embedded Mach-O, not
just the outer executable, plus an instruction-set scan) lives in the port's
build-bisect-kit.sh, which is the right place for it because it is the gate
that has to survive into the shipped kit.

Load-command layout, for the record, because getting it wrong is silent:
a 64-bit Mach-O header is 32 bytes (mach_header_64 has a trailing reserved
field; the 28-byte figure is the 32-bit header), ncmds is at +16, commands
start at +32, and within LC_BUILD_VERSION (0x32) the field order is
platform, minos, sdk, ntools -- so minos is at +12, not +8. Reading +8 gives
platform (always 1), which decodes as 0.0.1 and compares as harmless, so the
mistake produces a gate that always passes. For LC_VERSION_MIN_MACOSX (0x24)
the version field sits at +8 instead; reading +12 there reads the SDK field.
"""

import os
import sys

# Exact upstream text between the install block and the target loop. Pinned so
# a rebase fails here instead of quietly dropping the override.
ANCHOR = '''  await $`bun install --os="*" --cpu="*" @ff-labs/fff-bun@${pkg.dependencies["@ff-labs/fff-bun"]}`
}
for (const item of targets) {'''

MARKER = "OPENCODE_LIBOPENTUI_OVERRIDE"

INSERT = '''  await $`bun install --os="*" --cpu="*" @ff-labs/fff-bun@${pkg.dependencies["@ff-labs/fff-bun"]}`
}

// Patched by 35-opencode-libopentui-override.py (Mavericks port). Inert unless
// OPENCODE_LIBOPENTUI_OVERRIDE is set. The install above restores the
// npm-published libopentui.dylib, which carries LC_BUILD_VERSION minos 13.0;
// dyld refuses to load that on 10.9, and @opentui/core's loader has no
// try/catch, so the TUI aborts at startup. rebuild-libopentui.sh produces a
// minos 10.9 dylib and points this at it.
const libopentuiOverride = process.env.OPENCODE_LIBOPENTUI_OVERRIDE
if (libopentuiOverride) {
  const override = path.resolve(libopentuiOverride)
  if (!Bun.file(override).exists()) throw new Error(`OPENCODE_LIBOPENTUI_OVERRIDE does not exist: ${override}`)

  // minos is packed (X << 16) | (Y << 8) | Z, so the packed values compare
  // directly.
  const floorParts = (process.env.MOJAVE_TARGET ?? "10.9").split(".").map(Number)
  const floor = (floorParts[0] << 16) | (floorParts[1] << 8) | (floorParts[2] || 0)

  // LC_BUILD_VERSION is 0x32 (minos at +12); LC_VERSION_MIN_MACOSX is 0x24
  // (version at +8). Reading the wrong slot silently mis-gates. A 64-bit
  // header is 32 bytes, not 28.
  const readMinos = async (file: string) => {
    const buf = Buffer.from(await Bun.file(file).arrayBuffer())
    if (buf.length < 32 || buf.readUInt32BE(0) !== 0xfeedfacf) return undefined
    const ncmds = buf.readUInt32LE(16)
    let off = 32
    for (let i = 0; i < ncmds; i++) {
      const cmd = buf.readUInt32LE(off)
      const cmdsize = buf.readUInt32LE(off + 4)
      if (cmdsize < 8 || off + cmdsize > buf.length) return undefined
      if (cmd === 0x32) return buf.readUInt32LE(off + 12)
      if (cmd === 0x24) return buf.readUInt32LE(off + 8)
      off += cmdsize
    }
    return undefined
  }

  // Workspace install layout; both spellings because hoisting depends on
  // whether node_modules sits at the package root or the workspace root.
  const installed = [
    new Bun.Glob("node_modules/.bun/@opentui+core-darwin-x64@*/node_modules/@opentui/core-darwin-x64/libopentui.dylib"),
    new Bun.Glob("../../node_modules/.bun/@opentui+core-darwin-x64@*/node_modules/@opentui/core-darwin-x64/libopentui.dylib"),
  ].flatMap((glob) => [...glob.scanSync({ cwd: dir, absolute: true })])

  if (installed.length === 0) {
    throw new Error("OPENCODE_LIBOPENTUI_OVERRIDE is set but no @opentui/core-darwin-x64 payload was found to override")
  }

  for (const dest of installed) {
    await Bun.write(dest, Bun.file(override))
    const minos = await readMinos(dest)
    if (minos === undefined) throw new Error(`could not read LC_BUILD_VERSION from ${dest}`)
    const readable = `${minos >> 16}.${(minos >> 8) & 0xff}.${minos & 0xff}`
    if (minos > floor) {
      throw new Error(
        `overriding libopentui.dylib still declares minos ${readable}, above the ${process.env.MOJAVE_TARGET ?? "10.9"} floor: ${dest}`,
      )
    }
    console.log(`libopentui override: ${dest} -> minos ${readable}`)
  }
}

for (const item of targets) {'''


def fail(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: 35-opencode-libopentui-override.py <packages/opencode/script/build.ts>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        fail("%s not found" % path)

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    if MARKER in text:
        print("35-opencode-libopentui-override: already applied")
        return 0

    if ANCHOR not in text:
        fail(
            "could not find the install/target-loop boundary in %s.\n"
            "Refusing to guess: the override must be installed after the\n"
            "`bun install` that restores the npm dylib and before Bun.build\n"
            "embeds it. Re-read the file and update ANCHOR." % path
        )

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace(ANCHOR, INSERT, 1))

    with open(path, "r", encoding="utf-8") as fh:
        check = fh.read()
    if MARKER not in check:
        fail("self-verify failed: the override hook is absent")
    if "if (libopentuiOverride) {" not in check:
        fail("self-verify failed: the override guard is absent")
    if ANCHOR in check:
        fail("self-verify failed: the unpatched boundary is still present")
    if check.count("for (const item of targets) {") != 1:
        fail("self-verify failed: the target loop was disturbed")

    print("35-opencode-libopentui-override: override hook installed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
