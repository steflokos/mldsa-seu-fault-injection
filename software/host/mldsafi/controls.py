"""Block-RAM positive-control targets: bits whose flip fails every burst until it is flipped back (host 3.5.0).

One twiddle-factor bit in the ROM of the last layer of each forward NTT of the accelerator: entry 200, value bit 5. That
layer reads entries 128-255 on every NTT, so the flip is read in every operation that uses the NTT (5 ROMs on the sign
path, 3 on the verify path). On server 1.0.3 all 8 flips were seen, failed the main burst and were restored;
on 1.0.11 one of them failed 4 of 12 operations until one flip-back. Used by qualification
Q10 and Q16, which prove the block-RAM flip and its blind flip-back without a readback (the server masks block-RAM content
readback since 1.0.5).

The table comes from the HLS source (k_dsa.cpp), the ROM names of the last layer from the HLS Verilog, the bit positions
from the .ll: value bits 0-15 of entry a sit at BIT 16a+v (runs/bram_write/README.md, test 1).
`qualify.bram_controls` can name the targets instead ("far:word:bit" strings), e.g. for another design.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from . import config as C
from .targets import LL, Target

ZETAS_SRC = "hls/hlsIntegration/k_dsa.cpp"
VERILOG = "hls/hlsIntegration/mldsa/mldsa2/impl/ip/hdl/verilog"
ENTRY, VBIT = 200, 5          # table entry and value bit (the last layer reads entries 128-255)
LAST_LAYER_START = 128        # a forward-NTT layer with start s reads entries s..2s-1


def zetas_table(mbv: Path = C.MBV) -> list[int]:
    src = (mbv / ZETAS_SRC).read_text(encoding="utf-8", errors="replace")
    m = re.search(r"static const int32_t zetas\[NI\]\s*=\s*\{(.*?)\};", src, re.S)
    if m is None:
        raise ValueError(f"no zetas table in {mbv / ZETAS_SRC}")
    z = [int(x) for x in re.findall(r"-?\d+", m.group(1))]
    if len(z) != 256:
        raise ValueError(f"the zetas table in {mbv / ZETAS_SRC} has {len(z)} entries, not 256")
    return z


def table_bit(z: list[int], entry: int, vbit: int) -> int:
    """Value bit of a table entry as the 23-bit ROM word stores it (two's complement)."""
    return (z[entry] & ((1 << 23) - 1)) >> vbit & 1


def last_layer_roms(mbv: Path = C.MBV) -> set[str]:
    """Names of the zetas ROMs of every forward-NTT layer module that starts at 128, from the HLS Verilog."""
    out = set()
    for f in (mbv / VERILOG).glob("mldsa_accelerator_*nttVer_layerVer*.v"):
        if "invntt" in f.name:
            continue
        t = f.read_text(encoding="utf-8", errors="replace")
        roms = re.findall(r"\b(zetas\d+_U)\b", t)
        starts = set(int(x) for x in re.findall(r"index\w*\s*<=\s*32'd(\d+);", t))
        starts |= set(int(x) for x in re.findall(r"ap_sig_allocacmp_index\w*\s*=\s*32'd(\d+);", t))
        if roms and starts == {LAST_LAYER_START}:
            out.add(roms[0])
    return out


def zetas_controls(ll: LL, accel: str = "/mldsa_accelerator_", mbv: Path = C.MBV) -> list[Target]:
    """One target per last-layer zetas ROM of the accelerator (BIT 16 x ENTRY + VBIT), sign path first. The target's
    info says the ROM, the path (sign / verify) and the table value of the bit."""
    roms = last_layer_roms(mbv)
    if not roms:
        raise ValueError(f"no forward-NTT layer with start {LAST_LAYER_START} found in {mbv / VERILOG}")
    z = zetas_table(mbv)
    want = 16 * ENTRY + VBIT
    by_site: dict[int, tuple[str, str, str]] = {}
    for i, site in enumerate(ll.sites):
        cell = ll.bram_cell.get(site, "")
        m = re.search(r"/(zetas\d+_U)(?:/|$)", cell)
        if m and m.group(1) in roms and accel in cell:
            path = ("sign" if "grp_dataflow_fu_864" in cell else "verify" if "grp_k_verify_1_fu_693" in cell
                    else "other")
            by_site[i] = (m.group(1), path, cell)
    a = ll.bram
    found = []
    for i in range(len(a[0])):
        s = a[2][i]
        if s in by_site and a[3][i] == want:
            rom, path, cell = by_site[s]
            fo = a[1][i]
            info = f"control {path} {rom} entry {ENTRY} bit {VBIT} (table bit {table_bit(z, ENTRY, VBIT)}): {cell}"
            found.append((path != "sign", rom, Target(0, "bram", a[0][i], fo // 32, fo % 32, ll.sites[s], info)))
    found.sort(key=lambda x: (x[0], x[1]))
    out = [t for _, _, t in found]
    for k, t in enumerate(out):
        t.id = 900_000 + k
    return out


def parse_controls(items: Iterable[str]) -> list[Target]:
    """qualify.bram_controls = ["0x00800123:4:17", ...]: explicit positive-control targets."""
    out = []
    for k, s in enumerate(items):
        f, w, b = (x.strip() for x in str(s).split(":"))
        out.append(Target(900_000 + k, "bram", int(f, 0), int(w), int(b), "", f"control qualify.bram_controls[{k}]"))
    return out


def bram_controls(cfg: dict, cache_dir: Path, log=print) -> list[Target]:
    """The block-RAM positive-control targets of this design: qualify.bram_controls if set, else the zetas bits."""
    given = cfg.get("qualify", {}).get("bram_controls") or []
    if given:
        return parse_controls(given)
    ll = LL.load(C.path(cfg, "skraft", "ll"), cache_dir, log)
    return zetas_controls(ll, cfg["skraft"].get("accel_hier", "/mldsa_accelerator_"))
