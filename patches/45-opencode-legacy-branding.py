#!/usr/bin/env python3
"""
45-opencode-legacy-branding.py — identify this build as opencode-legacy in the TUI.

The binary keeps the upstream filename `opencode` so it is easy to invoke, but
this is a compatibility rewrite, not an upstream release. The home screen and
the debug dialog therefore name the build and credit the rewrite.

Idempotent and self-verifying: exact anchors, duplicate detection, and a
post-write byte check.
"""
import pathlib
import sys

HOME_REL = "packages/tui/src/routes/home.tsx"
DEBUG_REL = "packages/tui/src/component/dialog-debug.tsx"
CREDIT = "Compatability rewrite by SaraPPC (sarascafe.lenowo.org)."
BUILD = "opencode-legacy — Mojave compatibility build"

THEME_ANCHOR = "  const [logoWidth, setLogoWidth] = createSignal(0)\n"
THEME_ADD = "  const theme = useTheme()\n"

LOGO_ANCHOR = "          <Logo />\n"
LOGO_ADD = (
    '          <box flexDirection="column" flexShrink={0}>\n'
    f'            <text fg={{theme.text.muted}}>{BUILD}</text>\n'
    f'            <text fg={{theme.text.muted}}>{CREDIT}</text>\n'
    "          </box>\n"
)

DEBUG_ANCHOR = '      { label: "Version", value: `${app.version} (${app.channel})` },\n'
DEBUG_ADD = (
    '      { label: "Build", value: "opencode-legacy (Mojave compatibility port)" },\n'
    f'      {{ label: "Credit", value: "{CREDIT}" }},\n'
)


def apply(root, rel, anchor, addition, intro, marker=None):
    path = root / rel
    if not path.is_file():
        fail(f"missing target: {path}")
    text = path.read_text()
    if (marker or addition).strip() in text:
        print(f"  {rel}: already applied")
        return
    if text.count(anchor) != 1:
        fail(f"{rel}: anchor count is {text.count(anchor)}, expected exactly 1")
    path.write_text(text.replace(anchor, anchor + addition))
    if addition.strip() not in path.read_text():
        fail(f"{rel}: post-write verification failed")
    print(f"  {rel}: {intro}")


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        fail("usage: 45-opencode-legacy-branding.py <opencode-v2 repo root>")
    root = pathlib.Path(sys.argv[1]).resolve()
    apply(
        root,
        HOME_REL,
        THEME_ANCHOR,
        THEME_ADD,
        "home: theme in scope",
        marker=THEME_ANCHOR + THEME_ADD,
    )
    apply(root, HOME_REL, LOGO_ANCHOR, LOGO_ADD, "home: build name + credit under the logo")
    apply(root, DEBUG_REL, DEBUG_ANCHOR, DEBUG_ADD, "debug dialog: build name + credit")
