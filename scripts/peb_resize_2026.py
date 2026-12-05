#!/usr/bin/env python3
"""peb_resize_2026.py -- re-size the PEB golds under IS 800:2026 on two seismic routes (owner decision Dec 2026:
size both and compare; the owner picks the route per job).

  ndf      IS 800:2026 18.3.5: the single-storey industrial frames of both directions as non-ductile frames, R 1.5
           (18.3.4); 18.4-18.12 (section class, material, detailing) do not apply; 18.13 conditions checked
  2007     the comparison basis: the same job re-sized under IS 800:2007 with the same engine and sizer (the gold's
           declared systems and R; no 2026 rule)
  ductile  the job's declared OMF / SMF / OCBF / SCBF systems with the 18.3 R of each direction (ruling R7); the
           Section 18 class rows screened by the sizer (18.10.3 OMF plastic or compact; 18.11.3.1 SMF and 18.8.4.1 SCBF
           columns plastic); SMF jobs in E250 B0 (18.11.1); SCBF braces re-selected as plastic sections (18.8.2.5)

Both routes: the deterministic auto-sizer (steel_engine/peb_autosize.autosize) with the strict lever-study rules, the
14.4.3 anchor minimum (six anchors at a slab base transferring earthquake forces), the edition review notes and the
detailing declarations ('not evaluated' Section 18 / connection rows) waived and listed.  IN_Ex5 (rooftop PV on the
IN_Ex1 shed as built) is sized as IN_Ex1 with the PV (the lever study's solar job) as a strengthening: no plate below
the as-built size.

usage:
  python scripts/peb_resize_2026.py --jobs-root <gold jobs_hr> --work <dir> [--job IN_Ex1_... ...]
      [--routes 2007,ndf,ductile] [--max-runs 8]
Writes <work>/<job>/<route>/autosize.json (the sizer's record) and <work>/resize_2026.json / .md (the comparison).
"""
import argparse
import re
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "steel_engine"), HERE]

import peb_autosize as A          # noqa: E402
import peb_lever_study as LS      # noqa: E402

EX1, EX5 = "IN_Ex1_PEB_factory_shed_tapered_Bengaluru", "IN_Ex5_PEB_rooftop_solar_check_Bengaluru"
# IS 800:2026 18.3.5 / 18.13.1 inputs of the NDF route, from each gold's cfg.py geometry (H_APEX, the frame span,
# the smaller plan dimension).  connection_strength_ratio 1.0: 18.13.3 asks for connections for the full member
# capacity; the sizer's knee / splice rule (D-T7, 1.2 Mp) meets it at the frame joints -- the other connections are
# the engineer's confirmation (stated in the report).
NDF_GEOMETRY = {
    EX1: dict(storeys=1, regular=True, height_mm=11500.0, span_mm=30000.0, width_mm=30000.0),
    "IN_Ex2_PEB_GradeA_warehouse_multispan_Bhiwandi": dict(storeys=1, regular=True, height_mm=15400.0,
                                                            span_mm=24000.0, width_mm=96000.0),
    "IN_Ex3_PEB_crane_shed_10t_Nagpur": dict(storeys=1, regular=True, height_mm=11200.0, span_mm=24000.0,
                                             width_mm=24000.0),
    "IN_Ex4_PEB_warehouse_SMRF_Zone4_NCR": dict(storeys=1, regular=True, height_mm=12000.0, span_mm=30000.0,
                                                width_mm=30000.0),
}
NDF_GEOMETRY[EX5] = NDF_GEOMETRY[EX1]
CONNECTION_STRENGTH_RATIO = 1.0
# the end connections of the catalogue members (bolt groups of the brace / strut / CHS-column ends): the sizer does
# not design bolt groups -- a failing one is listed as a re-detail item (demand / capacity in the report), not sized
# the bolted beam-end shear connections of any member (the longitudinal collectors carry 2.7 times the earthquake force
# on the NDF route) likewise -- each listed with its demand and capacity, none of them sized here
REDETAIL_WAIVERS = (r"^connection 'conn-[a-z_]+-(CHS|SHS|RHS|WPB|NPB|ISA|ISMB)[^']*' / ",
                    r"^connection '[^']*' / beam-end shear connection",
                    r"^connection '[^']*' / beam-end bolts ",
                    r"^connection '[^']*' / IS 800(:20\d\d)? (10|17) / (7|14)\.4 / (12|18): ")


def log(*a):
    print(*a, flush=True)


def gold_row(jobs_root, job):
    pub = os.path.join(jobs_root, job, "design", "calc_package.json")
    ton = json.load(open(pub))["peb"]["tonnage"]
    return {"kg_m2": LS.kgm2(ton["kg"], ton["plan_area_m2"], (ton.get("secondary_by_others") or {}).get("kg")),
            "area_m2": ton["plan_area_m2"]}


def plastic_brace(gold_brace, grade="E250 B0"):
    """18.8.2.5 (SCBF): the lightest section of the gold brace's family that is plastic in axial compression
    (india_is800_2026.section_class, axial only) with at least the gold's area and minor radius of gyration (so its
    resistance and slenderness are no worse); the gold brace when it is already plastic."""
    import re
    import india_is800 as I8
    import india_is800_2026 as R26
    import sections as S
    p0 = S.props(gold_brace)
    fam = re.match(r"[A-Z]+", gold_brace).group(0)
    best = None
    for name in S.list_is808(fam):
        try:
            p = S.props(name)
        except Exception:
            continue
        if p["A"] < p0["A"] - 1e-6 or min(p["rx"], p["ry"]) < min(p0["rx"], p0["ry"]) - 1e-6:
            continue
        fy = I8.material_for_section(p, grade).get("fy_MPa") or 250.0
        if R26.section_class(p, fy, axial_only=True, loading="axial", P_N=1.0).get("section_class") != "plastic":
            continue
        if best is None or p["A"] < best[0]:
            best = (p["A"], name)
    return best[1] if best else gold_brace


# The physical clear height of the SFRS column bases (IS 18168 9.3 fixed: 2.2 Ry Mpc / Hc; 9.4 pinned: 1.1 Ry Mpc / Hc),
# which the 2026 path needs declared for a subdivided column: the column height less the rafter depth above it
# (IN_Ex4 fixed: eave 10 500 - knee 600; IN_Ex2 fixed: eave 13 000 - knee 600; IN_Ex2 SCBF ridge-line columns on pinned
# bases: apex 15 400 - RAF_S 500)
BASE_HC_MM = {"IN_Ex4_PEB_warehouse_SMRF_Zone4_NCR": {"fixed": 9900.0},
              "IN_Ex2_PEB_GradeA_warehouse_multispan_Bhiwandi": {"fixed": 12400.0, "lateral_pinned": 14900.0}}


def run(job, route, a):
    base_job = EX1 if job == EX5 else job
    spec, spec_src, _notes = LS.job_spec(base_job, a.jobs_root)
    spec["widen_base_plates"] = True        # an 18.12.2 key that needs a wider plate: widened, reported as re-detail
    work = os.path.join(a.work, job)
    os.makedirs(work, exist_ok=True)
    geom = dict(NDF_GEOMETRY[job], connection_strength_ratio=CONNECTION_STRENGTH_RATIO)
    ov, patch, rules, waivers, note = A.route_2026(spec, route, geometry=geom)
    job_dir = os.path.join(a.jobs_root, base_job)
    kw = {}
    if job == EX5:
        job_dir = LS.solar_job(job_dir, spec, a.jobs_root, work)
        ov["SOLAR_PV"] = float(spec["solar"]["pv_kNm2"])
        kw["floor"] = True
        note += "; IN_Ex1 as built + %.2f kN/m2 PV, strengthening only" % float(spec["solar"]["pv_kNm2"])
    brace = None
    if route == "ductile" and "SMRF" in str(spec["seismic"].get("route") or "").upper() and spec.get("brace"):
        gold_brace = A.read_constants(os.path.join(job_dir, "cfg.py"), [spec["brace"]["const"]])[spec["brace"]["const"]]
        brace = plastic_brace(gold_brace)
        if brace != gold_brace:
            ov[spec["brace"]["const"]] = brace
            note += "; SCBF braces %s -> %s (18.8.2.5 plastic)" % (gold_brace, brace)
    if route == "ductile" and job in BASE_HC_MM:
        rules = dict(rules, _base_hc_mm=BASE_HC_MM[job])
        note += "; SFRS bases declare Hc %s mm (IS 18168 9.3 / 9.4)" % json.dumps(BASE_HC_MM[job])
    waivers = tuple(waivers) + REDETAIL_WAIVERS
    t0 = time.time()
    # catalogue members (braces, struts, CHS gravity columns): re-selected from a full run of the gold on this route,
    # then the plate groups are auto-sized; a second catalogue pass on the sizer's last run if one still fails
    pre = os.path.join(work, route + "_catalogue", "run")
    if os.path.isdir(pre):
        import shutil
        shutil.rmtree(pre)
    A.prepare_run_dir(job_dir, pre)
    x_gold = A.read_constants(os.path.join(job_dir, "cfg.py"), sorted(spec["members"]))
    A.full_run(pre, spec, x_gold, rules, extra_overrides=ov or None, cfg_patch=patch, waivers=waivers,
               log_fn=log, tag="%s/%s catalogue" % (job[:6], route))
    picks, cat_notes = A.reselect_catalogue(pre, os.path.join(pre, "cfg.py"), log_fn=log)
    ov.update(picks)
    res, start = None, None
    for rnd in range(2):
        res = A.autosize(job_dir, spec, rules, work, name=route, extra_overrides=ov or None, cfg_patch=patch,
                         waivers=waivers, max_full_runs=a.max_runs, start=start, **kw)
        if res.get("best") or rnd:
            break
        last = os.path.join(work, route, "run")
        more, n2 = A.reselect_catalogue(last, os.path.join(last, "cfg.py"), log_fn=log) \
            if os.path.exists(os.path.join(last, "design", "calc_package.json")) else ({}, [])
        if not more:
            break
        ov.update(more)
        cat_notes += n2
        start = ((res.get("history") or [{}])[-1].get("x")) or None
    best = res.get("best")
    row = {"job": job, "route": route, "note": note, "spec_source": spec_src, "cfg_patch": patch,
           "extra_overrides": ov, "elapsed_s": round(time.time() - t0, 1), "n_full_runs": res.get("n_full_runs"),
           "x_gold": res.get("x_gold"), "brace": brace, "catalogue": cat_notes,
           "history": [{k: h.get(k) for k in ("it", "passed", "total_kg", "governing", "n_blocking", "blocking")}
                       for h in res.get("history") or []]}
    if best:
        R = best["run"]
        area = R.get("plan_area_m2") or 1.0
        rj = json.load(open(os.path.join(work, route, "best", "result.json")))
        waived = R.get("waived") or []
        row.update(passed=True, kg_m2=LS.kgm2(R.get("tonnage_kg"), area, R.get("secondary_by_others_kg")),
                   members=best["x"], governing=R.get("governing"), top_checks=R.get("top_checks"),
                   redetail=[w for w in waived if any(re.search(p, w) for p in REDETAIL_WAIVERS)],
                   declarations=[w for w in waived if any(re.search(p, w) for p in A.DECLARATION_WAIVERS)],
                   edition_notes=[w for w in waived if any(re.search(p, w) for p in A.EDITION_2026_WAIVERS)],
                   anchors_raised=rj.get("anchors_raised"), strut_support_stiffeners=rj.get("strut_support_stiffeners"),
                   base_hc_declared=rj.get("base_hc_declared"),
                   cfg_values=(rj.get("cfg_values") or {}),
                   bases_widened=bases_widened(os.path.join(work, route, "best", "variant.json")),
                   concrete_raised=concrete_raised(os.path.join(work, route, "best", "calc_package.json")))
    else:
        last = (res.get("history") or [{}])[-1]
        row.update(passed=False, error="no passing design within %d full runs" % a.max_runs,
                   last_blocking=(last.get("blocking") or [])[:20], n_blocking=last.get("n_blocking"))
    return row


def bases_widened(variant_json):
    """{base slot: {side: mm}} of the base plates the sizer widened for an 18.12.2 shear key (re-detail), from the
    connection design of the best run (variant.json, applied by peb_autosize.patch_connections in the run)."""
    if not os.path.exists(variant_json):
        return {}
    conn = json.load(open(variant_json)).get("connections") or {}
    return {k: v["plan"] for k, v in conn.items() if isinstance(v, dict) and v.get("plan")}


def concrete_raised(calc_package):
    """{base id: [declared fck, required fck]} of the bases whose plate bearing took the engine's concrete grade rule
    (india_connections.base_plate_design_biaxial: the lowest IS 456 grade up to M50 at which the bearing passes)."""
    if not os.path.exists(calc_package):
        return {}
    pkg = json.load(open(calc_package))
    out = {}
    for c in ((pkg.get("capacity_design") or {}).get("section12") or {}).get("checks") or []:
        if c.get("fck_required_MPa"):
            out[str(c.get("member"))] = [c.get("fck_declared_MPa"), c["fck_required_MPa"]]
    return out


def markdown(summary):
    routes = ("2007", "ndf", "ductile")
    L = ["| Job | 2007 gold kg/m² | 2007 re-sized kg/m² | NDF kg/m² | OMF/SMF kg/m² | 2007 governing | NDF governing | "
         "OMF/SMF governing |", "|---|---|---|---|---|---|---|---|"]
    for job, s in sorted(summary["jobs"].items()):
        g = (s.get("gold") or {}).get("kg_m2", {}).get("total")
        cells = []
        govs = []
        for route in routes:
            r = s.get(route) or {}
            cells.append("%.2f" % r["kg_m2"]["total"] if r.get("passed") else ("no pass" if r else "-"))
            gv = r.get("governing")
            govs.append("%.3f %s %s" % (gv[0], gv[1], gv[2]) if gv else "-")
        L.append("| %s | %s | %s |" % (job[:6], "%.2f" % g if g else "-", " | ".join(cells + govs)))
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--jobs-root", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--job", action="append")
    ap.add_argument("--routes", default="ndf,ductile")
    ap.add_argument("--max-runs", type=int, default=8)
    a = ap.parse_args()
    jobs = a.job or sorted(NDF_GEOMETRY)
    os.makedirs(a.work, exist_ok=True)
    sp = os.path.join(a.work, "resize_2026.json")
    summary = json.load(open(sp)) if os.path.exists(sp) else {"jobs": {}}
    for job in jobs:
        s = summary["jobs"].setdefault(job, {})
        s["gold"] = gold_row(a.jobs_root, job)
        for route in a.routes.split(","):
            log("== %s / %s" % (job, route))
            try:
                s[route] = run(job, route, a)
            except Exception as ex:          # one job's failure does not stop the others
                import traceback
                s[route] = {"job": job, "route": route, "passed": False, "error": traceback.format_exc()[-3000:]}
            log("   -> %s" % ("%.2f kg/m2" % s[route]["kg_m2"]["total"] if s[route].get("passed")
                              else s[route].get("error", "")[-500:]))
            summary["finished"] = time.strftime("%Y-%m-%d %H:%M")
            json.dump(summary, open(sp, "w"), indent=1, default=str)
            open(os.path.join(a.work, "resize_2026.md"), "w", encoding="utf-8").write(markdown(summary))


if __name__ == "__main__":
    main()
