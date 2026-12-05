"""Merge the firmware ELF into the hw_fi bitstream with updatemem, once, and record what went in (software/firmware/README.md, step 6).

    python merge_fw.py               # checks the ELF is current, merges, writes impl_1/hw_fi_wrapper_fw.bit + fw_manifest.json
    python merge_fw.py --check-only  # only the freshness check and the hashes

Paths: the ELF of firmware/app_component, the impl_1 run of hardware/hw_fi, and updatemem from --updatemem, else
$XILINX_VIVADO/bin, else the PATH, else the default install folder of Vivado 2025.2 on Windows.

The SoC has no debug module, so the firmware reaches the processor only through the bitstream. updatemem writes the time
into the bitstream header, so every merge gives another SHA-256 and a campaign refuses to resume against it: merge once
per campaign, and only when the firmware changed. The processor path is read from the .mmi (hw_fi_i/microblaze_riscv_0).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

FW = Path(__file__).resolve().parents[1]            # software/firmware: the Vitis workspace
REPO = FW.parents[1]
IMPL = REPO / "hardware" / "hw_fi" / "hw_fi.runs" / "impl_1"
APP = FW / "app_component"


def find_updatemem() -> Path:
    """updatemem of the Vivado install: $XILINX_VIVADO/bin, else the PATH, else the default Windows install folder."""
    name = "updatemem.bat" if os.name == "nt" else "updatemem"
    if os.environ.get("XILINX_VIVADO"):
        return Path(os.environ["XILINX_VIVADO"]) / "bin" / name
    found = shutil.which("updatemem")
    return Path(found) if found else Path(r"C:\AMDDesignTools\2025.2\Vivado\bin\updatemem.bat")
BUILD_RE = re.compile(rb"fw3 [A-Z][a-z]{2} [ \d]\d \d{4} \d\d:\d\d:\d\d")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elf", type=Path, default=APP / "build" / "app_component.elf")
    ap.add_argument("--impl", type=Path, default=IMPL)
    ap.add_argument("--updatemem", type=Path, default=None, help="path of updatemem (default: see above)")
    ap.add_argument("--out", type=Path, default=None, help="default <impl>/hw_fi_wrapper_fw.bit")
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--force", action="store_true", help="merge even if the ELF looks older than the sources")
    ap.add_argument("--no-big-hashes", action="store_true", help="skip the SHA-256 of the .ll / .ebd (about 730 MB)")
    a = ap.parse_args()

    bit, mmi = a.impl / "hw_fi_wrapper.bit", a.impl / "hw_fi_wrapper.mmi"
    out = a.out or a.impl / "hw_fi_wrapper_fw.bit"
    for p in (a.elf, bit, mmi):
        if not p.exists():
            print(f"missing: {p}")
            return 1

    srcs = [p for p in (APP / "src").glob("*") if p.suffix in (".c", ".h", ".ld", ".cmake")]
    newest = max(srcs, key=lambda p: p.stat().st_mtime) if srcs else None
    if newest and newest.stat().st_mtime > a.elf.stat().st_mtime:
        msg = f"the ELF is older than {newest.name}: build app_component again"
        if not a.force:
            print("refusing: " + msg)
            return 1
        print("WARNING: " + msg)

    elf_bytes = a.elf.read_bytes()
    m = BUILD_RE.search(elf_bytes)
    build = m.group(0).decode() if m else None
    if not build:
        print("WARNING: no firmware v3 build string in the ELF")
    proc = re.search(r'InstPath="([^"]*microblaze[^"]*)"', mmi.read_text(errors="replace"))
    proc = proc.group(1) if proc else "hw_fi_i/microblaze_riscv_0"
    print(f"ELF   {a.elf} ({build})\nbit   {bit}\nmmi   {mmi} (processor {proc})\nout   {out}")
    if a.check_only:
        return 0

    updatemem = a.updatemem or find_updatemem()
    cmd = [str(updatemem), "-meminfo", str(mmi), "-data", str(a.elf), "-proc", proc, "-bit", str(bit), "-out", str(out),
           "-force"]
    print("running:", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(r.stdout[-2000:])
    if r.returncode != 0 or not out.exists():
        sys.stdout.write(r.stderr[-2000:])
        print(f"updatemem failed (exit {r.returncode})")
        return 1

    man = {
        "made": dt.datetime.now().isoformat(timespec="seconds"),
        "firmware_build": build,
        "processor": proc,
        "files": {"elf": str(a.elf), "bit_in": str(bit), "mmi": str(mmi), "bit_fw": str(out)},
        "sha256": {"elf": sha256(a.elf), "bit_in": sha256(bit), "mmi": sha256(mmi), "bit_fw": sha256(out)},
    }
    if not a.no_big_hashes:
        for k in ("ll", "ebd"):
            p = a.impl / f"hw_fi_wrapper.{k}"
            if p.exists():
                print(f"hashing {p.name} ...")
                man["files"][k] = str(p)
                man["sha256"][k] = sha256(p)
    mf = a.impl / "fw_manifest.json"
    mf.write_text(json.dumps(man, indent=1), encoding="utf-8")
    print(f"wrote {out}\nwrote {mf}\nbit_fw sha256 {man['sha256']['bit_fw']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
