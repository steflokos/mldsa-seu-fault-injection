"""Copy the firmware v3 sources into the Vitis application and set its build options (software/firmware/README.md, step 5).

    python install_fw.py            # firmware/src/* -> firmware/app_component/src/, patch UserConfig.cmake and lscript.ld
    python install_fw.py --dry-run  # only show what would happen

The sources are COPIED: firmware/src stays the reference, and a changed source must be copied again (--force). Build
options set:
  UserConfig.cmake  -O2, -g, -Wall -Wextra, -ffunction-sections -fdata-sections (USER_COMPILE_GARBAGE), -Wl,--gc-sections
  lscript.ld        stack 0x1000, heap 0x400 (the firmware needs about 45 KB of the 64 KB local memory)
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

SW = Path(__file__).resolve().parent.parent
SRC = SW / "src"
APP = SW / "app_component" / "src"

CMAKE_EDITS = [
    (r"set\(USER_COMPILE_OPTIMIZATION_LEVEL[^)]*\)", "set(USER_COMPILE_OPTIMIZATION_LEVEL -O2)"),
    (r"set\(USER_COMPILE_DEBUG_LEVEL[^)]*\)", "set(USER_COMPILE_DEBUG_LEVEL -g)"),
    (r"set\(USER_COMPILE_WARNINGS_ALL[^)]*\)", "set(USER_COMPILE_WARNINGS_ALL -Wall)"),
    (r"set\(USER_COMPILE_WARNINGS_EXTRA[^)]*\)", "set(USER_COMPILE_WARNINGS_EXTRA -Wextra)"),
    (r'set\(USER_COMPILE_GARBAGE[^)]*\)', 'set(USER_COMPILE_GARBAGE "-Wl,--gc-sections")'),
    (r"set\(USER_LINK_OTHER_FLAGS\s*\)", 'set(USER_LINK_OTHER_FLAGS\n    "-Wl,--gc-sections"\n)'),
]
LSCRIPT_EDITS = [
    (r"(_STACK_SIZE\s*=\s*DEFINED\(_STACK_SIZE\)\s*\?\s*_STACK_SIZE\s*:\s*)0x[0-9A-Fa-f]+", r"\g<1>0x1000"),
    (r"(_HEAP_SIZE\s*=\s*DEFINED\(_HEAP_SIZE\)\s*\?\s*_HEAP_SIZE\s*:\s*)0x[0-9A-Fa-f]+", r"\g<1>0x400"),
]


def patch(path: Path, edits, dry: bool) -> None:
    text = path.read_text(encoding="utf-8")
    new = text
    for pat, rep in edits:
        new2, n = re.subn(pat, rep, new)
        if n == 0:
            print(f"  WARNING {path.name}: pattern not found, set it by hand: {pat}")
        new = new2
    if new != text:
        print(f"  patched {path}")
        if not dry:
            path.write_text(new, encoding="utf-8")
    else:
        print(f"  {path.name}: already as wanted")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="overwrite .c/.h files of the same name already in the app")
    a = ap.parse_args()

    if not APP.is_dir():
        print(f"{APP} does not exist: create the application component first (software/firmware/README.md, step 4)")
        return 1
    files = sorted(p for p in SRC.glob("*") if p.suffix in (".c", ".h")) if SRC.is_dir() else []
    if not files:
        print(f"nothing to copy: {SRC} has no sources")
        return 1
    same = {p.name for p in files if (APP / p.name).exists() and (APP / p.name).read_bytes() == p.read_bytes()}
    clash = [p.name for p in files if (APP / p.name).exists() and p.name not in same]
    if clash and not a.force:
        print(f"refusing: these exist in {APP} already: {clash} (use --force to overwrite)")
        return 1
    other_c = [p.name for p in APP.glob("*.c") if p.name not in {f.name for f in files}]
    if other_c:
        print(f"WARNING: other C files in the app will be compiled too: {other_c}")

    lscript = APP / "lscript.ld"
    if lscript.exists():
        m = re.search(r"local_memory\w*\s*:\s*ORIGIN\s*=\s*0x0+\s*,\s*LENGTH\s*=\s*(0x[0-9A-Fa-f]+)", lscript.read_text())
        if m and int(m.group(1), 16) != 0x10000:
            print(f"WARNING: local memory in lscript.ld is {m.group(1)}, expected 0x10000: is the platform from the hw_fi XSA?")

    for p in files:
        if p.name in same:
            print(f"  {p.name}: already there")
            continue
        print(f"  copy {p.name}")
        if not a.dry_run:
            shutil.copy2(p, APP / p.name)
    cfg = APP / "UserConfig.cmake"
    if cfg.exists():
        patch(cfg, CMAKE_EDITS, a.dry_run)
    else:
        print("  WARNING: UserConfig.cmake not found; set -O2 and --gc-sections in the component settings")
    if lscript.exists():
        patch(lscript, LSCRIPT_EDITS, a.dry_run)
    cml = APP / "CMakeLists.txt"
    if cml.exists() and not a.dry_run:
        cml.touch()  # the CMake file globs the sources: a touch makes ninja re-run CMake
    print("done. Build app_component in Vitis, then run merge_fw.py." if not a.dry_run else "dry run: nothing changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
