"""Ch6 localization on the seed-42 thesis campaigns (data/campaign_idle, data/campaign_during): the flip-flop roles
and block-RAM groups of Chapter 6, at both timings, with paired McNemar per role. The instrumentation flip-flops
are not in the ff class of these runs (host 3.4.0), so no hold list is needed. Rows as in the rates: no INFRA,
no multi-bit (SEEN+OTHER outside ff), no during-late. python -I fault_localization.py"""
import csv, re, math, pickle
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RES = REPO / "data"
# the RTL of the HLS run (hardware/README.md, step 2), for the stream map of the dataflow regions
VER = REPO / "hardware" / "hls" / "hlsIntegration" / "mldsa" / "mldsa2" / "syn" / "verilog"
SCR = Path(__file__).parent
RUNS = {"idle": "campaign_idle", "during": "campaign_during"}
FAIL = {"SDC", "DUE_HANG", "DUE_CRASH", "LATENT"}
Z = 1.959963984540054
out = []
def say(s=""):
    out.append(s); print(s)

def wilson(k, n):
    if n == 0: return (float("nan"),) * 2
    p = k / n; d = 1 + Z * Z / n; c = (p + Z * Z / (2 * n)) / d
    h = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / d
    return max(0, c - h), min(1, c + h)

# ---------------------------------------------------------------- stream map from the generated RTL
def stream_map(vfile, kernel_inst):
    txt = (VER / vfile).read_text()
    m = {}
    for blk in re.finditer(r"^mldsa_accelerator_(fifo_w\w+|start_for_\w+) (\w+)\((.*?)\n\);", txt, re.S | re.M):
        inst, body = blk.group(2), blk.group(3)
        w = re.search(r"\.if_write\((\w+)\)", body); r = re.search(r"\.if_read\((\w+)\)", body)
        prod = re.match(r"(\w+?_U0)_", w.group(1)).group(1) if w and re.match(r"(\w+?_U0)_", w.group(1)) else "?"
        cons = re.match(r"(\w+?_U0)_", r.group(1)).group(1) if r and re.match(r"(\w+?_U0)_", r.group(1)) else "?"
        m[f"{kernel_inst}/{inst}"] = (blk.group(1), prod, cons)
    return m
# from the RTL when the HLS output is there, else from the same map saved in data/builds/hls/stream_map.tsv
if (VER / "mldsa_accelerator_dataflow.v").exists():
    SMAP = {**stream_map("mldsa_accelerator_dataflow.v", "grp_dataflow_fu_864"),
            **stream_map("mldsa_accelerator_k_verify_1.v", "grp_k_verify_1_fu_693")}
else:
    SMAP = {r["path"]: (r["fifo"], r["producer"], r["consumer"]) for r in
            csv.DictReader(open(RES / "builds" / "hls" / "stream_map.tsv", encoding="utf-8"), delimiter="\t")}
fam = lambda p: re.sub(r"(_\d+)*_U0$", "", p)

def stream_family(prod, cons):
    pf, cf = fam(prod), fam(cons)
    ntt = re.compile(r"(nttVer_layerVer|invnttVer_layerVer_int|splitVer|mergeVer|ntt|invntt)", re.I)
    if ntt.search(pf) and ntt.search(cf): return "NTT/INTT inter-layer"
    if re.search(r"write|pack_sig|make_hint|write_discard|chk|norm|ver_pre|compare", cf + pf, re.I): return "check / release / decision path"
    if re.search(r"readmem|unpack|load", pf, re.I): return "input unpacking"
    if re.search(r"shake|keccak|make_buf|make_seed|challenge|expand|rej_|sample", pf + cf, re.I): return "hash / sampling"
    if ntt.search(pf) or ntt.search(cf): return "into or out of an NTT"
    return "other arithmetic"


import json
CTRL = re.compile(r"(raddr|waddr|mOutPtr|num_data_cnt|empty_n|full_n)")
def ff_role(net):
    first = net.split("/")[0]
    leaf = net.rsplit("/", 1)[-1]
    if first.endswith("m_axi_U") or first == "control_s_axi_U": return "bus adapters"
    if CTRL.search(leaf): return "FIFO control"
    if "ap_CS_fsm" in leaf: return "FSM state"
    if re.search(r"ap_enable_reg|ap_loop_init|ap_done|ap_start|ap_ready|ap_idle|ap_sync|ap_continue|ap_loop_exit|flow_control", net): return "pipeline / handshake control"
    parts = net.split("/")
    if len(parts) >= 3 and (parts[1].endswith("_U") and not parts[1].endswith("_U0")) or "fifo" in net: return "FIFO data"
    return "datapath / loop state"
def ff_stream(net):
    parts = net.split("/")
    if len(parts) >= 2:
        key = f"{parts[0]}/{parts[1]}"
        if key in SMAP: return key
    return None
def ff_proc(net):
    parts = net.split("/")
    if parts[0].endswith("_U") or len(parts) < 3: return "top / bus"
    return fam(parts[1]) if parts[1].endswith("_U0") else parts[1]
def kernel(net):
    return {"grp_dataflow_fu_864": "sign", "grp_k_verify_1_fu_693": "verify"}.get(net.split("/")[0], "other")
def kinds(r): return set((r["kinds"] or "").split())
def isf(r): return r["outcome"] in FAIL
def m(sub):
    n = len(sub); k = sum(map(isf, sub))
    sdc = [r for r in sub if r["outcome"] == "SDC"]
    return dict(n=n, fail=k, vf=k / n if n else 0, ci=wilson(k, n), sdc=len(sdc),
                hang=sum(r["outcome"] == "DUE_HANG" for r in sub), latent=sum(r["outcome"] == "LATENT" for r in sub),
                pers=sum(r["pattern"] == "PERSISTENT" for r in sdc),
                invalid=sum("SIG_WRONG" in kinds(r) and r["sig_verifies"] == "0" for r in sdc),
                validdiff=sum(kinds(r) == {"SIG_WRONG"} and r["sig_verifies"] == "1" for r in sdc),
                frej=sum("VER_FALSE_REJECT" in kinds(r) for r in sdc), facc=sum("VER_FALSE_ACCEPT" in kinds(r) for r in sdc))
def midp(b, c):
    n = b + c
    if n == 0: return 1.0
    k = min(b, c)
    cdf = sum(math.comb(n, i) for i in range(k)) / 2 ** n
    pk = math.comb(n, k) / 2 ** n
    return min(1.0, 2 * (cdf + pk / 2))
HDR = "| group | n | share | fail | VF % (95 % CI) | share of failures | SDC | persistent | invalid sig | valid-diff | false rej | false acc | hang | latent |"
def row(name, x, ntot, ftot):
    lo, hi = x["ci"]
    return (f"| {name} | {x['n']:,} | {100*x['n']/ntot:.1f} % | {x['fail']:,} | {100*x['vf']:.2f} ({100*lo:.2f}–{100*hi:.2f}) | "
            f"{100*x['fail']/max(1,ftot):.1f} % | {x['sdc']} | {x['pers']} | {x['invalid']} | {x['validdiff']} | {x['frej']} | {x['facc']} | {x['hang']} | {x['latent']} |")
def valid(r):
    return r["outcome"] not in ("", "INFRA") and not (r["obs"] == "SEEN+OTHER" and r["cls"] != "ff") and r["timing"] in ("idle", "during")
data = {}
for t, run in RUNS.items():
    rows = list(csv.DictReader(open(RES / run / f"{run}_results.csv", newline="", encoding="utf-8")))
    data[t] = [r for r in rows if valid(r)]
    for r in data[t]:
        r["_net"] = r["info"].split("/U0/", 1)[-1] if r["cls"] == "ff" else ""
key = lambda r: (r["cls"], r["far"].lower(), int(r["word"]), int(r["bit"]))
J = {}
say("# Localization on the seed-42 runs (fault_localization.py)\n")
say(f"Streams mapped from the RTL: {len(SMAP)}\n")
for t in ("idle", "during"):
    ff = [r for r in data[t] if r["cls"] == "ff"]
    ntot, ftot = len(ff), sum(map(isf, ff))
    say(f"## Flip-flops, {t} (n = {ntot:,}, failures {ftot:,})\n")
    say("### By register role\n"); say(HDR); say("|" + "---|" * 14)
    g = defaultdict(list)
    for r in ff: g[ff_role(r["_net"])].append(r)
    J[f"roles_{t}"] = {k: m(v) for k, v in g.items()}
    for name, sub in sorted(g.items(), key=lambda kv: -sum(map(isf, kv[1]))): say(row(name, m(sub), ntot, ftot))
    say(row("all", m(ff), ntot, ftot)); say()
    say("### FIFO control by register\n"); say(HDR); say("|" + "---|" * 14)
    g = defaultdict(list)
    for r in ff:
        if ff_role(r["_net"]) == "FIFO control": g[CTRL.search(r["_net"].rsplit("/", 1)[-1]).group(1)].append(r)
    J[f"fifo_regs_{t}"] = {k: m(v) for k, v in g.items()}
    for name, sub in sorted(g.items(), key=lambda kv: -len(kv[1])): say(row(name, m(sub), ntot, ftot))
    say()
    say("### FIFO control and data by stream family\n"); say(HDR); say("|" + "---|" * 14)
    g = defaultdict(list)
    for r in ff:
        if ff_role(r["_net"]) not in ("FIFO control", "FIFO data"): continue
        s = ff_stream(r["_net"])
        if s is None: g["(not a dataflow stream: bus adapters)"].append(r); continue
        typ, prod, cons = SMAP[s]
        fam_ = "start/handshake FIFOs" if typ.startswith("start_for") else stream_family(prod, cons)
        g[fam_ + (" [control]" if ff_role(r["_net"]) == "FIFO control" else " [data]")].append(r)
    J[f"families_{t}"] = {k: m(v) for k, v in g.items()}
    for name, sub in sorted(g.items(), key=lambda kv: -sum(map(isf, kv[1]))): say(row(name, m(sub), ntot, ftot))
    say()
    say("### Datapath / control by process family (top 15 by failures)\n"); say(HDR); say("|" + "---|" * 14)
    g = defaultdict(list)
    for r in ff:
        if ff_role(r["_net"]) in ("datapath / loop state", "pipeline / handshake control", "FSM state"):
            g[f"{kernel(r['_net'])}: {ff_proc(r['_net'])}"].append(r)
    for name, sub in sorted(g.items(), key=lambda kv: -sum(map(isf, kv[1])))[:15]: say(row(name, m(sub), ntot, ftot))
    say()
    if t == "during":
        say("### During: first failure in the other kernel's operation (was the target-independence check)\n")
        say("| kernel / role | n | failing | first failure in the other kernel's op | % of n |"); say("|---|---|---|---|---|")
        g = defaultdict(list)
        for r in ff:
            kk = kernel(r["_net"])
            if kk in ("sign", "verify"): g[(kk, ff_role(r["_net"]))].append(r)
        tot = {"sign": [0, 0, 0], "verify": [0, 0, 0]}
        for (kk, role), sub in sorted(g.items()):
            other = [r for r in sub if isf(r) and r["first_fail"] != "" and
                     (("SVN"[int(r["first_fail"]) % 3] in "VN") if kk == "sign" else ("SVN"[int(r["first_fail"]) % 3] == "S"))]
            tot[kk][0] += len(sub); tot[kk][1] += sum(map(isf, sub)); tot[kk][2] += len(other)
            say(f"| {kk} / {role} | {len(sub):,} | {sum(map(isf, sub))} | {len(other)} | {100*len(other)/len(sub):.2f} |")
        for kk, v in tot.items(): say(f"| **{kk} all** | {v[0]:,} | {v[1]} | {v[2]} | {100*v[2]/v[0]:.2f} |")
        J["other_kernel_first"] = tot
        say()
# paired per role
say("## Paired idle / during per role (same bits, same inputs)\n")
say("| role | pairs | a both | b idle only | c during only | d | f idle % | f during % | diff pt | mid-p |"); say("|---|---|---|---|---|---|---|---|---|---|")
iv = {key(r): r for r in data["idle"] if r["cls"] == "ff"}
dv = {key(r): r for r in data["during"] if r["cls"] == "ff"}
g = defaultdict(list)
for k in set(iv) & set(dv): g[ff_role(iv[k]["_net"])].append(k)
J["paired_roles"] = {}
for name, ks in sorted(g.items(), key=lambda kv: -len(kv[1])):
    a = sum(isf(iv[k]) and isf(dv[k]) for k in ks); b = sum(isf(iv[k]) and not isf(dv[k]) for k in ks)
    c = sum(not isf(iv[k]) and isf(dv[k]) for k in ks); d = len(ks) - a - b - c
    J["paired_roles"][name] = dict(n=len(ks), a=a, b=b, c=c, d=d, p=midp(b, c))
    say(f"| {name} | {len(ks):,} | {a} | {b} | {c} | {d} | {100*(a+b)/len(ks):.2f} | {100*(a+c)/len(ks):.2f} | {100*(c-b)/len(ks):+.2f} | {midp(b,c):.2g} |")
say()
say("## Outcome profile of the other classes\n"); say(HDR); say("|" + "---|" * 14)
for t in ("idle", "during"):
    for c in ("ess", "bram", "lutram"):
        sub = [r for r in data[t] if r["cls"] == c]
        if sub:
            x = m(sub); J[f"profile_{c}_{t}"] = x; say(row(f"{c} {t}", x, len(sub), max(1, x["fail"])))
say()
def btable(info):
    cell = (info or "").split(" ", 1)[-1]
    if re.search(r"invnttVer_layerVer_int_\d+_U0$", cell): return "inverse-NTT twiddle tables"
    if re.search(r"zetas\d+_U$", cell): return "forward-NTT twiddle tables"
    if "fifo" in cell: return "stream FIFOs"
    return "working arrays and other"
for t in ("idle", "during"):
    bram = [r for r in data[t] if r["cls"] == "bram"]
    say(f"### Block RAM by content ({t})\n"); say(HDR); say("|" + "---|" * 14)
    g = defaultdict(list)
    for r in bram: g[btable(r["info"])].append(r)
    J[f"bram_{t}"] = {k: m(v) for k, v in g.items()}
    for name, sub in g.items(): say(row(name, m(sub), len(bram), sum(map(isf, bram))))
    say()
say("## Invalid signatures released, false accepts and false rejects\n")
for t in ("idle", "during"):
    for c in ("ess", "ff", "bram", "lutram"):
        sub = [r for r in data[t] if r["cls"] == c]
        x = m(sub); J[f"profile_{c}_{t}"] = x
        say(f"- {t} {c}: invalid sig {x['invalid']} of {x['n']:,} ({100*x['invalid']/x['n']:.2f} %); valid-but-different {x['validdiff']}; false accepts {x['facc']}; false rejects {x['frej']}; hangs {x['hang']}; SDC {x['sdc']} (persistent {x['pers']})")
(Path(__file__).parent / "out").mkdir(exist_ok=True)
(Path(__file__).parent / "out" / "fault_localization.md").write_text("\n".join(out), encoding="utf-8")
(Path(__file__).parent / "out" / "fault_localization.json").write_text(json.dumps(J, indent=1, default=str), encoding="utf-8")
