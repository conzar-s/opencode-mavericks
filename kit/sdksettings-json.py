#!/usr/bin/env python3
"""Generate SDKSettings.json for legacy Apple SDKs.

WebKit's CMake reads ``SDKSettings.json`` unconditionally. Clang 22's Darwin
driver also tries to parse it when ``-isysroot`` is given. The archived
MacOSX10.9.sdk from phracker only ships ``SDKSettings.plist`` and has no
``SupportedTargets`` table, so neither can derive the platform or an
architecture. This script writes a minimal JSON sidecar from the plist.

It never overwrites an existing JSON file, so modern SDKs keep their own
metadata. x86_64 is put first by default because this port always produces
x86_64 binaries.

Usage:
    python3 kit/sdksettings-json.py /path/to/MacOSX10.9.sdk [--arch x86_64]
"""

import argparse
import json
import plistlib
import sys
from pathlib import Path


# Clang's DarwinSDKInfo parser requires these top-level keys. WebKit's CMake
# additionally reads Version, CanonicalName, and DefaultProperties.PLATFORM_NAME.
CLANG_REQUIRED_TOP_LEVEL = (
    "Version",
    "DefaultDeploymentTarget",
    "MaximumDeploymentTarget",
    "CanonicalName",
    "DisplayName",
    "DefaultProperties",
    "SupportedTargets",
)

# Clang requires each SupportedTargets entry to carry a complete LLVM triple
# source; Archs alone is ignored (and makes SDKInfo parsing fail).
CLANG_REQUIRED_TARGET_FIELDS = (
    "Archs",
    "LLVMTargetTripleVendor",
    "LLVMTargetTripleSys",
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("sdk", help="path to an Apple SDK directory")
    ap.add_argument("--arch", action="append", default=[],
                    help="architecture to list first (repeatable; default: x86_64)")
    ap.add_argument("--force", action="store_true",
                    help="replace an existing SDKSettings.json")
    args = ap.parse_args()

    sdk = Path(args.sdk).resolve()
    plist_path = sdk / "SDKSettings.plist"
    json_path = sdk / "SDKSettings.json"

    if json_path.exists() and not args.force:
        print(f"SDKSettings.json already present: {json_path}")
        return 0
    if not plist_path.is_file():
        print(f"ERROR: no SDKSettings.plist at {plist_path}", file=sys.stderr)
        return 1

    with plist_path.open("rb") as fh:
        data = plistlib.load(fh)

    default_properties = dict(data.get("DefaultProperties") or {})
    platform = str(default_properties.get("PLATFORM_NAME") or "macosx")
    version = str(data.get("Version")
                  or default_properties.get("MACOSX_DEPLOYMENT_TARGET")
                  or "10.9")
    deployment = str(default_properties.get("MACOSX_DEPLOYMENT_TARGET") or version)
    maximum = str(data.get("MaximumDeploymentTarget") or version)
    default_properties.setdefault("PLATFORM_NAME", platform)
    default_properties.setdefault("MACOSX_DEPLOYMENT_TARGET", deployment)

    supported = dict(data.get("SupportedTargets") or {})
    archs = args.arch or ["x86_64"]
    target = dict(supported.get(platform) or {})
    target.setdefault("Archs", archs)
    target.setdefault("LLVMTargetTripleVendor", "apple")
    target.setdefault("LLVMTargetTripleSys", platform)
    target.setdefault("LLVMTargetTripleEnvironment", "")
    target.setdefault("MinimumDeploymentTarget", deployment)
    target.setdefault("DefaultDeploymentTarget", deployment)
    target.setdefault("MaximumDeploymentTarget", maximum)
    supported[platform] = target

    out = {
        "Version": version,
        "CanonicalName": str(data.get("CanonicalName") or f"{platform}{version}"),
        "DefaultDeploymentTarget": deployment,
        "MaximumDeploymentTarget": maximum,
        "MinimumDeploymentTarget": str(data.get("MinimumDeploymentTarget") or deployment),
        "DisplayName": str(data.get("DisplayName") or f"OS X {version}"),
        "IsBaseSDK": str(data.get("isBaseSDK") or "YES"),
        "DefaultProperties": default_properties,
        "SupportedTargets": supported,
    }

    # Validate before writing: a sidecar that WebKit can read but clang silently
    # ignores is exactly the failure we are trying to prevent.
    missing = [key for key in CLANG_REQUIRED_TOP_LEVEL if key not in out]
    if missing:
        print(f"ERROR: generated SDKSettings.json lacks {missing}", file=sys.stderr)
        return 1
    for name, entry in supported.items():
        missing = [key for key in CLANG_REQUIRED_TARGET_FIELDS if key not in entry]
        if missing:
            print(f"ERROR: SupportedTargets.{name} lacks {missing}", file=sys.stderr)
            return 1
        if not entry["Archs"]:
            print(f"ERROR: SupportedTargets.{name}.Archs is empty", file=sys.stderr)
            return 1

    json_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"generated {json_path} "
          f"(Version={version}, PLATFORM_NAME={platform}, "
          f"Archs={','.join(target['Archs'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
