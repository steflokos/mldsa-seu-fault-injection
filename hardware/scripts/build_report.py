#!/usr/bin/env python3
"""Check that finished Vivado implementation runs are comparable, and print the numbers the thesis tables use.

    python build_report.py baseline=hw_baseline\\hw_baseline.runs\\impl_1 wdt=hw_wdt\\hw_wdt.runs\\impl_1 ^
                           floor=hw_floor\\hw_floor.runs\\impl_1 fi=hw_fi\\hw_fi.runs\\impl_1 [--ref fi] [--ip-params] [--netlist]

(run from hardware\\). It works with any project name: it looks for <project>.srcs and <project>.gen in the project folder, and for the one <block design>_wrapper.* in each run folder
(the user names each project and its block design after the folder: hw_baseline, hw_wdt, hw_floor, hw_fi).

Reads only files Vivado has already written (<top>.tcl, <top>.vdi, *.rpt, *.xci); it never starts Vivado.
Exit status 1 if the implementation flows differ.
"""
import glob, json, os, re, sys, zipfile

STEPS = r"link_design|init_design|opt_design|power_opt_design|place_design|post_place_power_opt_design|phys_opt_design|route_design|post_route_phys_opt_design|write_bitstream"
STEP_RE = re.compile(r"^\s*(%s)\b(.*)$" % STEPS)
# tcl.collectionResultDisplayLimit: how many objects the Tcl console prints (audit_isolation.tcl sourced in the GUI before
# 2026-11-14 left it at 0 in the session, and Vivado copies session parameters into the run script); it changes no result
BENIGN_PARAMS = re.compile(r"^(project\.|chipscope\.|runs\.launchOptions|bd\.open\.|synth\.vivado\.isSynthRun|constraints\.enableBinary|ips\.enableIPCache|project\.compositeFile|tcl\.collectionResultDisplayLimit)")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def flow_of(tcl):
    steps, xdc, params = {}, [], []
    for ln in tcl.splitlines():
        m = STEP_RE.match(ln)
        if m:
            args = " ".join(m.group(2).replace("-logic_location_file", "").split())
            # the top is named after the project (hw_baseline_wrapper, hw_wdt_wrapper, ...): not a flow difference
            args = re.sub(r"\S+_wrapper\b", "<top>_wrapper", args)
            steps[m.group(1)] = (steps[m.group(1)] + " | " if m.group(1) in steps else "") + (args or "(defaults)")
        m = re.match(r"^\s*read_xdc\s+(\S+)", ln)
        if m:
            xdc.append(os.path.basename(m.group(1)))
        m = re.match(r"^\s*set_param\s+(\S+)\s+(.*)$", ln)
        if m and not BENIGN_PARAMS.match(m.group(1)):
            params.append(m.group(1) + " " + m.group(2).strip())
    return steps, xdc, params


def synth_of(tcl, vds):
    cmd = next((" ".join(l.split()) for l in tcl.splitlines() if l.startswith("synth_design")), "?")
    asked = any(l.startswith("read_checkpoint") and "-incremental" in l for l in tcl.splitlines())
    incr = "no" if not asked else ("requested, not used (full resynthesis)" if "A full resynthesis will be run" in vds else "USED")
    xdc = [os.path.basename(m) for m in re.findall(r"^read_xdc\s+(\S+)", tcl, re.M)]
    return cmd, incr, xdc


def first(rx, text, cast=str, group=1):
    m = re.search(rx, text, re.M)
    return cast(m.group(group)) if m else None


def metrics_of(d):
    top = top_of(d)
    util = read(os.path.join(d, top + "_utilization_placed.rpt"))
    tim = read(os.path.join(d, top + "_timing_summary_routed.rpt"))
    pwr = read(os.path.join(d, top + "_power_routed.rpt"))
    ctl = read(os.path.join(d, top + "_control_sets_placed.rpt"))
    vdi = read(os.path.join(d, top + ".vdi"))
    rte = read(os.path.join(d, top + "_route_status.rpt"))
    met = read(os.path.join(d, top + "_methodology_drc_routed.rpt"))
    m = {}
    for key, rx in (("CLB LUTs", r"^\|\s*CLB LUTs\s*\|\s*(\d+)"), ("  LUT as logic", r"^\|\s*LUT as Logic\s*\|\s*(\d+)"),
                    ("  LUT as dist. RAM", r"^\|\s*LUT as Distributed RAM\s*\|\s*(\d+)"), ("  LUT as SRL", r"^\|\s*LUT as Shift Register\s*\|\s*(\d+)"),
                    ("CLB registers", r"^\|\s*CLB Registers\s*\|\s*(\d+)"), ("BRAM tiles", r"^\|\s*Block RAM Tile\s*\|\s*([\d.]+)"),
                    ("  RAMB36 / RAMB18", None), ("DSP", r"^\|\s*DSPs\s*\|\s*(\d+)"), ("CARRY8", r"^\|\s*CARRY8\s*\|\s*(\d+)")):
        m[key] = first(rx, util) if rx else "%s / %s" % (first(r"^\|\s*RAMB36E2\s*\|\s*(\d+)", util), first(r"^\|\s*RAMB18E2\s*\|\s*(\d+)", util))
    m["control sets"] = first(r"^\|\s*Total control sets\s*\|\s*(\d+)", ctl)
    row = re.search(r"WNS\(ns\).*\n\s*-+.*\n\s*([-\d.\s]+)\n", tim)
    v = row.group(1).split() if row else []
    if len(v) >= 12:
        m["WNS / WHS (ns)"] = "%s / %s" % (v[0], v[4])
        m["endpoints (failing)"] = "%s (%s)" % (v[3], int(v[2]) + int(v[6]) + int(v[10]))
    else:
        m["WNS / WHS (ns)"] = m["endpoints (failing)"] = None
    for key, rx in (("power total (W)", r"Total On-Chip Power \(W\)\s*\|\s*([\d.]+)"), ("  dynamic", r"Dynamic \(W\)\s*\|\s*([\d.]+)"),
                    ("  static", r"Device Static \(W\)\s*\|\s*([\d.]+)"), ("  Tj (C)", r"Junction Temperature \(C\)\s*\|\s*([\d.]+)"),
                    ("  confidence", r"Confidence Level\s*\|\s*(\w+)")):
        m[key] = first(rx, pwr)
    for key, name in (("  signals", "Signals"), ("  CLB logic", "CLB Logic"), ("  clocks", "Clocks"), ("  block RAM", "Block RAM")):
        m[key] = first(r"^\|\s*%s\s*\|\s*([\d.<]+)" % name, pwr)
    e = re.search(r"This design has (\d+) essential bits out of (\d+) total \(([\d.]+)%\)", vdi)
    m["essential bits"] = "%s (%s%%)" % (format(int(e.group(1)), ","), e.group(3)) if e else None
    routable = first(r"# of routable nets\.+ :\s+(\d+)", rte, int)
    routed = first(r"# of fully routed nets\.+ :\s+(\d+)", rte, int)
    m["unrouted nets"] = None if routable is None else routable - routed
    m["methodology"] = " ".join("%s:%s" % (r, n) for r, _, n in re.findall(r"^\|\s*([A-Z]+-\d+)\s*\|\s*(\w+)\s*\|[^|]*\|\s*(\d+)", met, re.M)) or "none"
    return m


def top_of(run_dir):
    """<block design>_wrapper, from the one *_wrapper.vdi (implementation) or *_wrapper.vds (synthesis) in run_dir."""
    hits = sorted(glob.glob(os.path.join(run_dir, "*_wrapper.vdi")) or glob.glob(os.path.join(run_dir, "*_wrapper.vds")))
    return os.path.splitext(os.path.basename(hits[0]))[0] if len(hits) == 1 else "hw_fi_wrapper"


def project_dir(proj, kind):
    """<project>.srcs or <project>.gen of the project in folder proj, whatever the project is called."""
    hits = sorted(glob.glob(os.path.join(proj, "*." + kind)))
    return hits[0] if len(hits) == 1 else os.path.join(proj, "hw." + kind)


def ip_params(proj):
    out = {}
    bds = glob.glob(os.path.join(project_dir(proj, "srcs"), "sources_1", "bd", "*", "ip"))
    base = bds[0] if len(bds) == 1 else os.path.join(project_dir(proj, "srcs"), "sources_1", "bd", "hw", "ip")
    if not os.path.isdir(base):
        return out
    for ip in sorted(os.listdir(base)):
        xci = os.path.join(base, ip, ip + ".xci")
        if not os.path.isfile(xci):
            continue
        d = json.load(open(xci, encoding="utf-8"))["ip_inst"]
        p = {}
        for sec in ("component_parameters", "model_parameters"):
            for k, v in d["parameters"].get(sec, {}).items():
                if re.search(r"ADDR|Component_Name|TLM_COMPONENT|EST_POWER|FREQ_HZ_d|_d$", k):
                    continue
                v = v[0].get("value") if isinstance(v, list) and v and isinstance(v[0], dict) else v
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    pass
                p[sec[0] + ":" + k] = v
        out[d["cell_name"]] = (d["component_reference"], p)
    return out


def netlist_counts(proj):
    try:
        from compression import zstd
    except ImportError:
        return "needs Python 3.14 (compression.zstd)"
    hits = glob.glob(os.path.join(project_dir(proj, "gen"), "sources_1", "bd", "*", "ip", "*_mldsa_accelerator_2_0_0", "*_mldsa_accelerator_2_0_0.dcp"))
    dcp = hits[0] if len(hits) == 1 else ""
    if not os.path.isfile(dcp):
        return "accelerator DCP not found"
    t = zstd.decompress(zipfile.ZipFile(dcp).read(os.path.basename(dcp)[:-4] + ".edf")).decode("utf-8", "replace")
    return "%d instances, %d cells, %d nets" % (t.count("(instance "), t.count("(cell "), t.count("(net "))


def physopt_result(vdi):
    """What the standalone phys_opt_design step did (information only: it is not a flow setting)."""
    i = vdi.find("Command: phys_opt_design")
    if i < 0:
        return "not run"
    if "No setup violation found. The netlist was not modified." in vdi[i:i + 6000]:
        return "no violation, netlist unchanged"
    return "netlist modified"


def differs(r):
    """A flow row is a real difference unless it is only the date, or incremental synthesis that was asked for but not used."""
    if r[0] in ("run started", "phys_opt result"):
        return False
    if r[0] == "incremental synthesis":
        return any(v == "USED" for v in r[1:])
    return len(set(map(str, r[1:]))) != 1


def table(title, rows, labels, ref):
    print("\n== %s" % title)
    w = max(len(r[0]) for r in rows) + 2
    cw = max([len(l) for l in labels] + [len(str(v)) for r in rows for v in r[1:]]) + 2
    print(" " * w + "".join(l.ljust(cw) for l in labels))
    for r in rows:
        vals = r[1:]
        flag = "   <-- differs" if differs(r) else ""
        print(r[0].ljust(w) + "".join(str(v).ljust(cw) for v in vals) + flag)


def main(argv):
    ref, opts, runs = None, set(), []
    it = iter(argv)
    for a in it:
        if a == "--ref":
            ref = next(it)
        elif a.startswith("--"):
            opts.add(a)
        elif "=" in a:
            runs.append(tuple(a.split("=", 1)))
    if len(runs) < 2:
        print(__doc__)
        return 2
    labels = [l for l, _ in runs]
    info = {}
    for label, d in runs:
        d = os.path.abspath(d)
        proj = os.path.dirname(os.path.dirname(d))
        top = top_of(d)
        tcl = read(os.path.join(d, top + ".tcl"))
        vdi = read(os.path.join(d, top + ".vdi"))
        if not tcl or not vdi:
            print("%s: no %s.tcl / .vdi in %s (run not finished?)" % (label, top, d))
            return 2
        steps, xdc, params = flow_of(tcl)
        sd = os.path.join(os.path.dirname(d), "synth_1")
        s_top = top_of(sd)
        s_cmd, s_incr, s_xdc = synth_of(read(os.path.join(sd, s_top + ".tcl")), read(os.path.join(sd, s_top + ".vds")))
        info[label] = dict(proj=proj, steps=steps, xdc=xdc, params=params, s_cmd=s_cmd, s_incr=s_incr, s_xdc=s_xdc,
                           vivado="v%s %s" % (first(r"# Vivado v([\d.]+)", vdi), first(r"SW Build (\d+)", vdi)),
                           date=first(r"Start of session at: (.*)", vdi), physopt=physopt_result(vdi), metrics=metrics_of(d))
    ref = ref or labels[-1]
    bad = 0

    rows = [("Vivado", *[info[l]["vivado"] for l in labels]), ("run started", *[info[l]["date"] for l in labels]),
            ("synth_design", *[re.sub(r"-top \S+_wrapper ", "", info[l]["s_cmd"]) for l in labels]),
            ("incremental synthesis", *[info[l]["s_incr"] for l in labels])]
    for name in [n for n in STEPS.split("|") if any(n in info[l]["steps"] for l in labels)]:
        rows.append((name, *[info[l]["steps"].get(name, "-") for l in labels]))
    rows.append(("phys_opt result", *[info[l]["physopt"] for l in labels]))
    rows.append(("set_param (non-benign)", *[("; ".join(info[l]["params"]) or "-") for l in labels]))
    table("FLOW (a difference here makes the builds not comparable)", rows, labels, ref)
    bad = sum(1 for r in rows if differs(r))

    table("CONSTRAINT FILES (differences are expected only where a feature is under test)",
          [("impl read_xdc", *[", ".join(info[l]["xdc"]) for l in labels]), ("synth read_xdc", *[", ".join(info[l]["s_xdc"]) for l in labels])], labels, ref)

    keys = list(info[labels[0]]["metrics"])
    table("RESULTS (utilization = post-place report, timing/power = post-route)", [(k, *[info[l]["metrics"][k] for l in labels]) for k in keys], labels, ref)

    if "--ip-params" in opts:
        print("\n== IP PARAMETERS vs reference '%s' (resolved .xci values)" % ref)
        R = ip_params(info[ref]["proj"])
        for l in labels:
            if l == ref:
                continue
            P = ip_params(info[l]["proj"])
            print("-- %s: %d cells (reference %d); only here: %s; only in reference: %s" % (l, len(P), len(R), sorted(set(P) - set(R)), sorted(set(R) - set(P))))
            for cell in sorted(set(P) & set(R)):
                diff = [(k, P[cell][1].get(k), R[cell][1].get(k)) for k in sorted(set(P[cell][1]) | set(R[cell][1])) if P[cell][1].get(k) != R[cell][1].get(k)]
                if P[cell][0] != R[cell][0]:
                    diff.insert(0, ("IP VERSION", P[cell][0], R[cell][0]))
                if diff:
                    print("   %s: %s%s" % (cell, "; ".join("%s %s->%s" % d for d in diff[:6]), " ..." if len(diff) > 6 else ""))

    if "--netlist" in opts:
        print("\n== ACCELERATOR NETLIST (synthesized out of context; equal counts = same design)")
        for l in labels:
            print("  %-12s %s" % (l, netlist_counts(info[l]["proj"])))

    print("\nFLOW %s" % ("IDENTICAL" if bad == 0 else "DIFFERS in %d row(s): not comparable" % bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
