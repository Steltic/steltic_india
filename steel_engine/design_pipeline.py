"""
design_pipeline.py  --  India (IS/BIS) load combinations + per-member DEMAND envelope. NO capacities.

Load combinations and lateral story forces come from cfg['load_plan'], which the agent MUST fill
after LIVE RAG queries to IS 875 Parts 1–5 and IS 1893 Part 1:2016 (see india_loads.py).
This module does **not** embed ASCE 7-22 or permanent IS load formulas — retrieval is mandatory
every job, same pattern as design RAG for IS 800.

It writes the demand package (member_schedule.csv, member_demands.md, calc_package.json,
connection_demands.csv, design_report.md).

It does **NOT** compute any IS 800 member capacity or D/C — there is no coded capacity anywhere
in this repo. The design agent must query the IS 800 / IS 808 / IS 816 / IS 4000 RAG, derive each
governing limit-state equation itself, compute the capacity and D/C, cite the clause, and fill
them into calc_package.json.

Run:  python design_pipeline.py <building>
"""
import os, sys, math, csv, json
import openseespy.opensees as ops
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine"))
import engine3d as E
import sections as S
from design_post import run_case   # analysis/demand extraction only (no capacities)
import india_loads as IL

# ---------- build the combination set from RAG-backed load_plan (India) ----------
def combos(cfg):
    """Return LRFD/partial-factor cases from cfg['load_plan'] only.

    USA steltic hardcodes ASCE 7-22 §2.3 combos + elf()/wind_forces() here.
    steltic_india refuses that path: the agent retrieves IS 875 / IS 1893 / IS 800
    Table 4 factors LIVE and writes them into cfg['load_plan'].
    """
    return IL.cases_from_load_plan(cfg)




def _section12_component_stubs(role="brace"):
    """H5: IS 800 §12 gusset/bolt/weld D/C worksheet slots (structure only).

    Brace capacity-design *demand* is already written on the connection. These stubs
    give the agent empty slots so a RAG miss does not become invented sizes/capacities.
    found:false until the agent fills from IS 800 / IS 816 / IS 4000 retrieval.

    complete-gap wave1: slots list required_inputs and accept fill via
    india_is800.fill_connection_component_dc when RAG+cfg provide fy/Ag/demand + capacity.
    """
    try:
        import india_is800 as I8
        req = I8.CONN_COMPONENT_REQUIRED
    except Exception:
        req = {
            "gusset": ["demand_N", "capacity_N", "cited"],
            "bolts": ["demand_N", "capacity_N", "cited"],
            "welds": ["demand_N", "capacity_N", "cited"],
        }
    def _slot(component, note):
        return {
            "component": component,
            "limit_state": None,
            "cited": None,
            "capacity": {},
            "size": None,
            "DC": None,
            "found": False,
            "required_inputs": list(req.get(component, ["demand_N", "capacity_N", "cited"])),
            "note": note,
        }
    return {
        "status": "stubs",
        "cite": "IS 800:2007 §12 (seismic connections) / §10; IS 816 welds; IS 4000 HSFG",
        "policy": (
            "Fill from LIVE RAG only. Do not invent bolt grade/diameter, weld size, or "
            "gusset thickness when retrieval misses — leave found:false. "
            "When fy/Ag (or demand_N) and a RAG capacity_N are both available, use "
            "india_is800.fill_connection_component_dc to write D/C — still no invented capacities."
        ),
        "fill_helper": "india_is800.fill_connection_component_dc",
        "slots": [
            _slot("gusset",
                  "Gusset plate: thickness/Fy/Whitmore/block shear — RAG IS 800; found:false until sized."),
            _slot("bolts",
                  "Bolt group: n, diameter, grade, shear/bearing/slip — RAG IS 800 §10 / IS 4000; found:false until sized."),
            _slot("welds",
                  "Weld(s): size/length/electrode — RAG IS 816 / IS 800; found:false until sized."),
        ],
    }


def _section12_smf_worksheets():
    """complete-gap wave1: SMF SCWB + panel-zone worksheets (compute when data available)."""
    try:
        import india_is800 as I8
        return I8.section12_smf_worksheets_stub()
    except Exception as ex:
        return {
            "status": "stubs_error",
            "error": str(ex),
            "SCWB": {"found": False, "required_inputs": ["column_Mp", "beam_Mp"]},
            "panel_zone": {"found": False, "required_inputs": ["column geometry", "V_design"]},
        }


def _composite_chI_worksheet_stubs(cfg=None):
    """WP2.9: composite floors are IS 11384 (not in the corpus) -> india_is800.composite_is11384_worksheet_stubs."""
    import india_is800 as I8
    return I8.composite_is11384_worksheet_stubs(cfg)


# ---------- DEMAND envelope (analysis only; NO IS 800 capacities) ----------
def design(name, outdir=None):
    """Run India load_plan combinations through P-Delta and write the per-member DEMAND
    envelope + connection demands. NO capacities / D-C are computed -- the design agent derives
    every IS 800 check from the RAG and fills them into calc_package.json."""
    cfg = E.CFG[name]
    base = os.path.dirname(os.path.abspath(__file__))
    outdir = outdir or os.path.join(base, "buildings", name, "design")
    os.makedirs(outdir, exist_ok=True)
    if E._india_job(cfg):
        return design_india(name, cfg, outdir)
    cases = combos(cfg)
    try:
        from india_units import is_si, display_scale, demand_field_names
        _SI = is_si(cfg)
        _SC = display_scale(cfg)
        _FN = demand_field_names(cfg)
    except Exception:
        _SI = str(cfg.get("units") or "").upper().startswith("N-MM")
        _SC = {"si": _SI, "force_div": 1000.0 if _SI else 1.0, "moment_div": 1e6 if _SI else 12.0,
               "E_default": 200000.0 if _SI else 29000.0, "Fy_default": 250.0 if _SI else 50.0}
        _FN = None

    info0 = E.build(cfg, "PDelta")
    reg = {t: (kind, sec, n1, n2) for (t, kind, sec, n1, n2) in info0["ele"]}
    length = {t: math.dist(ops.nodeCoord(n1), ops.nodeCoord(n2)) for t, (k, s, n1, n2) in reg.items()}

    prop = {}
    def P(sec):
        if sec not in prop:
            try: prop[sec] = S.props(sec, SEC=E.SEC)
            except Exception: prop[sec] = None
        return prop[sec]

    # ---- DEMANDS from the SINGLE distributed static model (gravity-correct column axial / base
    #      reactions; one-way vs two-way girder moment per cfg["floor_system"]). Two-key DISK cache:
    #      gravity solved ONCE (size-invariant when the gravity path is determinate / pinned joints),
    #      seismic keyed on the LATERAL members' sections so it is reused while only gravity members
    #      change. Keyed by frozenset of corner nodes -> mapped onto the dynamic-model element tags. ----
    import static_model as SM
    brace_lines = set(); 
    for (t, kind, sec, n1, n2) in info0["ele"]:
        if kind == "brace":
            for nd in (n1, n2): brace_lines.add(((nd % 100000)//100, nd % 100))
    moment_lines = {((nd % 100000)//100, nd % 100) for nd in info0.get("moment_nodes", set())}
    lat_lines = brace_lines | moment_lines
    def _is_lat(t):
        k, sec, n1, n2 = reg[t]
        return True if k == "brace" else (((n1 % 100000)//100, n1 % 100) in lat_lines)
    sec_sig = repr(sorted(reg[t][1] for t in reg))                            # full schedule (indeterminate gravity)
    lat_sig = repr(sorted(reg[t][1] for t in reg if _is_lat(t)))             # lateral-system sections (seismic key)
    determinate = str((cfg.get("model") or {}).get("joints", "")).lower() == "pinned"
    senv, _kinds = SM.demand_envelope(cfg, cases, nseg=int(cfg.get("demand_nseg", 6)),
                                      floor_system=cfg.get("floor_system", "one-way"),
                                      determinate=determinate, sec_sig=sec_sig, lat_sig=lat_sig,
                                      cache_dir=outdir)
    env = {t: dict(comp=0.0, tens=0.0, Mz=0.0, My=0.0, V=0.0, combo="", Mz_end=0.0) for t in reg}
    score = {t: -1.0 for t in reg}
    for t in reg:
        se = senv.get(frozenset((reg[t][2], reg[t][3])))
        if se:
            # span-moment fix (2026-11-01): Mz / My = member moments (a column's span extreme included) for the
            # schedule and the member demands; Mz_end = the end-moment envelope for the splice / base demand
            env[t] = dict(comp=se["comp"], tens=se["tens"], Mz=_member_moment(se, "Mz"), My=_member_moment(se, "My"),
                          V=se["V"], combo=se["combo"], Mz_end=se["Mz"])
        score[t] = (max(env[t]["comp"], env[t]["tens"]) if reg[t][0] in ("col", "brace") else env[t]["Mz"])

    # ---- member_schedule.csv (every element: DEMANDS only; SI headers when N-mm) ----
    _mdiv = _SC["moment_div"]
    with open(os.path.join(outdir, "member_schedule.csv"), "w", newline="") as f:
        w = csv.writer(f)
        if _SI:
            w.writerow(["ele_tag", "member", "section", "length_mm", "P_comp_N", "P_tens_N",
                        "Mx_kNm", "My_kNm", "V_N", "governing_combo", "unit_system"])
            for t in sorted(reg):
                kind, sec, n1, n2 = reg[t]; e = env[t]
                w.writerow([t, kind, sec, round(length[t], 1), round(e["comp"], 1), round(e["tens"], 1),
                            round(e["Mz"]/_mdiv, 3), round(e["My"]/_mdiv, 3), round(e["V"], 1),
                            e["combo"], "N-mm"])
        else:
            w.writerow(["ele_tag", "member", "section", "length_in", "P_comp_kip", "P_tens_kip",
                        "Mx_kipft", "My_kipft", "V_kip", "governing_combo"])
            for t in sorted(reg):
                kind, sec, n1, n2 = reg[t]; e = env[t]
                w.writerow([t, kind, sec, round(length[t], 1), round(e["comp"], 1), round(e["tens"], 1),
                            round(e["Mz"]/12, 1), round(e["My"]/12, 1), round(e["V"], 1), e["combo"]])

    # ---- member_demands.md (summary by type; capacities are the AGENT's job) ----
    # group by (kind, section, ROLE), with the group demand = max of EVERY component over ALL members
    # in the group (not one max-moment representative) so axial-governed members are not understated,
    # and auto-tag a role so the report places members without the agent re-deriving it (P3).
    braced = E.is_braced(cfg); NFlev = len(cfg["heights"])
    brace_lines = set()
    for (t, kind, sec, n1, n2) in info0["ele"]:
        if kind == "brace":
            for nd in (n1, n2): brace_lines.add(((nd % 100000) // 100, nd % 100))
    # B3: a column is LATERAL if a brace OR a rigid (moment) beam frames into it; otherwise GRAVITY.
    # moment_nodes (from the build) carries the nodes a non-released beam connects to, so perimeter
    # moment-frame columns auto-tag lateral_col and interior gravity columns auto-tag gravity_col -- the
    # agent no longer has to relabel interiors by hand.
    moment_lines = {((nd % 100000) // 100, nd % 100) for nd in info0.get("moment_nodes", set())}
    lateral_lines = brace_lines | moment_lines
    link_tags = ebf_link_tags(cfg, info0)                     # H39: EBF shear links get their own role / group
    def _role(kind, n1, n2, t=None):
        if kind == "brace": return "brace"
        if kind == "beam" and t in link_tags: return "link"
        if kind == "beam":  return "roof" if (n1 // 100000) >= NFlev else "floor"
        ij = ((n1 % 100000) // 100, n1 % 100)                  # column line (i,j)
        return "lateral_col" if ij in lateral_lines else "gravity_col"
    role_of = {t: _role(reg[t][0], reg[t][2], reg[t][3], t) for t in reg}
    by = {}
    for t in reg:
        kind, sec, n1, n2 = reg[t]; by.setdefault((kind, sec, role_of[t]), []).append(t)
    genv = {}
    for key, tags in by.items():
        gg = dict(comp=0.0, tens=0.0, Mz=0.0, My=0.0, V=0.0, Mz_end=0.0)
        for t in tags:
            e = env[t]
            for kk in ("comp", "tens", "Mz", "My", "V", "Mz_end"): gg[kk] = max(gg[kk], e[kk])
        tg = max(tags, key=lambda t: score[t])
        gg["combo"] = env[tg]["combo"]; gg["L"] = max(length[t] for t in tags); genv[key] = gg
    with open(os.path.join(outdir, "member_demands.md"), "w") as f:
        f.write("# %s - member DEMAND envelope (IS 800 partial factors via load_plan, second-order P-Delta)\n\n" % name)
        f.write("Load combinations: %d (from cfg['load_plan'] after IS 875/1893 RAG; "
                "Omega0 [col]%s). Each run as a factored P-Delta case; demands enveloped per element.\n\n"
                % (len(cases), ", wind" if cfg.get("wind") else ""))
        f.write("> **Capacities and D/C are NOT computed here.** The framework provides demands only; "
                "the design agent derives each IS 800:2007 limit-state capacity (section classification, "
                "compression/tension/flexure/shear/interaction per IS 800) and IS 800 §12 seismic "
                "capacity-design checks from the RAG, computes D/C, cites the clause, and "
                "records them in calc_package.json.\n\n")
        if _SI:
            f.write("Unit system: **N-mm-sec** (display: P/V in N, Mx/My in kN·m). Stress checks use **MPa**.\n\n")
            f.write("| member type | section | n | governing combo | P_comp (N) | P_tens (N) | Mx (kN·m) | My (kN·m) | V (N) |\n")
        else:
            f.write("| member type | section | n | governing combo | P_comp | P_tens | Mx(k-ft) | My | V |\n")
        f.write("|---|---|---:|---|---:|---:|---:|---:|---:|\n")
        for key, tags in sorted(by.items()):
            kind, sec, role = key; g = genv[key]
            if _SI:
                f.write("| %s | %s | %d | %s | %.0f | %.0f | %.2f | %.2f | %.0f |\n"
                        % (role, sec, len(tags), g["combo"], g["comp"], g["tens"],
                           g["Mz"]/_mdiv, g["My"]/_mdiv, g["V"]))
            else:
                f.write("| %s | %s | %d | %s | %.0f | %.0f | %.0f | %.0f | %.0f |\n"
                        % (role, sec, len(tags), g["combo"], g["comp"], g["tens"], g["Mz"]/12, g["My"]/12, g["V"]))

    # ---- calc_package.json (DEMANDS only; agent adds limit_state / cited / capacity / DC) ----
    pkg = {"building": name, "code": "IS 800:2007 LSD",
           "unit_system": "N-mm" if _SI else "kip-in",
           "stress_unit": "MPa" if _SI else "ksi",
           "note": "Framework provides DEMANDS only. The agent must derive every capacity and D/C "
                   "from the IS 800 RAG and add 'limit_state', 'cited', 'capacity', and 'DC' to "
                   "each member and connection. India SI: forces N, moments N·mm (display kN·m), "
                   "stress MPa.", "members": [], "connections": []}
    _Edef = float(_SC.get("E_default", 200000.0 if _SI else 29000.0))
    _Fydef = float(_SC.get("Fy_default", 250.0 if _SI else 50.0))
    for key, tags in sorted(by.items()):
        kind, sec, role = key; g = genv[key]; L = g["L"]
        if _SI:
            inp = {"kind": kind, "role": role, "section": sec, "length_mm": round(L, 1)}
        else:
            inp = {"kind": kind, "role": role, "section": sec, "length_in": round(L, 1)}
        p = P(sec)
        if kind == "brace":
            inp.update(A=S.brace_area(sec), r=S.brace_r(sec))       # IS 808 / IS 1161 DB (never E.HSS)
        elif p:
            # the unbraced length is the physical element length; LTB restraint (LLT) is a declared input
            lb_key = "Lb_mm" if _SI else "Lb_in"
            inp.update(**{lb_key: round(L, 1)}, A=p["A"], Ix=p["Ix"], Iy=p["Iy"], J=p["J"], Zx=p["Zx"],
                       Zy=round(p["Zy"], 1), Sx=round(p["Sx"], 1), Sy=round(p["Sy"], 1),
                       rx=round(p["rx"], 3), ry=round(p["ry"], 3),
                       Aw=round(p["Aw"], 2) if p.get("Aw") else None,
                       ho=round(p["ho"], 2) if p.get("ho") else None,
                       rts=round(p["rts"], 3) if p.get("rts") else None)
        if _SI:
            inp.update(P_comp_N=round(g["comp"], 2), P_tens_N=round(g["tens"], 2),
                       Mz_Nmm=round(g["Mz"], 1), My_Nmm=round(g["My"], 1), V_N=round(g["V"], 2),
                       governing_combo=g["combo"])       # WP1.12: no *_kip aliases holding N / N-mm
        else:
            inp.update(P_comp_kip=round(g["comp"], 2), P_tens_kip=round(g["tens"], 2),
                       Mz_kipin=round(g["Mz"], 1), My_kipin=round(g["My"], 1), V_kip=round(g["V"], 2),
                       governing_combo=g["combo"])
        pkg["members"].append({"id": "%s-%s" % (role, sec), "inputs": inp,
                               "limit_state": None, "cited": None, "capacity": {}, "DC": None})
    # ---- connections[] : DEMANDS only (agent fills capacity/D-C from IS 800 RAG) ----
    for key, tags in sorted(by.items()):
        kind, sec, role = key; e = genv[key]
        if kind == "beam":
            ctype = "beam-to-column (shear; + moment if MF)"
            if _SI:
                dem = {"V_N": round(e["V"], 1), "M_kNm": round(e["Mz"]/_mdiv, 3)}
            else:
                dem = {"V_kip": round(e["V"], 1), "M_kipft": round(e["Mz"]/12, 1)}
            basis = "IS 800 / IS 816 / IS 4000 connections; MF detailing per IS 800 (agent/RAG)"
        elif kind == "brace":
            ctype = "brace-to-gusset"
            if _SI:
                dem = {"axial_N": round(max(e["comp"], e["tens"]), 1)}
            else:
                dem = {"axial_kip": round(max(e["comp"], e["tens"]), 1)}
            basis = "IS 800 / IS 816 / IS 4000 connection; seismic capacity design per IS 800 §12 + IS 1893 (agent/RAG)"
        else:
            ctype = "column splice / base plate"
            if _SI:      # the END-moment envelope: a column's span moment is no splice / base demand
                dem = {"P_N": round(e["comp"], 1), "M_kNm": round(e["Mz_end"]/_mdiv, 3)}
            else:
                dem = {"P_kip": round(e["comp"], 1), "M_kipft": round(e["Mz_end"]/12, 1)}
            basis = "IS 800 base plate / splice; foundation anchorage per applicable IS (agent/RAG)"
        entry = {"id": "conn-%s-%s" % (role, sec), "type": ctype, "section": sec,
                "demand": dem, "design_basis": basis,
                "limit_state": None, "cited": None, "capacity": {}, "DC": None}
        if kind == "brace":
            # H5: §12 worksheet stubs (gusset/bolt/weld) — CD demand already on dem when agent adds it
            entry["section12_worksheet"] = _section12_component_stubs("brace")
            entry["component_checks"] = {
                s["component"]: {
                    "limit_state": None, "cited": None, "capacity": {}, "DC": None,
                    "found": False, "note": s["note"],
                    "required_inputs": s.get("required_inputs"),
                }
                for s in entry["section12_worksheet"]["slots"]
            }
        elif kind == "col" or "base" in ctype.lower() or "column" in ctype.lower():
            # complete-gap wave1 / IN_Ex8: base-plate / weld component worksheets
            # wave4: pass cfg-supplied plate/anchor geometry + RAG formula inputs
            try:
                import india_is800 as I8
                _geom = (
                    (cfg.get("base_plate_geometry") if isinstance(cfg, dict) else None)
                    or (cfg.get("column_base_geometry") if isinstance(cfg, dict) else None)
                    or (cfg.get("splice_geometry") if isinstance(cfg, dict) else None)
                    or {}
                )
                _rag_base = {}
                if isinstance(cfg, dict):
                    _rm = cfg.get("connection_rag_capacities") or {}
                    if isinstance(_rm, dict):
                        _rag_base = (_rm.get("base") or _rm.get("col") or _rm.get("default") or {})
                bp = I8.base_plate_worksheet(
                    P_N=(dem.get("P_N") if isinstance(dem, dict) else None),
                    M_Nmm=((dem.get("M_kNm") or 0) * 1e6 if isinstance(dem, dict) and dem.get("M_kNm") else None),
                    cfg=cfg if isinstance(cfg, dict) else None,
                    geometry=_geom if isinstance(_geom, dict) else None,
                    capacity_bearing_N=(_rag_base.get("bearing", {}) or {}).get("capacity_N")
                        if isinstance(_rag_base.get("bearing"), dict)
                        else (_rag_base.get("bearing") if isinstance(_rag_base.get("bearing"), (int, float)) else None),
                    capacity_anchor_N=(_rag_base.get("anchors", {}) or {}).get("capacity_N")
                        if isinstance(_rag_base.get("anchors"), dict)
                        else (_rag_base.get("anchors") if isinstance(_rag_base.get("anchors"), (int, float)) else None),
                    bearing_stress_MPa=(
                        (_rag_base.get("bearing") or {}).get("bearing_stress_MPa")
                        if isinstance(_rag_base.get("bearing"), dict) else None
                    ),
                    bearing_factor=(
                        (_rag_base.get("bearing") or {}).get("bearing_factor")
                        if isinstance(_rag_base.get("bearing"), dict) else None
                    ),
                    capacity_one_anchor_N=(
                        (_rag_base.get("anchors") or {}).get("capacity_one_N")
                        if isinstance(_rag_base.get("anchors"), dict) else None
                    ),
                    cited=(_rag_base.get("cite") if isinstance(_rag_base, dict) else None),
                )
                # Optional splice/base Pn from same geometry + RAG
                try:
                    pn = I8.column_base_or_splice_Pn_capacity_N(
                        demand_P_N=(dem.get("P_N") if isinstance(dem, dict) else None),
                        cfg=cfg if isinstance(cfg, dict) else None,
                        geometry=_geom if isinstance(_geom, dict) else None,
                        capacity_bearing_N=(
                            (_rag_base.get("bearing") or {}).get("capacity_N")
                            if isinstance(_rag_base.get("bearing"), dict) else None
                        ),
                        capacity_anchor_N=(
                            (_rag_base.get("anchors") or {}).get("capacity_N")
                            if isinstance(_rag_base.get("anchors"), dict) else None
                        ),
                        bearing_stress_MPa=(
                            (_rag_base.get("bearing") or {}).get("bearing_stress_MPa")
                            if isinstance(_rag_base.get("bearing"), dict) else None
                        ),
                        bearing_factor=(
                            (_rag_base.get("bearing") or {}).get("bearing_factor")
                            if isinstance(_rag_base.get("bearing"), dict) else None
                        ),
                        capacity_one_anchor_N=(
                            (_rag_base.get("anchors") or {}).get("capacity_one_N")
                            if isinstance(_rag_base.get("anchors"), dict) else None
                        ),
                        cite=(_rag_base.get("cite") if isinstance(_rag_base, dict) else None),
                    )
                    entry["column_base_or_splice_Pn"] = pn
                except Exception as _pne:
                    entry["column_base_or_splice_Pn"] = {"found": False, "error": str(_pne)}
                entry["base_plate_worksheet"] = bp
                entry["component_checks"] = {
                    s["component"]: {
                        "limit_state": s.get("limit_state"), "cited": s.get("cited"),
                        "capacity": s.get("capacity") or {}, "DC": s.get("DC"),
                        "found": s.get("found"), "note": s.get("note"),
                        "required_inputs": s.get("required_inputs"),
                        "demand_N": s.get("demand_N"),
                    }
                    for s in bp.get("slots") or []
                }
            except Exception as _bpe:
                entry["base_plate_worksheet"] = {"status": "stubs_error", "error": str(_bpe)}
        # complete-gap wave2: apply LIVE RAG capacities when cfg supplies them
        _rag_map = (cfg.get("connection_rag_capacities") or {})
        _rag_for = None
        if isinstance(_rag_map, dict):
            _rag_for = (_rag_map.get(role) or _rag_map.get(kind)
                        or _rag_map.get("brace" if kind == "brace" else None)
                        or _rag_map.get("base" if kind == "col" else None)
                        or _rag_map.get("default"))
        if _rag_for:
            try:
                import india_is800 as _I8rag
                entry["rag_capacities"] = _rag_for
                entry = _I8rag.apply_rag_capacities_to_connection(entry, rag_capacities=_rag_for)
            except Exception as _rage:
                entry["rag_capacities_error"] = str(_rage)
        pkg["connections"].append(entry)
    # WP2.6: the ASCE diaphragm-force collector stub was removed.  India collectors / chords come
    # from the diaphragm load path (india_diaphragm.collector_demands, applied in design_india).
    _cp = os.path.join(outdir, "calc_package.json")
    try:                                            # never silently destroy the agent's filled package
        if os.path.exists(_cp):
            _old = json.load(open(_cp))
            _filled = any(m.get("limit_state") or m.get("DC") is not None for m in _old.get("members", [])) \
                   or any(c.get("DC") is not None or c.get("checks") for c in _old.get("connections", []))
            if _filled:
                import shutil as _sh; _sh.copy(_cp, _cp + ".filled.bak")
                print("[design] WARNING: existing calc_package.json had agent capacities -> backed up to "
                      "calc_package.json.filled.bak before overwriting with fresh demands. Do NOT re-run "
                      "design_and_report to make a report; re-render with report.build_report "
                      "(which preserves your capacities).")
    except Exception:
        pass
    # H6: seed India composite Ch.I worksheet stubs when composite is declared
    # so agents do not invent stud/camber designs (parallel to §12 stubs).
    try:
        _blob = (str(cfg.get("floor_system", "")).lower() + " "
                 + str(cfg.get("notes", "")).lower() + " "
                 + str(cfg.get("arch", "")).lower())
        if "composite" in _blob or cfg.get("composite"):
            import india_is800 as _I8c
            pkg["composite_design"] = {
                "status": "stubs",
                "chI_worksheet": _I8c.composite_is11384_worksheet_stubs(cfg),
                "note": (
                    "WP2.9: composite beams are IS 11384 (not in the corpus -> found:false). Record the scope "
                    "(bare-steel per IS 800 8.2 + construction stage, or delegated) -- see COMPOSITE_INDIA.md."
                ),
            }
    except Exception as _ce:
        pkg.setdefault("composite_design", {"status": "stubs_error", "error": str(_ce)})


    # complete-gap wave1: seed SMF SCWB / panel-zone worksheets when system is SMF/MRF
    try:
        _sys = (str(cfg.get("system", "")) + " " + str(cfg.get("arch", ""))).lower()
        if any(k in _sys for k in ("smf", "smrf", "moment frame", "mrf")):
            pkg.setdefault("capacity_design", {})
            if not isinstance(pkg["capacity_design"], dict):
                pkg["capacity_design"] = {}
            _ws = _section12_smf_worksheets()
            pkg["capacity_design"].setdefault("system", cfg.get("system") or cfg.get("arch") or "SMF")
            pkg["capacity_design"].setdefault("cite", "IS 800:2007 §12.11 Special Moment Frames")
            pkg["capacity_design"].setdefault("status", "worksheets_seeded")
            checks = pkg["capacity_design"].setdefault("checks", {})
            if "SCWB" not in checks or checks["SCWB"].get("found") is not True:
                checks["SCWB"] = _ws.get("SCWB") or {"found": False}
            if "panel_zone" not in checks or checks["panel_zone"].get("found") is not True:
                checks["panel_zone"] = _ws.get("panel_zone") or {"found": False}
            pkg["capacity_design"]["smf_worksheets"] = _ws
            pkg["capacity_design"].setdefault(
                "note",
                "SCWB/panel-zone worksheets seeded; call india_is800.scwb_ratio / "
                "panel_zone_check when member strengths / joint geometry available. "
                "found:false only when inputs missing — not an always-stub.",
            )
    except Exception as _s12e:
        pkg.setdefault("capacity_design", {"status": "smf_worksheet_error", "error": str(_s12e)})

    json.dump(pkg, open(_cp, "w"), indent=1)

    # ---- connection_demands.csv (demands + the limit-state checklist the agent sizes) ----
    with open(os.path.join(outdir, "connection_demands.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["connection", "member_tag", "type",
                    ("demand_N_or_kNm" if _SI else "demand_kip_or_kipft"), "note"])
        for t in sorted(reg):
            kind, sec, n1, n2 = reg[t]; e = env[t]
            if kind == "beam":
                if _SI:
                    dems = "V=%.1f N, M=%.3f kN·m" % (e["V"], e["Mz"]/_mdiv)
                else:
                    dems = "V=%.1f kip, M=%.1f kip-ft" % (e["V"], e["Mz"]/12)
                w.writerow(["beam-end @ %s/%s" % (n1, n2), t, "shear (+moment if MF)", dems,
                            "size per IS 800 / IS 816 / IS 4000 (agent derives bolt/weld/plate from RAG)"])
            elif kind == "brace":
                if _SI:
                    dems = "P=%.1f N" % max(e["comp"], e["tens"])
                else:
                    dems = "P=%.1f kip" % max(e["comp"], e["tens"])
                w.writerow(["brace @ %s/%s" % (n1, n2), t, "axial", dems,
                            "gusset/weld per IS 800 / IS 816 / IS 4000; seismic capacity-design per IS 800/1893 (agent)"])
        _l, _fd, _fl, _flr, _lat, _co = cases[1]; res, info = run_case(cfg, _fd, _fl, _flr, _lat); ops.reactions()
        for (i, j) in info["present"][0]:
            R = [ops.nodeReaction(E.ntag(i, j, 0), d) for d in (1, 2, 3, 4, 5, 6)]
            if _SI:
                dems = "P=%.1f N, Vx=%.1f, Vy=%.1f, M=%.3f kN·m" % (
                    R[2], R[0], R[1], max(abs(R[3]), abs(R[4]))/_mdiv)
            else:
                dems = "P=%.1f kip, Vx=%.1f, Vy=%.1f, M=%.1f kip-ft" % (
                    R[2], R[0], R[1], max(abs(R[3]), abs(R[4]))/12)
            w.writerow(["column base @ grid(%s,%s)" % (i, j), E.ntag(i, j, 0), "base plate/anchorage",
                        dems, "base plate/anchor rods per IS 800 (agent/RAG)"])

    # ---- optional opsvis figures ----
    figs = []
    try:
        import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
        import opsvis as opsv
        E.build(cfg, "Linear")
        opsv.plot_model(node_labels=0, element_labels=0); plt.savefig(os.path.join(outdir, "fig_model.png"), dpi=140); plt.close()
        _l, _fd, _fl, _flr, _lat, _co = cases[1]; run_case(cfg, _fd, _fl, _flr, _lat)
        opsv.plot_defo(sfac=30); plt.savefig(os.path.join(outdir, "fig_deformed.png"), dpi=140); plt.close()
        figs = ["fig_model.png", "fig_deformed.png"]
    except Exception as ex:
        with open(os.path.join(outdir, "figures_note.txt"), "w") as f:
            f.write("opsvis/matplotlib not available here; reviewer figures come from plot_model.py.\n(%s)\n" % ex)

    # ---- design_report.md ----
    with open(os.path.join(outdir, "design_report.md"), "w") as f:
        f.write("# %s - demand summary\n\n" % name)
        f.write("Archetype: %s; %d storeys; system %s; R=%s, Ie=%s.\n\n"
                % (cfg["arch"], len(cfg["heights"]), "CBF/dual" if cfg.get("braces") else "moment frame",
                   cfg["seis"]["R"], cfg["seis"]["Ie"]))
        f.write("- Load combinations run: **%d** (IS partial-factor combos from load_plan, P-Delta each).\n" % len(cases))
        f.write("- Members enveloped: **%d** elements.\n" % len(reg))
        f.write("- **Capacities / D-C: derived by the agent from the IS 800 RAG** (not computed by the framework).\n\n")
        f.write("Files: member_schedule.csv (per-element demands), member_demands.md (summary by type), "
                "connection_demands.csv (+ checklist), calc_package.json (demands; agent fills capacities).\n")
    print("[%s] %d combos, %d members -> DEMAND envelope written (capacities = agent/RAG)" % (name, len(cases), len(reg)))
    print("  output: %s" % outdir)
    return {"members": len(reg), "combos": len(cases), "outdir": outdir}   # B8: truthy -> pipeline.demands_written is True


# --- HR polish Wave D: re-export H6/H7 residual status ------------------------
try:
    from india_is800 import h6_h7_residual_status  # noqa: F401
except Exception:  # pragma: no cover
    def h6_h7_residual_status(cfg=None, pkg=None):
        return {"blocking": False, "status": "unavailable", "H6": {"found": False}, "H7": {"found": False}}



# =====================================================================================
# India design path (WP1.1-1.3, WP1.6-1.9, WP2.1, WP2.6/2.7 hooks).  Demands in N / N-mm;
# member capacities from HR-MEMBERS' india_is800.member_check_is800 (concurrent forces per
# combination); Section 12 from india_is800_s12.section12_checks; the COMPLETE decision is
# india_seismic_gates.design_status only.
# =====================================================================================
_ROLE_TO_I8 = {"col": "column", "beam": "beam", "brace": "brace"}


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items() if not callable(v) and not str(k).startswith("_rsa")}
    if isinstance(o, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (int, float, str, bool)) or o is None:
        return o
    try:
        import numpy as _np
        if isinstance(o, _np.ndarray):
            return o.tolist()
        if isinstance(o, _np.generic):
            return o.item()
    except Exception:
        pass
    return None


def cfg_snapshot(cfg):
    """JSON-serialisable cfg (callables dropped) for the app-side COMPLETE gate (agent.py)."""
    return _jsonable({k: v for k, v in cfg.items() if not callable(v) and k not in ("custom_build",)})


def _sha256(path):
    import hashlib
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except Exception:
        return None


def provenance_record(job_dir):
    """Hashes of the job's scripts + cfg (0.2: the package must match the shipped script)."""
    files = {}
    generated = {"model_opensees.py", "model_static.py", "cfg_snapshot.json"}     # written by the pipeline itself
    if job_dir and os.path.isdir(job_dir):
        for f in sorted(os.listdir(job_dir)):
            if (f.endswith(".py") or f in ("load_plan.json",)) and f not in generated:
                h = _sha256(os.path.join(job_dir, f))
                if h:
                    files[f] = h
    return {"files": files, "note": "sha256 of the job's cfg/fill scripts + load_plan.json at package time "
                                    "(engine-generated model files excluded)"}


_OVERRIDE_FIELDS = ("Kz", "Ky", "LLT_sag_mm", "LLT_hog_mm", "Lz_mm", "Ly_mm", "grade", "process",
                    "buckling_section", "c1", "tension_inputs", "angle_connection", "support_stiffeners",
                    "potential_plastic_hinge", "elongation_percent", "charpy_at_0c_J", "torsional_buckling",
                    "corrugated_web", "web_type", "web_profile", "lateral_compression_deformation_verified",
                    # IS 800:2026 Section 18 member inputs (contract/IS800_2026.md)
                    "lateral_support_capacity_N", "splice", "clear_height_mm", "tack_spacing_mm", "element_r_min_mm",
                    "tack_fastener", "bolts_in_middle_quarter", "rbs")


def _is_tube(sec):
    return str(sec or "").upper().startswith(("CHS", "NB"))


def member_override(cfg, t, kind, sec, role):
    """H19 (HR-E-15, CFS-A-16, CFS-D-11): cfg['member_overrides'] = {key: {Kz, Ky, LLT_sag_mm, LLT_hog_mm, Lz_mm,
    Ly_mm, grade, process}} with key 'e<tag>' (one element), '<role>:<SECTION>' (role = brace | roof | floor |
    lateral_col | gravity_col), '<kind>:<SECTION>' (kind = col | beam | brace, or column) or '<SECTION>'.  The
    more specific key wins field by field (tag > role:section > kind:section > section).  Returns (fields, keys)."""
    mo = cfg.get("member_overrides") or {}
    out, used = {}, []
    try:
        import peb_build as _PB
        pb = _PB.overrides(cfg, t) if _PB.active() else {}
    except Exception:
        pb = {}
    if pb:
        # PEB (2026-10, D-T1): restraint-derived LLT / Ly / Lz / buckling section of a stepped tapered-member element
        out.update({f: pb[f] for f in _OVERRIDE_FIELDS if pb.get(f) is not None})
        used.append("peb_build (D-T1 restraints, cfg['flange_braces'])")
    if not isinstance(mo, dict) or not mo:
        return out, used
    keys = [str(sec), "%s:%s" % (_ROLE_TO_I8.get(kind, kind), sec), "%s:%s" % (kind, sec), "%s:%s" % (role, sec),
            "e%d" % t]
    from_mo = set()
    for k in keys:
        v = mo.get(k)
        if isinstance(v, dict):
            out.update({f: v[f] for f in _OVERRIDE_FIELDS if v.get(f) is not None})
            from_mo |= {f for f in ("LLT_sag_mm", "LLT_hog_mm") if v.get(f) is not None}
            used.append(k)
    if kind in ("col", "column") and from_mo and out.get("LLT_sag_mm") is not None and \
            out.get("LLT_hog_mm") is not None and abs(float(out["LLT_sag_mm"]) - float(out["LLT_hog_mm"])) > 1e-6:
        # review finding 12 (2026-11-06): for a column 'sagging' / 'hogging' is the sign of the element's end moment
        # (static_model.member_records), not a physical flange, so two lengths cannot be mapped to the flanges
        raise ValueError(
            "cfg['member_overrides'] %s gives column e%d (%s) LLT_sag_mm = %g and LLT_hog_mm = %g. For a column the "
            "sagging / hogging sign is the sign of the element's end moment, not a flange, so the engine cannot tell "
            "which flange each length restrains. Declare one length for both (the larger restraint spacing of the two "
            "flanges)." % (used, t, sec, float(out["LLT_sag_mm"]), float(out["LLT_hog_mm"])))
    return out, used


def _member_input_record(cfg, t, kind, sec, n1, n2, length, role):
    # H19 (HR-B-05, HR-E-14): grade / process lookup.  Braces keep cfg['brace_grade'] unless grade_by_section names
    # 'brace:<SEC>'; other kinds: grade_by_section '<role>:<SEC>' or '<SEC>'.  CHS / NB tubes of any kind take
    # cfg['tube_grade'] / cfg['tube_process'] (IS 1161), falling back to brace_grade / brace_process.
    gbs = cfg.get("grade_by_section") or {}
    tube = _is_tube(sec)
    if tube:
        grade = cfg.get("tube_grade") or cfg.get("brace_grade") or (None if kind == "brace" else cfg.get("steel_grade"))
        process = cfg.get("tube_process") or cfg.get("brace_process")
    elif kind == "brace":
        grade, process = cfg.get("brace_grade"), cfg.get("brace_process")
    else:
        grade, process = cfg.get("steel_grade"), None
    gv = gbs.get("brace:%s" % sec) if kind == "brace" else (gbs.get("%s:%s" % (role, sec)) or gbs.get(sec))
    if isinstance(gv, dict):
        grade = gv.get("grade") or grade
        process = gv.get("process") or process
    elif gv:
        grade = gv                                     # per-section IS 2062 grade (e.g. E350 columns)
    ov, used = member_override(cfg, t, kind, sec, role)
    grade = ov.get("grade") or grade
    process = ov.get("process") or process
    m = {"id": "e%d" % t, "tag": t, "section": sec, "grade": grade, "role": _ROLE_TO_I8.get(kind, kind),
         "role_group": role, "L_mm": length, "node_i": n1, "node_j": n2}
    if kind == "brace" or tube or process:
        m["process"] = process
    K = cfg.get("K_factors") or {}
    kk = K.get(role) or K.get(kind) or {}
    if kk:
        m["Kz"], m["Ky"] = kk.get("Kz"), kk.get("Ky")
    if kind == "beam":
        for key in ("LLT_sag_mm", "LLT_hog_mm"):        # a number, or {role: mm} per member group
            v = cfg.get(key)
            m[key] = (v.get(role) if isinstance(v, dict) else v)
    # H19: per-member overrides for every kind, including columns (girt / fly-brace restraint -> column LTB length)
    for f in ("Kz", "Ky", "LLT_sag_mm", "LLT_hog_mm", "Lz_mm", "Ly_mm", "c1"):
        if ov.get(f) is not None:
            m[f] = float(ov[f])
    if ov.get("buckling_section"):
        m["buckling_section"] = str(ov["buckling_section"])
    if used:
        m["overrides"] = used
    if kind == "col":
        m["sway"] = bool(cfg.get("sway_frame"))
        if m["sway"] and role == "gravity_col":
            # IS 800 Table 18 note: "For members with sway buckling mode, the equivalent uniform moment factor
            # Cmy = Cmz = 0.9".  cfg['sway_frame'] marks a job with moment lines; a gravity column (no moment beam and
            # no brace on its line, pinned into the frame, its ends held by the lateral system -- a gable wind column
            # under the end rafter held by the roof bracing) has no sway buckling mode of its own, so under a span load
            # it takes the Table 18 uniform-loading row (span-moment fix, 2026-11-01).  Scope: the span-load path
            # only -- its end-moment-only checks (Table 4, IS 1893 7.11.2) keep 'sway' as before (an owner ruling)
            m["sway_span_load"] = False
    try:
        import truss_design as _TD
    except ImportError:
        _TD = None
    if _TD is not None and _TD.is_truss_role(role):
        # MSME (2026-10): angle truss members -- end connection geometry (6.3.3 / 6.3.4 / 6.4.1 inputs), single-angle
        # end condition (7.5.1.2); webs / knee braces are axial-only (truss elements), chords are continuous members
        ac, ti, trec = _TD.member_inputs(cfg, role, sec, length)
        if ti is not None:
            m["tension_inputs"] = ti
        if ac is not None:
            m["angle_connection"] = ac
        m["truss_connection"] = trec
        if kind == "truss" and _TD.is_angle_section(sec):
            m["axial_only"] = True                  # a non-angle truss member: the general member check (review 2026-11)
        if _TD.is_chord_role(role):
            m["truss_chord"] = True
    for key in ("tension_inputs", "angle_connection", "support_stiffeners",
                "potential_plastic_hinge", "elongation_percent", "charpy_at_0c_J", "torsional_buckling",
                "corrugated_web", "web_type", "web_profile", "lateral_compression_deformation_verified",
                "lateral_support_capacity_N", "splice", "clear_height_mm", "tack_spacing_mm", "element_r_min_mm",
                "tack_fastener", "bolts_in_middle_quarter", "rbs"):
        if key in ov:
            m[key] = ov[key]
    return m


def _member_moment(e, q):
    """Member-check moment envelope of one element: the end-moment envelope e[q] ('Mz' / 'My') or a column's in-span
    extreme e[q + '_span'], whichever is larger -- for the member schedule and the member inputs only; connection,
    splice and base demands keep the end-moment envelope e[q] (span-moment fix, 2026-11-01)."""
    return max(float(e.get(q) or 0.0), float(e.get(q + "_span") or 0.0))


def none_splice_open_row(sec, reg, upper):
    """SECT review (2026-11-07): a column splice declared 'none' means the column is continuous over its length -- it
    holds for a column that starts at the base and is the same section all the way down.  A piece of this section
    (upper: its element tags above the base; reg: tag -> (kind, section, node_i, node_j)) that sits on another section,
    or on no column, has a splice at that change, which must be designed.  Returns the open row (ok None, a plain
    reason) or None."""
    step = []
    for t in upper:
        bel = [tb for tb in reg if reg[tb][0] == "col" and reg[tb][3] == reg[t][2]]
        if not bel or any(reg[tb][1] != sec for tb in bel):
            step.append((t, sorted({reg[tb][1] for tb in bel})))
    if not step:
        return None
    t0, lows = min(step, key=lambda s_: int(reg[s_[0]][2]) // 100000)
    return {"name": "declared 'none' at a section change on %s, level %d -- splice not designed"
                    % (" / ".join(lows) if lows else "no column", int(reg[t0][2]) // 100000),
            "ok": None, "value": None, "limit": None, "dc": None,
            "clause": "IS 800:2007 12.5.2 / 10; IS 18168:2023 7.5",
            "reason": "the splice of %s is declared 'none' (column continuous), but %d piece(s) of this column sit on %s "
                      "(the lowest at level %d): the splice at that section change is not designed -- declare it in "
                      "cfg['connections']['column_splice']"
                      % (sec, len(step), " / ".join(lows) if lows else "no column below", int(reg[t0][2]) // 100000)}


def member_check_records(recs):
    """The combinations a member check sees: EVERY combination of the member, in the order of the records (engine
    checks fix A, 2026-11).

    Until 2026-11 the member checks saw a ranked subset (the top 3 by |N|, |Mmaj|, |Mmin| and |V|, the 3 most
    compressive and the span-load combinations).  The ranking ignored the SIGN of the moment, and the sign decides
    which flange is in compression and so which LTB length applies (LLT_sag_mm: the flange held by the purlins or the
    deck; LLT_hog_mm: the flange held by the fly braces; india_is800.member_check_is800 checks each sign of each
    combination with its own length).  On IN_Ex2 the canopy root was checked for 1.5DL+1.5LL at -235 kN-m hogging
    while 1.2DL+1.2LL+1.2WM0 at -285 kN-m hogging was dropped (the |Mmaj| slots went to three sagging uplift cases):
    1.000 reported, 1.211 with every combination (review PEB_REVIEW.md A).  The same ranking could drop the
    combination whose coincident N changes the Table 2 web class (fix B) or whose free span moment of the other sign
    governs.  Every combination is kept instead: the per-combination check is arithmetic (about 3 s of an 80 s run on
    IN_Ex19, 1,308 elements x 141 combinations), so no subset has to be proved complete.  The order is the order of
    the records (the combination order of the run), so ties resolve the same way on every run."""
    return dict(recs)


def _top_records(recs, k=None):
    """Kept for older callers: the member-check records are every combination now (member_check_records)."""
    return member_check_records(recs)


def table3_gravity_input(member, records):
    """Review 2026-11 (MSME): the IS 800 Table 3 row needs to know whether the member is in compression in ANY
    combination without wind or earthquake -- over ALL its records, not the top-ranked subset the member check
    receives (_top_records keeps the largest |N|, |M|, |V|; a gravity combination can drop out, which put the IN_Ex7
    crane columns on row (iii)).  Adds t3_gravity_compression_N / t3_gravity_combo to a copy of the member record."""
    import india_is800 as I8
    best = (0.0, None)
    for lab, r in (records or {}).items():
        try:
            P = -float(r[0])
        except (TypeError, ValueError, IndexError):
            continue
        if P > I8.P_COMP_TOL_N and not I8.is_lateral_combo(lab) and P > best[0]:
            best = (P, lab)
    m = dict(member)
    m["t3_gravity_compression_N"], m["t3_gravity_combo"] = best
    return m


def member_checks_is800(cfg, elem):
    """Call HR-MEMBERS' member_check_is800 (guarded).  elem = {member, kind, records}."""
    try:
        import india_is800 as I8
        f = I8.member_check_is800
    except (ImportError, AttributeError) as ex:
        return {"found": False, "ok": None, "dc": None,
                "reason": "india_is800.member_check_is800 unavailable (HR-MEMBERS integration pending): %s" % ex}
    import static_model as SM
    cf = SM.combo_forces_for_member_check(member_check_records(elem["records"]), elem["kind"])
    try:
        return f(table3_gravity_input(elem["member"], elem["records"]), cf, cfg=cfg)
    except Exception as ex:
        return {"found": False, "ok": None, "dc": None, "reason": "member_check_is800 failed: %s" % ex}


def peb_station_checks(cfg, mem, kind, recs, res_el, stations):
    """PEB (2026-10, owner ruling D-T1): a stepped element of a web-tapered member is also checked at its two ends
    (stations) with the EXACT local section there and the end forces of each combination (the end moment taken as
    uniform over the check, Cm = 1.0; LTB length = the restraint spacing, buckling over the member with the
    member's governing section).  The element result returned is the governing of {element (mid-depth section,
    span moments), station i, station j}; the three are listed under 'stations'."""
    import static_model as SM
    import india_is800 as I8
    cf = SM.combo_forces_for_member_check(member_check_records(recs), kind)
    mem = table3_gravity_input(mem, recs)
    out = [("element (mid-depth section)", mem["section"], res_el)]
    for end, sec_e in (("i", stations[0]), ("j", stations[1])):
        cfe = []
        for c in cf:
            m_ = c.get("Mz_%s_Nmm" % end) or 0.0
            my_ = c.get("My_%s_Nmm" % end) or 0.0
            # the station carries its END forces only: the span moment of either axis (and a span load's free
            # moment) belongs to the element check above (span-moment fix, 2026-11-01: My_mid / *_free cleared too)
            cfe.append(dict(c, Mz_i_Nmm=m_, Mz_j_Nmm=m_, My_i_Nmm=my_, My_j_Nmm=my_, Mz_mid_Nmm=None,
                            My_mid_Nmm=None, Mz_free_Nmm=None, My_free_Nmm=None, Mz_mid_hog_Nmm=None))
        m2 = dict(mem, section=sec_e, id="%s@%s" % (mem.get("id"), end))
        try:
            r_ = I8.member_check_is800(m2, cfe, cfg=cfg)
        except Exception as ex:
            r_ = {"found": False, "ok": None, "dc": None, "reason": "station check failed: %s" % ex}
        out.append(("station %s (%s)" % (end, sec_e), sec_e, r_))
    gov = None
    for nm, sec_e, r_ in out:
        d_ = r_.get("dc")
        if d_ is None:
            gov = (nm, sec_e, r_)
            break
        if gov is None or d_ > (gov[2].get("dc") or -1):
            gov = (nm, sec_e, r_)
    res = dict(gov[2])
    res["stations"] = [{"where": nm, "section": sec_e, "dc": r_.get("dc"), "governing_check": r_.get("governing_check"),
                        "governing_combo": r_.get("governing_combo"), "interaction_dc": r_.get("interaction_dc")}
                       for nm, sec_e, r_ in out]
    # engine checks 2 (IN_Ex21's bottom chord): the station with the largest strength ratio, which need not be the
    # one that governs the element's D/C (a Table 3 ratio can govern there) -- element_strength reads it
    sw = None
    for nm, sec_e, r_ in out:
        s_ = r_.get("interaction_dc")
        if r_.get("found") and isinstance(s_, (int, float)) and (sw is None or s_ > sw["interaction_dc"] + 1e-12):
            sw = {"where": nm, "section": sec_e, "interaction_dc": float(s_),
                  "interaction_governing_combo": r_.get("interaction_governing_combo"),
                  "interaction_cite": r_.get("interaction_cite"), "clause": r_.get("clause"),
                  "axial_only": r_.get("axial_only")}
    if sw is not None:
        res["strength_worst"] = sw
    res["station_governs"] = gov[0]
    res["flags"] = list(res.get("flags") or []) + ["PEB station checks (D-T1): governing %s" % gov[0]]
    return res


def _check_rows(res):
    """member_check_is800 result -> {value, limit, dc, ok, clause, cite, source} check records."""
    rows = []
    src = "india_is800.member_check_is800"
    gov_t3 = str(res.get("governing_check") or "").startswith("IS 800 Table 3")
    if res.get("found") and res.get("dc") is not None:
        # RR-BUG-5: the 9.3 row carries the interaction value and its combination; the Table 3 row its own
        dci = res.get("interaction_dc", res["dc"])
        gci = res.get("interaction_governing_combo", res.get("governing_combo"))
        what = ("IS 800 axial resistance (6 tension / 7 compression, pin-ended member)" if res.get("axial_only")
                else "IS 800 9.3 interaction / member resistance")          # MSME (2026-10): truss webs
        if res.get("is800_edition") == "2026":
            what = "IS 800:2026 member resistance (13–16)"
        rows.append({"name": "%s (%scombination %s)"
                             % (what, "" if gov_t3 else "governing ", gci), "value": float(dci), "limit": 1.0,
                     "dc": float(dci), "ok": bool(dci <= 1.0), "clause": res.get("clause"),
                     "cite": res.get("interaction_cite") or res.get("cite") or res.get("clause"), "source": src,
                     "governing": not gov_t3, "combo": gci})
    else:
        rows.append({"name": "IS 800 member check", "value": None, "limit": None, "dc": None, "ok": None,
                     "found": False, "clause": res.get("clause") or "IS 800:2007 7-9", "cite": res.get("reason"), "source": src})
    t3 = res.get("table3_slenderness")
    if isinstance(t3, dict):
        gc3 = t3.get("governing_combo")
        rows.append({"name": "IS 800 Table 3 slenderness KL/r%s%s" % (
                         " (combination %s)" % gc3 if gc3 else "", " -- governing" if gov_t3 else ""),
                     "value": t3.get("value"), "limit": t3.get("limit"),
                     "dc": t3.get("dc"), "ok": t3.get("ok"), "clause": t3.get("clause"), "cite": t3.get("cite"),
                     "source": src, "governing": gov_t3, "combo": gc3})
    return rows


def group_table3_row(rows, tags, elem_results, t_gov):
    """Review 2026-11 (MSME): the Table 3 line of a member GROUP shows the element with the largest Table 3 ratio,
    with its own row and ratio -- not the Table 3 record of the element that governs the group's overall D/C (the
    IN_Ex21 bottom chord printed row (iii) 0.56 from its 9.3-governing element while the elements near the knees,
    with gravity compression, sit on row (i) at 0.78).  The group D/C is unchanged (each element's Table 3 ratio is
    already in its own D/C)."""
    best = None
    for t in tags:
        t3 = (elem_results.get(t) or {}).get("table3_slenderness")
        if isinstance(t3, dict) and isinstance(t3.get("dc"), (int, float)):
            if best is None or t3["dc"] > best[1]["dc"] + 1e-12:
                best = (t, t3)
    if best is None or best[0] == t_gov:
        return rows
    t, t3 = best
    out = [r for r in rows if not str(r.get("name") or "").startswith("IS 800 Table 3")]
    gc3 = t3.get("governing_combo")
    out.append({"name": "IS 800 Table 3 slenderness KL/r (element e%s%s; the largest in the group)"
                        % (t, (", combination %s" % gc3) if gc3 else ""),
                "value": t3.get("value"), "limit": t3.get("limit"), "dc": t3.get("dc"), "ok": t3.get("ok"),
                "clause": t3.get("clause"), "cite": t3.get("cite"), "source": "india_is800.member_check_is800",
                "governing": False, "combo": gc3, "element": t})
    return out


STRENGTH_ROW = ("IS 800 9.3 interaction / member resistance", "IS 800 axial resistance", "IS 800:2026 member resistance")


def element_strength(res):
    """Engine checks 2 (the IN_Ex21 bottom chord): the largest IS 800 strength ratio of one element result -- the 9.3
    interaction / member resistance, 7 / 6 axial for a pin-ended member, the value _check_rows puts on the strength row
    -- over its PEB stations when it has them.  {dc, combo, clause, cite, axial_only, where}; None when the element is
    not evaluated.  The Table 3 slenderness ratio is not strength."""
    r_ = res or {}
    if not r_.get("found") or r_.get("dc") is None:
        return None
    sw = r_.get("strength_worst")
    if isinstance(sw, dict) and isinstance(sw.get("interaction_dc"), (int, float)):
        return {"dc": float(sw["interaction_dc"]), "combo": sw.get("interaction_governing_combo"),
                "clause": sw.get("clause"), "cite": sw.get("interaction_cite") or sw.get("clause"),
                "axial_only": sw.get("axial_only"), "where": sw.get("where")}
    d = r_.get("interaction_dc", r_.get("dc"))
    if not isinstance(d, (int, float)):
        return None
    return {"dc": float(d), "combo": r_.get("interaction_governing_combo", r_.get("governing_combo")),
            "clause": r_.get("clause"), "cite": r_.get("interaction_cite") or r_.get("cite") or r_.get("clause"),
            "axial_only": r_.get("axial_only"), "where": r_.get("station_governs")}


def group_worst_elements(tags, elem_results):
    """Engine checks 2: a member group's worst strength element and its worst Table 3 element, each with its own
    combination, ratio and clause -- {'strength_worst': {...} or None, 'table3_worst': {...} or None}.  The group D/C
    is the larger of the two ratios (each element's D/C is the larger of its own)."""
    st = t3 = None
    for t in tags:
        r_ = elem_results.get(t) or {}
        s = element_strength(r_)
        if s is not None and (st is None or s["dc"] > st["dc"] + 1e-12):
            st = dict(s, element=t)
        x = r_.get("table3_slenderness")
        if isinstance(x, dict) and isinstance(x.get("dc"), (int, float)) and (t3 is None or x["dc"] > t3["dc"] + 1e-12):
            t3 = {"element": t, "dc": x["dc"], "value": x.get("value"), "limit": x.get("limit"),
                  "combo": x.get("governing_combo"), "clause": x.get("clause"), "cite": x.get("cite")}
    rec = lambda d: None if d is None else {
        "element": "e%s" % d["element"], "dc": round(float(d["dc"]), 4), "combination": d.get("combo"),
        "clause": d.get("clause"), "cite": d.get("cite"),
        **({"where": d["where"]} if d.get("where") else {}),
        **({"value": d.get("value"), "limit": d.get("limit")} if "limit" in d else {})}
    return {"strength_worst": rec(st), "table3_worst": rec(t3), "_strength": st}


def group_strength_row(rows, worst):
    """Engine checks 2 (IN_Ex21: the bottom chord's strength line was the strength ratio of e44, the element whose
    Table 3 ratio governs the group, well below the chord elements that carry the wind-uplift compression): the
    strength line of a member GROUP shows the element (and PEB station) with the largest strength ratio, with its own
    combination and clause.  Kept when the governing element's line is already the largest; the group D/C is
    unchanged (it is the larger of the group's worst strength and worst Table 3 ratios)."""
    st = (worst or {}).get("_strength")
    i = next((k for k, r in enumerate(rows) if str(r.get("name") or "").startswith(STRENGTH_ROW)), None)
    if st is None or i is None or not isinstance(rows[i].get("dc"), (int, float)) or \
            rows[i]["dc"] >= st["dc"] - 1e-12:
        return rows
    what = ("IS 800 axial resistance (6 tension / 7 compression, pin-ended member)" if st.get("axial_only")
            else "IS 800 9.3 interaction / member resistance")
    if str(st.get("clause") or "").startswith("IS 800:2026"):
        what = "IS 800:2026 member resistance (13–16)"
    at = st.get("where")
    at = (", %s" % at) if at and str(at).startswith("station") else ""
    out = list(rows)
    out[i] = {"name": "%s (element e%s%s, combination %s; the largest in the group)" % (what, st["element"], at,
                                                                                       st.get("combo")),
              "value": st["dc"], "limit": 1.0, "dc": st["dc"], "ok": bool(st["dc"] <= 1.0), "clause": st.get("clause"),
              "cite": st.get("cite"), "source": "india_is800.member_check_is800", "governing": False,
              "combo": st.get("combo"), "element": st["element"]}
    return out


def group_check_rows(res, tags, elem_results, t_gov):
    """The check lines of a member GROUP whose D/C is governed by element t_gov (result res): the strength line from
    the group's worst strength element (group_strength_row), the Table 3 line from its worst Table 3 element
    (group_table3_row).  Returns (rows, group_worst_elements record)."""
    rows = group_table3_row(_check_rows(res), tags, elem_results, t_gov)
    wst = group_worst_elements(tags, elem_results)
    return group_strength_row(rows, wst), wst


def braced_bay_beams(reg):
    """Horizontal members spanning a bay that contains a diagonal at that level."""
    bays = set()
    for t, (kind, sec, n1, n2) in reg.items():
        if kind == "brace":
            l1 = ((n1 % 100000) // 100, n1 % 100); l2 = ((n2 % 100000) // 100, n2 % 100)
            for k in (n1 // 100000, n2 // 100000):
                bays.add((frozenset((l1, l2)), k))
    out = set()
    for t, (kind, sec, n1, n2) in reg.items():
        if kind != "beam":
            continue
        l1 = ((n1 % 100000) // 100, n1 % 100); l2 = ((n2 % 100000) // 100, n2 % 100)
        if (frozenset((l1, l2)), n1 // 100000) in bays:
            out.add(t)
    return out


def sfrs_beam_tags(reg, info0):
    """Beams in braced bays or with moment connections to the lateral system."""
    out = braced_bay_beams(reg)
    rel = info0.get("beam_rel") or {}
    col_nodes = {n for kind, _, n1, n2 in reg.values() if kind == "col" for n in (n1, n2)}
    for t, (kind, sec, n1, n2) in reg.items():
        if kind != "beam" or t in out:
            continue
        if rel.get(t) and rel[t][0] == "none" and n1 in info0.get("moment_nodes", set()) and n2 in info0.get("moment_nodes", set()):
            out.add(t)
        elif rel.get(t) and rel[t][0] in ("I", "J"):
            # one end pinned, the other rigid (e.g. the corner bay of a perimeter moment frame whose corner column
            # belongs to the orthogonal frame): a moment-frame beam at its rigid end only (WP6-fix)
            rigid = n2 if rel[t][0] == "I" else n1
            # the rigid end must be at a COLUMN node: a girder made of two elements continuous over a hanging mid
            # node (no column) is a gravity member, not a moment-frame beam (WP6-fix, IN_Ex12 gym 17 m girder)
            if rigid in info0.get("moment_nodes", set()) and rigid in col_nodes:
                out.add(t)
    return out


def capacity_check_entry(c):
    """pkg['capacity_design']['checks'] entry of one Section 12 row.  Review R2-1: a row not judged for want of an
    earthquake record says why (reason), and under no_seismic carries not_applicable -- the design status does not
    count it as open (india_seismic_gates._screen_findings)."""
    out = {"value": c.get("value"), "limit": c.get("limit"), "dc": c.get("dc"), "ok": c.get("ok"), "pass": c.get("ok"),
           "clause": c.get("clause"), "cite": c.get("cite"), "found": c.get("ok") is not None}
    if c.get("sense"):
        out["sense"] = c["sense"]
    if c.get("ok") is None and "not_applicable" in c:
        if c.get("reason"):
            out["reason"] = c["reason"]
        if c.get("not_applicable"):
            out["not_applicable"] = True
    return out


def section12_model_data(cfg, reg, length, role_of, env, per_case_tags, cases, info0, run=None):
    """model_data for india_is800_s12.section12_checks (see its module docstring): members with the declared
    connection / base geometry (india_connection_design), per-combination forces tagged by family, joints, bases,
    brace lines, and (EBF, WP6) the links declared by the custom_build (info['links']) with their analysis shear."""
    import static_model as SM
    import india_connection_design as CD
    members, forces = [], {}
    fam, tagof, kindof = {}, {}, {}
    for c in cases:
        m = getattr(c, "meta", {}) or {}
        tg = m.get("tags") or []
        tagof[c[0]] = tg
        kindof[c[0]] = m.get("kind")
        fam[c[0]] = ("12.2.3" if ("is800_12_2_3" in tg or "is18168_5_5" in tg) else
                     ("service" if m.get("service") else "table4"))
    sfrs_beams = per_case_tags.get("lateral_beams") or set()
    braced_beams = braced_bay_beams(reg)
    floor_elevations = E.zlevels(cfg)[1:]
    NF = len(cfg["heights"])
    _peb_span = lambda t: None
    try:
        import peb_build as _PB
        if _PB.active():
            col_nodes = {nd for t_, (k_, s_, a_, b_) in reg.items() if k_ == "col" for nd in (a_, b_)}
            _PB.set_column_nodes(col_nodes)

            def _peb_span(t):
                if not _PB.element(t) or _PB.member_of(t)["kind"] != "rafter":
                    return None
                L_sup = _PB.support_span(t)
                fs_ = _PB.chain_frame_span(t)
                sf_ = fs_[1] if fs_ else 1.0
                ln_ = (_PB.snapshot()["rafter_lines"] or {}).get((_PB.member_of(t)["plane"], _PB.member_of(t)["line"]))
                import roof_geometry as _RG
                pl_ = [p_ for p_ in _RG.planes(cfg) if p_["idx"] == _PB.member_of(t)["plane"]][0]
                trib_ = _RG.rafter_trib_mm(pl_, ops.nodeCoord(reg[t][2])[pl_["oax"]])
                # column depths at the two supports (face sections, D-T7)
                dd = 0.0
                for nd in (ln_ or {}).get("nodes") or []:
                    pass
                cols_ = [tc for tc in reg if reg[tc][0] == "col"]
                a_el = 0.5 * sum(_PB.element(t)["pos_mm"])
                sup = sorted(set([ln_["lo"], ln_["hi"]] + [a for a, nd in zip(ln_["a_mm"], ln_["nodes"]) if nd in col_nodes]))
                for p0, p1 in zip(sup, sup[1:]):
                    if p0 - 1e-6 <= a_el <= p1 + 1e-6:
                        for a_s in (p0, p1):
                            nd = [nd for a, nd in zip(ln_["a_mm"], ln_["nodes"]) if abs(a - a_s) < 1.0]
                            if nd:
                                ds_ = [S.props(_PB.face_section(tc, nd[0]) or reg[tc][1])["d"] for tc in cols_
                                       if reg[tc][3] == nd[0]]
                                dd += 0.5 * max(ds_ or [0.0])
                        break
                return L_sup, sf_, dd, trib_
    except ImportError:
        _PB = None
    for t, (kind, sec, n1, n2) in reg.items():
        mid = "e%d" % t
        rec = _member_input_record(cfg, t, kind, sec, n1, n2, length[t], role_of[t])
        rec["sfrs"] = role_of[t] in ("brace", "lateral_col") or (kind == "beam" and t in sfrs_beams)
        if kind == "beam":
            rec["release_major"] = ((info0.get("beam_rel") or {}).get(t) or ("none", "none"))[0]   # none | I | J | both
            rec["braced_bay"] = t in braced_beams
        rec["level"] = n1 // 100000 if kind != "col" else n2 // 100000
        rec["roof"] = (kind == "beam" and n1 // 100000 >= NF)
        if kind == "brace":
            sp = CD.spec_for(cfg, "brace_end", sec, "brace") or {}
            if sp.get("An_mm2"):
                rec["An_mm2"] = float(sp["An_mm2"])
        if kind == "col":
            ls = cfg.get("column_lateral_support_both_flanges")
            if ls is not None:
                rec["lateral_support_both_flanges"] = bool(ls)
        if kind == "col":
            cr_ = (info0.get("col_rel") or {}).get(t)
            if cr_:
                rec["release_end"] = cr_               # PEB (2026-10): pinned column end(s), both axes
        if kind == "beam" and _peb_span(t):
            # PEB (2026-10): a rafter piece of a stepped chain -- the 12.10.2.4 / 12.11.2.2 clear span is the rafter
            # between its column supports less the column depths at the faces (D-T7), and the 1.2DL + 0.5LL simple-
            # span shear is the roof strip on that span (frame spacing x the support span)
            try:
                L_sup, sf_, dfaces, trib_ = _peb_span(t)
                rec["L_clear_mm"] = L_sup * sf_ - dfaces
                import roof_geometry as _RG
                pls_ = _RG.planes(cfg)
                D_, _L0, Lr_, S_ = _RG.plane_pressures(cfg, pls_[0]) if pls_ else (float(cfg.get("D_roof") or 0), 0, 0, 0)
                w_ = (1.2 * D_ + 0.5 * max(Lr_, S_)) * trib_ / 1000.0 + 1.2 * S.props(sec)["A"] * 7.85e-5
                rec["V_gravity_N"] = w_ * L_sup / 2.0
                rec["V_gravity_cite"] = ("1.2DL + 0.5LL simple-span end shear of the rafter between its column supports "
                                         "(%.0f mm plan, trib %.0f mm) (12.10.2.4 / 12.11.2.2)" % (L_sup, trib_))
                rec["peb_rafter"] = True
            except Exception:
                pass
        elif kind == "beam":
            try:
                c1, c2 = ops.nodeCoord(n1), ops.nodeCoord(n2)
                d_ = "X" if abs(c2[0] - c1[0]) >= abs(c2[1] - c1[1]) else "Y"
                dcol = max((S.props(reg[tc][1])["d"] for tc in reg if reg[tc][0] == "col" and reg[tc][3] in (n1, n2)),
                           default=0.0)
                rec["L_clear_mm"] = length[t] - dcol
                bdict = {"k": n1 // 100000, "L": length[t], "dir": d_, "_A": S.props(sec)["A"],
                         "etag": t, "sec": sec}                  # O2: self_weight_in_nodal_loads by tag / section
                # H13 (HR-C-03/HR-D-08): the beam's grid position + level footprint give the actual tributary
                # (edge girder: half bay; beam parallel to the deck span: its secondary strip when declared)
                n_lo = min(n1, n2)
                ij = ((n_lo % 100000) // 100, n_lo % 100)
                pk = (info0.get("present") or {}).get(n1 // 100000)
                if pk and ij in pk:
                    bdict.update(i=ij[0], j=ij[1], present_k=pk)
                rec["V_gravity_N"] = SM.one_way_gravity(cfg, bdict, 1.2, 0.5, 0.5)[1]
                rec["V_gravity_cite"] = "1.2DL + 0.5LL simple-span end shear (12.11.2.2)"
            except Exception:
                pass
        try:
            c1, c2 = ops.nodeCoord(n1), ops.nodeCoord(n2)
            dx, dy, dz = c2[0] - c1[0], c2[1] - c1[1], c2[2] - c1[2]
            Lh = math.hypot(dx, dy); L3 = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
            if kind in ("brace", "beam"):
                rec["frame_dir"] = "X" if abs(dx) >= abs(dy) else "Y"
                # Skew and vertical members need a declared frame assignment before a
                # direction-specific detailing rule can be applied.
                rec["section18_frame_dir"] = (rec["frame_dir"] if Lh > 0 and
                    min(abs(dx), abs(dy)) <= 1e-6*Lh else None)
            if kind == "brace":
                rec["cos_h"] = Lh / L3
                # brace line = (frame direction, grid line perpendicular coordinate)
                rec["line"] = "%s@%.0f" % (rec["frame_dir"], c1[1] if rec["frame_dir"] == "X" else c1[0])
            if kind == "col":
                rec["major_axis_plane"] = (info0.get("col_dir") or {}).get(t)
                # Internal mesh tags (for example at a crane bracket) do not
                # encode the floor number. Use the physical storey for continuity.
                lo, hi = sorted((c1[2], c2[2]))
                middle = (lo + hi)/2
                crosses_floor = any(lo + 1e-6 < z < hi - 1e-6 for z in floor_elevations[:-1])
                rec["section18_storey"] = (None if crosses_floor else
                    1 + sum(z < middle for z in floor_elevations[:-1]))
        except Exception:
            pass
        members.append(rec)
        recs = per_case_tags["records"].get(t) or {}
        fl = SM.combo_forces_for_member_check(recs, kind)
        for f in fl:
            f["family"] = fam.get(f["combo"], "table4")
            f["tags"] = tagof.get(f["combo"], [])
            # D-T11 (Section 12 gates, 2026-11-06): the gates are judged in the earthquake combinations only
            f["lateral_kind"] = kindof.get(f["combo"])
            if kindof.get(f["combo"]) == "EQ" and f["family"] == "table4" and "P_LAT_N" in f:
                f["P_EL_N"] = f["P_LAT_N"]        # EL share of the IS 800 Table 4 EQ combination (IS 18168 12.3.2.2)
        if kind == "brace":
            # signed static EQ cases for the 12.7.2.3 / 12.8.2.4 tension-share test (RSA forces are unsigned)
            ts = SM.combo_forces_for_member_check((per_case_tags.get("ts_records") or {}).get(t) or {}, kind)
            for f in ts:
                f["family"] = "tension_share"
            fl += ts
        forces[mid] = fl
    md = {"members": members, "forces": forces,
          # review R2-1: a job with no earthquake family -- its gates and Ca rows are not applicable (not open)
          "no_seismic": bool(cfg.get("no_seismic")),
          "combos_12_2_3_present": any("is800_12_2_3" in v for v in tagof.values()),
          "combos_is18168_5_5_present": any("is18168_5_5" in v for v in tagof.values())}
    # declared connections / bases (india_connection_design)
    conns, bases = [], []
    for m in members:
        if m["role"] == "brace":
            c = CD.brace_end_connection(cfg, m)
            if c:
                conns.append(c)
        if m["role"] == "column" and (m["node_i"] // 100000) == 0:
            lc = CD.base_load_cases(per_case_tags["records"].get(m["tag"]) or {})
            b = CD.base_entry(cfg, m, lc)
            if b:
                segment = _PB.element(m["tag"]) if _PB else None
                if segment and (segment["n1"], segment["n2"]) == (m["node_i"], m["node_j"]):
                    parent = _PB.subdivided_member_id(segment)
                    if parent:
                        b["analysis_column_segment_of"] = parent
                bases.append(b)
    md["connections"], md["bases"] = conns, bases
    # brace lines: the +/- Table 4 DL+EL combination in the line's direction (torsion variant a)
    lines = {}
    for m in members:
        if m["role"] == "brace" and m.get("line"):
            lines.setdefault(m["line"], []).append(m["id"])
    bl = []
    ts_labels = per_case_tags.get("ts_labels") or {}
    for ln, ids in lines.items():
        d = ln[0]
        combos = {sg: lab for sg, lab in (ts_labels.get(d) or {}).items()}
        bl.append({"id": ln, "braces": ids, "combos": combos})
    md["brace_lines"] = bl
    # EBF links (IS 18168:2023 11 / 12.3): declared by the custom_build as info['links'] (WP6)
    md["links"] = ebf_links_model_data(cfg, info0, reg, members, forces, run)
    return md


def section12_cfg(cfg):
    """The cfg that india_is800_s12.section12_checks (and the other Section 12 helpers) receive from design_india."""
    import india_seismic_gates as G
    s12_cfg = dict(cfg.get("section12_inputs") or {}, zone=G.zone_of(cfg), I=G.importance_of(cfg),
                   height_m=G.building_height_m(cfg), brace_config=cfg.get("brace_config"),
                   apply_is18168=cfg.get("apply_is18168"), eor_weld_exception=cfg.get("eor_weld_exception"),
                   is18168_table2=cfg.get("is18168_table2"))
    s12_cfg.update({k: cfg[k] for k in ("occupancy", "scwb_pu_basis", "beam_lateral_bracing", "is800_edition",
                                        "system_x", "system_y", "imf_as_smrf") if k in cfg})
    if cfg.get("ndf") and not s12_cfg.get("ndf"):   # 18.3.5 / 18.13 declaration at the top level (fix 2026-12)
        s12_cfg["ndf"] = cfg["ndf"]
    if cfg.get("truss_connections"):        # MSME (2026-10): the knee checks (12.10.2.1 / 12.10.2.4) read the specs
        s12_cfg["truss_connections"] = cfg["truss_connections"]
    if cfg.get("peb_rules"):                                        # PEB-LEVERS: base_shear_key switch (base_checks)
        s12_cfg["peb_rules"] = cfg["peb_rules"]
    return s12_cfg


def column_line(n1, n2, grid_lines=None):
    """MSME (2026-10): a column's grid line (i, j) from its end that lies on the grid (info['present']).  A column
    piece that starts at an off-grid node -- the upper piece of a gable post, from the truss bottom-chord node to the
    top chord -- is read from its other end.  Before, the off-grid node decoded to a line that is not a column line
    (a truss-node line, which is also a moment line), so the post's upper piece was taken as a frame column.
    Without grid information the first node is used, as before."""
    ln1 = ((n1 % 100000) // 100, n1 % 100)
    if not grid_lines or ln1 in grid_lines:
        return ln1
    ln2 = ((n2 % 100000) // 100, n2 % 100)
    return ln2 if ln2 in grid_lines else ln1


I8_GAMMA_M0 = 1.10                      # IS 800 Table 5 gamma_m0 (the knee records' gross-yield fallback)


def I8_fy(p, grade="E250"):
    """fy of a rolled section by its thickness band (IS 2062), for the column Mp the D-T10 note compares with."""
    import india_is800 as _I8
    t = max(float(p.get("tf") or 0.0), float(p.get("tw") or 0.0))
    return float(_I8.is2062_properties(grade, t).get("fy_MPa") or _I8.fy_is2062("E250", t))   # finding 6


def _truss_knee_records(cfg, info0, reg, length, elem_results):
    """MSME (2026-10): the knee records declared by the custom_build (info['truss_knees'] = [{id, heel_node,
    knee_node, chord_node, brace_tag, truss, span_mm, trib_mm}]) with the node coordinates, the knee brace's design
    strength N_d = min(Pd, Td) from its member check, and the 1.2DL + 0.5LL end reaction of the truss (roof dead load
    incl. collateral and PV, roof imposed load, over the truss tributary width and span, + half the truss self-weight)."""
    import roof_geometry as RG
    import static_model as SM
    pls = RG.planes(cfg) if RG.has_planes(cfg) else []
    D_, _L0, Lr_, S_ = RG.plane_pressures(cfg, pls[0]) if pls else (float(cfg.get("D_roof") or 0.0), 0.0,
                                                                     float(cfg.get("Lr") or 0.0), 0.0)
    D_ += E.roof_nonpermanent_kNm2(cfg)
    tinfo = info0.get("truss") or {}
    out = []
    for k_ in info0.get("truss_knees") or []:
        r = dict(k_)
        r["coords"] = {n: tuple(ops.nodeCoord(n)) for n in (k_["heel_node"], k_["knee_node"], k_["chord_node"])}
        t = k_["brace_tag"]
        r["brace_section"] = reg[t][1]
        r["brace_role"] = "truss_%s" % (tinfo.get(t) or {}).get("group", "knee_brace")
        res_t = elem_results.get(t) or {}
        caps = res_t.get("capacities") or {}
        # Steltic design ruling D-T10 -- owner ruling 2026-11-01 (1.2 x what the knee brace can deliver); lead reading
        # 2026-11-01: N_del = Ag fy CHARACTERISTIC, per IS 800 12.7.3.1(a), max over tension and compression (the
        # characteristic buckling strength Pd gamma_m0 <= Ag fy, so Ag fy governs); the design values Tdg / Tdn / Tdb
        # are kept for the brace-yields-first ductility-order check (both sides design values)
        Pd = (caps.get("compression") or {}).get("Pd_N")
        ls = (caps.get("tension") or {}).get("limit_states") or {}
        fy_ = res_t.get("fy_MPa") or (res_t.get("material") or {}).get("fy_MPa")
        A_ = E.Ipack(r["brace_section"])[0]
        Tdg = ((ls.get("6.2 yield") or {}).get("T_N")
               or (A_ * float(fy_) / I8_GAMMA_M0 if fy_ else None))
        Ty = A_ * float(fy_) if fy_ else (Tdg * I8_GAMMA_M0 if Tdg else None)
        Pc = Pd * I8_GAMMA_M0 if Pd else None
        r["Pd_N"], r["Pd_char_N"], r["Ty_N"], r["Tdg_N"] = Pd, Pc, Ty, Tdg
        r["Tdn_N"] = (ls.get("6.3.3 rupture") or ls.get("6.3.1 rupture") or {}).get("T_N")
        r["Tdb_N"] = (ls.get("6.4 block shear") or {}).get("T_N")
        vals = [v for v in (Pc, Ty) if v]
        r["member_capacity"] = max(vals) if vals else None
        r["N_del_basis"] = ("N_del = max(Ag fy %s, Pd gamma_m0 %s) characteristic (D-T10, IS 800 12.7.3.1(a) basis)"
                            % ("-" if Ty is None else "%.1f kN" % (Ty / 1e3),
                               "-" if Pc is None else "%.1f kN" % (Pc / 1e3)))
        # re-check 2: the members at the knee-brace node on the bottom chord (the vertical and the chord)
        cn_ = k_["chord_node"]
        at_cn = [tt for tt, v in reg.items() if cn_ in (v[2], v[3])]
        vt = [tt for tt in at_cn if (tinfo.get(tt) or {}).get("group") == "vertical"]
        ch = [tt for tt in at_cn if (tinfo.get(tt) or {}).get("group") == "bottom_chord"]
        r["vertical_section"] = reg[vt[0]][1] if vt else None
        r["chord_section"] = reg[ch[0]][1] if ch else None
        # the column at the knee (the piece from the knee station up to the heel) and its plastic moment Zp fy
        kn_ = k_["knee_node"]
        col_t = [tt for tt, v in reg.items() if v[0] == "col" and kn_ in (v[2], v[3])]
        up = [tt for tt in col_t if reg[tt][2] == kn_] or col_t
        if up:
            csec = reg[up[0]][1]
            r["column_section"] = csec
            try:
                pc_ = S.props(csec)
                r["column_Mp_Nmm"] = float(pc_["Zx"]) * float(I8_fy(pc_))
            except Exception:
                r["column_Mp_Nmm"] = None
        sw = sum(SM.STEEL_UNIT_WEIGHT_N_PER_MM3 * E.Ipack(reg[tt][1])[0] * length[tt] for tt, v in tinfo.items()
                 if v.get("truss") == k_.get("truss") and tt in reg)
        span, trib = float(k_.get("span_mm") or 0.0), float(k_.get("trib_mm") or 0.0)
        r["V_gravity_N"] = (1.2 * D_ + 0.5 * max(Lr_, S_)) * trib / 1000.0 * span / 2.0 + 1.2 * sw / 2.0
        r["V_gravity_basis"] = ("1.2DL + 0.5LL end reaction: (1.2 x %.3f + 0.5 x %.3f) kN/m2 x %.0f mm x %.0f mm / 2 + "
                                "1.2 x half the truss self-weight %.1f kN" % (D_, max(Lr_, S_), trib, span, sw / 2e3))
        out.append(r)
    return out


def ebf_link_tags(cfg, info0):
    """Element tags of the EBF shear links declared by the custom_build (info['links']) or cfg['ebf_links'] (H39)."""
    out = set()
    for ln in ((info0 or {}).get("links") or (cfg or {}).get("ebf_links") or []):
        try:
            out.add(int(ln["tag"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def ebf_links_model_data(cfg, info0, reg, members, forces, run=None):
    """model_data['links'] for india_is800_s12.ebf_link_checks from the links the custom_build declared:
    info['links'] = [{tag, e_mm, bay_L_mm, brace_tags, column_tags, beam_tags, end_stiffeners,
    intermediate_stiffener_spacing_mm, braced_both_flanges, connected_to_column, continuous_link_beam, dir, storey}].
    Vu_N / Pu_N = the largest link shear / axial force over the IS 800 Table 4 earthquake combinations (12.3.2.1:
    'based on the analysis required by IS 1893'); the link rotation is (L/e) x the inelastic storey drift, the
    inelastic drift being R x the elastic drift under the design lateral force (IS 1893 7.11.2 wording) at that
    storey in the link's direction (the largest edge drift, 7.11.1.1)."""
    import india_seismic_gates as G
    decl = (info0 or {}).get("links") or cfg.get("ebf_links") or []
    if not decl:
        return []
    by_tag = {m["tag"]: m for m in members}
    R = None
    try:
        R = float(G.declared_R(cfg) or 0.0) or None
    except Exception:
        R = None
    dr = (run or {}).get("drift") or {}
    out = []
    for ln in decl:
        t = int(ln["tag"])
        m = by_tag.get(t)
        if not m:
            continue
        fl = [f for f in forces.get(m["id"], []) if f.get("family") == "table4" and f.get("P_EL_N") is not None]
        Vu = max((abs(f.get("Vy_N") or 0.0) for f in fl), default=None)
        Pu = max((abs(f.get("P_N") or 0.0) for f in fl), default=0.0)
        rec = {"id": "link-%s" % m["id"], "member_id": m["id"], "tag": t, "section": m["section"], "grade": m.get("grade"),
               "e_mm": ln.get("e_mm"), "bay_L_mm": ln.get("bay_L_mm"), "Vu_N": Vu, "Pu_N": Pu,
               "Vu_basis": "max |V| over the IS 800 Table 4 EQ combinations (RSA scaled per 7.7.3.1)",
               "brace_ids": ["e%d" % x for x in (ln.get("brace_tags") or [])],
               "column_ids": ["e%d" % x for x in (ln.get("column_tags") or [])],
               "beam_ids": ["e%d" % x for x in (ln.get("beam_tags") or [])],
               "end_stiffeners": ln.get("end_stiffeners"),
               "intermediate_stiffener_spacing_mm": ln.get("intermediate_stiffener_spacing_mm"),
               "braced_both_flanges": ln.get("braced_both_flanges"),
               "connected_to_column": ln.get("connected_to_column"),
               "continuous_link_beam": ln.get("continuous_link_beam"), "doubler": ln.get("doubler"),
               "dir": ln.get("dir"), "storey": ln.get("storey")}
        d, k = ln.get("dir"), ln.get("storey")
        if ln.get("rotation_rad") is not None:
            rec["rotation_rad"] = ln["rotation_rad"]
        elif R and d in dr and k and 1 <= int(k) <= len(dr[d]["drift"]):
            el = float(dr[d]["drift"][int(k) - 1])
            rec["drift_ratio_inelastic"] = R * el
            rec["drift_basis"] = ("R x elastic storey drift under the design lateral force (IS 1893 7.11.2; edge drift "
                                  "with 7.8.2 eccentricity, 7.11.1.1): %.1f x %.5f" % (R, el))
        out.append(rec)
    return out


def _combo_record(c):
    """calc_package['load_combinations'] row of one analysed combination (source record + lateral meta)."""
    meta = getattr(c, "meta", {}) or {}
    return _jsonable(dict(meta.get("source") or {"label": c[0]}, lateral_kind=meta.get("kind"),
                          direction=meta.get("direction"), sign=meta.get("sign"),
                          fE=meta.get("fLat") if meta.get("kind") == "EQ" else None))


def design_india(name, cfg, outdir):
    """India demand + check package (N-mm)."""
    import static_model as SM
    import india_loads as IL
    import india_seismic_gates as G
    import india_connections as C_
    from india_units import display_scale
    _SC = display_scale(cfg)
    _mdiv = _SC["moment_div"]
    job_dir = os.path.dirname(os.path.abspath(outdir))
    from is800_edition import apply_job_edition
    apply_job_edition(cfg, job_dir)
    cases = combos(cfg)
    run = E.india_run_cached(cfg, name)
    # X01: IS 1893 Table 5(ii) (Amd 2) flexible-diaphragm 3-D dynamic analysis, in addition to the rigid case
    import india_flexible_diaphragm as FD
    flex_on, flex_why = FD.trigger(cfg, run.get("irregularity") or {})
    flex, flex_err, flex_note = None, None, None
    _has_rsa = lambda cs: any((getattr(c, "meta", {}) or {}).get("rsa") for c in cs)
    if flex_on and not _has_rsa(cases):
        # Table 5(ii) asks for a three-dimensional DYNAMIC analysis: the rigid case becomes RSA as well
        cfg["analyses"] = list(cfg.get("analyses") or []) + ["RSA"]
        E._INDIA_RUN_CACHE.pop(E._model_key(cfg), None)
        run = E.india_run_cached(cfg, name)
        cases = combos(cfg)
        flex_note = ("IS 1893 Table 5(ii): three-dimensional dynamic analysis -> RSA adopted for the rigid case too "
                     "(cfg['analyses'] += ['RSA'])")
    # review 2026-11 (MSME): the IS 800 Table 3 row choice reads each combination's own record (wind / earthquake
    # terms), not its label text -- member-wind labels such as WMX+ (IN_Ex6) carry no 'W_' / 'WL'
    import india_is800 as _I8r
    _I8r.register_combinations(cases)
    rsa_el = None
    if _has_rsa(cases):
        rsa = run.get("rsa") or E.rsa_analysis(cfg)
        run["rsa"] = rsa
        rsa_el = rsa["elements"]
    if flex_on:
        if rsa_el is None:
            flex_err = "no RSA combinations to envelope (EQ story forces missing?)"
        else:
            try:
                flex = FD.rsa_flexible(cfg)
            except FD.FlexibleDiaphragmError as ex:
                flex_err = str(ex)
            except Exception as ex:
                flex_err = "flexible-diaphragm run failed: %s: %s" % (type(ex).__name__, ex)
    fs_ = "two-way" if "two" in str(cfg.get("floor_system", "one-way")).lower() else "one-way"
    nseg = int(cfg.get("demand_nseg", 6))
    per_case, kinds, sinfo = SM.solve_cases_si(cfg, cases, nseg, fs_, rsa=rsa_el)
    flex_env, per_flex = None, None
    if flex is not None:
        try:
            _eqc = [c for c in cases if (getattr(c, "meta", {}) or {}).get("rsa")]
            per_flex, _kf, _if = SM.solve_cases_si(cfg, _eqc, nseg, fs_, rsa=flex["elements"])
        except Exception as ex:
            flex, flex_err = None, "flexible-run combinations failed: %s: %s" % (type(ex).__name__, ex)
    # WP2.6: collector / chord axial from the diaphragm load path (rigid diaphragm gives beams P = 0)
    coll_added, coll_error = {}, None
    amp1223 = str(cfg.get("collector_basis") or "").lower() in ("is800_12_2_3", "12.2.3")
    try:
        import india_diaphragm as DIA
        _i = E.build(cfg, "PDelta")
        _reg = {t: (kind, sec, n1, n2) for (t, kind, sec, n1, n2) in _i["ele"]}
        # GOLD-COLL: the EQ combinations enveloped with the X01 flexible-deck run take the X01 beam axial forces as
        # their flexible case; their rigid half carries the rigid-diaphragm collectors (DIA.X01_COLLECTOR_NOTE)
        coll_added = DIA.add_to_records(per_case, cases, _reg, cfg, amplify_12_2_3=amp1223,
                                        x01_labels=[lab for lab in (per_flex or {}) if not lab.startswith("_")])
    except Exception as ex:
        coll_error = "%s: %s" % (type(ex).__name__, ex)
    if per_flex is not None:
        # X01 Table 5(ii) worst effect: rigid run (with its collector / chord forces) vs flexible run, per combination
        per_rigid_eq = {lab: dict(per_case[lab]) for lab in per_flex if lab in per_case}
        n_f, n_r = FD.merge_records(per_case, per_flex)
        flex_env = {"per_flex": per_flex, "per_rigid": per_rigid_eq, "n_flexible_governs": n_f, "n_records": n_r,
                    "n_cases": len(per_flex)}
    env = SM.envelope_from_records(per_case, kinds, cases)

    info0 = E.build(cfg, "PDelta")
    reg = {t: (kind, sec, n1, n2) for (t, kind, sec, n1, n2) in info0["ele"]}
    length = {t: math.dist(ops.nodeCoord(n1), ops.nodeCoord(n2)) for t, (k, s_, n1, n2) in reg.items()}
    NFlev = len(cfg["heights"])
    brace_lines = set()
    for (t, kind, sec, n1, n2) in info0["ele"]:
        if kind == "brace":
            for nd in (n1, n2):
                brace_lines.add(((nd % 100000) // 100, nd % 100))
    moment_lines = {((nd % 100000) // 100, nd % 100) for nd in info0.get("moment_nodes", set())}
    lateral_lines = brace_lines | moment_lines

    link_tags = ebf_link_tags(cfg, info0)                     # H39: EBF shear links get their own role / group
    truss_info = info0.get("truss") or {}                     # MSME (2026-10): angle truss members (truss_design)
    knee_lines = {((k_["heel_node"] % 100000) // 100, k_["heel_node"] % 100) for k_ in (info0.get("truss_knees") or [])}
    lateral_lines = lateral_lines | knee_lines                # knee-braced truss portals are moment frames

    col_rel = info0.get("col_rel") or {}
    try:
        import peb_build as _PB
        _peb = info0.get("peb") or (_PB.snapshot() if _PB.active() else None)
    except ImportError:
        _PB, _peb = None, None
    # PEB (2026-10): a column chain pinned at its top (gravity column of a multi-span portal, gable wind column) is a
    # gravity column unless its line is a brace line
    pinned_top_lines = set()
    for t_, rr_ in col_rel.items():
        if rr_ in ("J", "both"):
            n_ = reg.get(t_, (None, None, 0, 0))[3]
            pinned_top_lines.add(((n_ % 100000) // 100, n_ % 100))

    grid_lines = set()
    for _v in ((info0.get("present") or {}).values()):
        grid_lines |= set(_v)

    _col_line = lambda n1, n2: column_line(n1, n2, grid_lines)

    def _role(kind, n1, n2, t=None):
        if t in truss_info:
            return "truss_%s" % truss_info[t]["group"]
        if kind == "brace":
            return "brace"
        if kind == "beam" and t in link_tags:
            return "link"
        if kind == "beam":
            return "roof" if (n1 // 100000) >= NFlev else "floor"
        ln_ = _col_line(n1, n2)
        if ln_ in pinned_top_lines and ln_ not in brace_lines:
            return "gravity_col"
        return "lateral_col" if ln_ in lateral_lines else "gravity_col"
    role_of = {t: _role(reg[t][0], reg[t][2], reg[t][3], t) for t in reg}
    envt = {t: env.get(frozenset((reg[t][2], reg[t][3])), dict(comp=0.0, tens=0.0, Mz=0.0, My=0.0, V=0.0, combo="",
                                                              records={}, conn={})) for t in reg}
    zero = [t for t in reg if all(abs(x) < 1e-6 for r in (envt[t].get("records") or {}).values() for x in r[:4])]
    sfrs_beams = sfrs_beam_tags(reg, info0)
    if _PB is not None and _peb:
        sfrs_beams -= {t for t in sfrs_beams if _PB.is_gravity(t)}
    tagof = {c[0]: ((getattr(c, "meta", {}) or {}).get("tags") or []) for c in cases}
    # serviceability cases (IS 800 10.4.3 service-load slip of HSFG connections): {label: {fset: rec}}
    try:
        per_sls, _k2, _i2 = SM.solve_cases_si(cfg, cases, nseg, fs_, rsa=rsa_el, service=True)
        _eqs = [c for c in cases if (getattr(c, "meta", {}) or {}).get("rsa") and (getattr(c, "meta", {}) or {}).get("service")]
        if flex is not None and _eqs:                                    # X01: same rigid / flexible envelope
            FD.merge_records(per_sls, SM.solve_cases_si(cfg, _eqs, nseg, fs_, rsa=flex["elements"], service=True)[0])
    except Exception as ex:
        per_sls = {"_error": str(ex)}
    sls_rec = {}
    for lab, res in per_sls.items():
        if lab.startswith("_"):
            continue
        for fs, rec in res.items():
            sls_rec.setdefault(fs, {})[lab] = [round(float(x), 1) for x in rec]

    # ---- member_schedule.csv + per-element combination forces for HR-MEMBERS ----
    with open(os.path.join(outdir, "member_schedule.csv"), "w", newline="") as f:
        w = csv.writer(f)
        _pebcols = bool(_PB is not None and _peb)
        w.writerow(["ele_tag", "member", "role", "section", "length_mm", "P_comp_kN", "P_tens_kN",
                    "M_major_kNm", "M_minor_kNm", "V_kN", "governing_combo"]
                   + (["start_depth_mm", "end_depth_mm", "plates_mm", "mass_kg", "peb_member"] if _pebcols else []))
        if _pebcols:
            import peb_outputs as PO
        for t in sorted(reg):
            kind, sec, n1, n2 = reg[t]; e = envt[t]
            row_ = [t, kind, role_of[t], sec, round(length[t], 1), round(e["comp"] / 1e3, 2),
                    round(e["tens"] / 1e3, 2), round(_member_moment(e, "Mz") / _mdiv, 3),
                    round(_member_moment(e, "My") / _mdiv, 3),
                    round(e["V"] / 1e3, 2), e["combo"]]
            if _pebcols:
                d0_, d1_, pl_, kg_, pm_ = PO.schedule_extra(t, sec, length[t])
                row_ += [d0_, d1_, pl_, round(kg_, 1), pm_]
            w.writerow(row_)
    json.dump({"fields": list(SM.REC_FIELDS), "units": "N, N-mm (Mmaj sagging + for beams)",
               "elements": {str(t): {"kind": reg[t][0], "section": reg[t][1], "role": role_of[t],
                                     "L_mm": round(length[t], 1), "records": envt[t].get("records") or {},
                                     "conn_only_records": envt[t].get("conn") or {}} for t in reg}},
              open(os.path.join(outdir, "member_combo_forces.json"), "w"))

    # ---- IS 800 member checks per element (concurrent forces per combination) ----
    by = {}
    for t in reg:
        by.setdefault((reg[t][0], reg[t][1], role_of[t]), []).append(t)
    from is800_edition import design_edition, MEMBER_CLAUSE, REVIEW
    edition = design_edition(cfg)
    pkg = {"building": name, "code": "IS 800:%s LSD" % edition, "is800_edition": edition, "unit_system": "N-mm", "stress_unit": "MPa",
           "units": {"force": "N", "length": "mm", "moment": "N-mm", "display": "kN, kN-m, m, mm, MPa"},
           "note": "Demands from the India analysis (IS 800 Table 4 / IS 1893 combinations); member checks "
                   "from india_is800.member_check_is800 per combination with concurrent forces.",
           "members": [], "connections": []}
    if (sinfo or {}).get("wind_post_Ka"):
        # engine checks (2026-11): the IS 875-3 7.2.2.1 (b) Ka of each wind post (gable wind column), per pattern
        pkg["wind_post_Ka"] = sinfo["wind_post_Ka"]
    elif (sinfo or {}).get("wind_post_note"):
        # review finding 9 (2026-11-06): no wind post was found -- the package says why
        pkg["wind_post_Ka"] = []
        pkg["wind_post_Ka_note"] = sinfo["wind_post_note"]
    if (sinfo or {}).get("member_wind_wall"):
        # engine checks (2026-11): the member-wind wall scan per pattern -- column pieces under the roof (not on a wall)
        # and pieces above an eave split that keep their own wall's tributary width (static_model.WALL_SCAN_BASIS);
        # side walls (lead ruling, open point 1): the Table 5 surface and Cpe of every loaded member, the side-wall
        # pressure record and the envelope residuals (every wall area reaches a member)
        _mww = sinfo["member_wind_wall"]
        import static_model as _SMw
        pkg["member_wind_wall_scan"] = {
            "basis": next((v.get("basis") for v in _mww.values() if v.get("basis")), None),
            "side_wall_basis": _SMw.SIDE_WALL_CITE, "envelope_residual_basis": _SMw.ENVELOPE_RESIDUAL_BASIS,
            # review R2-4: a hand-built pattern whose own Cpe match neither Table 5 wind angle
            "warnings": sorted({"%s: %s" % (k, (v.get("side_walls") or {}).get("warning")) for k, v in _mww.items()
                                if (v.get("side_walls") or {}).get("warning")}),
            "patterns": {str(k): {"sheltered": v.get("sheltered") or [], "own_wall_width": v.get("own_wall_width") or [],
                                  "side_walls": v.get("side_walls"), "side_sheltered": v.get("side_sheltered") or [],
                                  "side_own_wall_width": v.get("side_own_wall_width") or [],
                                  "stepped_facade": v.get("stepped_facade") or [],
                                  "side_stepped_facade": v.get("side_stepped_facade") or [],
                                  # review R3-3: pieces whose wall strip is split by height (no node at a step)
                                  "height_bands": v.get("height_bands") or [],
                                  "side_height_bands": v.get("side_height_bands") or [],
                                  "envelope_residual": v.get("envelope_residual") or [],
                                  "members": v.get("members") or []}
                         for k, v in sorted(_mww.items(), key=lambda kv: str(kv[0]))}}
    elem_results = {}
    # PEB-LEVERS: the switches of cfg['peb_rules'] used by the member checks (peb_levers): the moment-gradient C1 map
    # (ltb_c1 'gradient'), tension-rod braces (bracing 'tension_rods') and the element-input dump of peb_autosize
    import peb_levers as _PL
    _c1map = _PL.c1_gradient_map(cfg, _peb, envt) if (_PB is not None and _peb) else {}
    from is800_edition import design_edition as _ed26
    # IS 800:2026 (owner rulings R1 / R3, Dec 2026): Table 14 fm and Annex E c1 over each restrained segment of
    # the tapered members, from the chain diagram; c1_by_combo (the 2007 lever) is not used on that path.
    _segmap = _PL.segment_diagram_map(cfg, _peb, envt) if (_PB is not None and _peb and _ed26(cfg) == "2026") else {}
    _rods = _PL.rods_allowed(cfg)[0]
    _dump = {} if _PL.rules(cfg).get("_dump_element_inputs") else None
    # PEB-LEVERS: end
    for key, tags in sorted(by.items()):
        kind, sec, role = key
        worst = None
        for t in tags:
            recs = {l: r for l, r in (envt[t].get("records") or {}).items()}
            if kind != "col" and not (amp1223 and t in coll_added):
                # 12.2.3 forces are for columns / connections; IS 18168 5.5 adds beams of SCBF/EBF and braces of EBF
                keep = (lambda l: ("sfrs_beam" in tagof.get(l, []) and kind == "beam" and t in sfrs_beams) or
                        ("sfrs_brace" in tagof.get(l, []) and kind == "brace"))
                recs = {l: r for l, r in recs.items() if l not in (envt[t].get("conn") or {}) or keep(l)}
            mem = _member_input_record(cfg, t, kind, sec, reg[t][2], reg[t][3], length[t], role)
            if t in _c1map:                                         # PEB-LEVERS: per-combination C1 (gradient)
                mem["c1_by_combo"] = _c1map[t]
            if t in _segmap:
                mem["ltb_segment_diagrams"] = _segmap[t]
            if _rods and kind == "brace" and _PL.is_rod(sec):       # PEB-LEVERS: tension-only rod brace
                res = _PL.rod_member_result(mem, recs)
            else:
                res = member_checks_is800(cfg, {"member": mem, "kind": kind, "records": recs})
            if _PB is not None and _peb and _PB.stations(t):
                res = peb_station_checks(cfg, mem, kind, recs, res, _PB.stations(t))
            if _dump is not None:                                   # PEB-LEVERS: inputs for peb_autosize
                _dump[t] = {"kind": kind, "role": role, "member": _jsonable(mem), "records": sorted(recs),
                            "stations": list(_PB.stations(t)) if (_PB is not None and _peb and _PB.stations(t)) else None,
                            "peb": _jsonable(_PB.element(t)) if (_PB is not None and _peb) else None,
                            "dc": res.get("dc"), "governing_check": res.get("governing_check")}
            elem_results[t] = res
            if worst is None or (res.get("dc") or -1) > (worst[1].get("dc") or -1) or res.get("dc") is None:
                worst = (t, res)
                if res.get("dc") is None:
                    break
        t0, res = worst
        e = envt[t0]
        g = {q: max(envt[t][q] for t in tags) for q in ("comp", "tens", "Mz", "My", "V")}
        g.update({q: max(_member_moment(envt[t], q) for t in tags) for q in ("Mz", "My")})   # + column span moments
        inp = {"kind": kind, "role": role, "section": sec, "n_elements": len(tags), "governing_element": t0,
               "length_mm": round(max(length[t] for t in tags), 1),
               "P_comp_N": round(g["comp"], 1), "P_tens_N": round(g["tens"], 1), "Mz_Nmm": round(g["Mz"], 1),
               "My_Nmm": round(g["My"], 1), "V_N": round(g["V"], 1), "governing_combo": e["combo"],
               "combo_forces_file": "design/member_combo_forces.json",
               "grade": _member_input_record(cfg, t0, kind, sec, 0, 0, 0, role).get("grade")}
        gsp = {q: max(float(envt[t].get(q + "_span") or 0.0) for t in tags) for q in ("Mz", "My")}
        if gsp["Mz"] or gsp["My"]:              # span-moment fix: the in-span extremes, shown apart
            inp.update(Mz_span_Nmm=round(gsp["Mz"], 1), My_span_Nmm=round(gsp["My"], 1))
        # engine checks 2: the strength line from the group's worst strength element, which need not be the element
        # that governs the D/C, the Table 3 line from its worst Table 3 element; both recorded apart
        rows, wst = group_check_rows(res, tags, elem_results, t0)
        dc = res.get("dc")
        pkg["members"].append({"id": "%s-%s" % (role, sec), "inputs": inp, "checks": rows,
                               "strength_worst": wst["strength_worst"], "table3_worst": wst["table3_worst"],
                               "limit_state": MEMBER_CLAUSE if res.get("is800_edition") == "2026" else "IS 800:2007 7-9 (member_check_is800)", "cited": res.get("clause"),
                               "capacity": res.get("capacities") and {k: (v if not isinstance(v, dict) else
                                                                          {kk: vv for kk, vv in v.items() if isinstance(vv, (int, float, str, bool))})
                                                                      for k, v in res["capacities"].items()},
                               "DC": dc, "governing_check": res.get("governing_check"),
                               "governing_element_result": _governing_result(res)})
    if _dump is not None:                                           # PEB-LEVERS: peb_autosize element inputs
        json.dump({str(k): v for k, v in _dump.items()}, open(os.path.join(outdir, "peb_element_inputs.json"), "w"))

    # ---- Section 12 (india_is800_s12) with the declared connections / bases / joints ----
    import india_connection_design as CD
    ts_rec, ts_labels = {}, {}
    if any(reg[t][0] == "brace" for t in reg):
        # signed static +/-EQ_X / +/-EQ_Y (ESM story forces, gamma 1.0, LATERAL LOAD ONLY - no gravity) for the
        # 12.7.2.3 / 12.8.2.4 tension-share test: the clause shares "the total lateral load" between the tension
        # braces, so gravity compression in the braces must not enter the split (WP6-fix, CFS finding).
        try:
            plan_ = cfg.get("load_plan") or {}
            tcs = []
            for d in ("X", "Y"):
                if (plan_.get("story_forces") or {}).get("EQ_" + d):
                    for sg, f in (("+", 1.0), ("-", -1.0)):
                        lab = "TS:%s1.0EQ_%s" % (sg, d)
                        tcs.append(IL.case_from_combination({"label": lab, "fD": 0.0, "fL": 0.0, "fLr": 0.0, "fE": f,
                                                             "lateral_ref": "EQ_" + d, "direction": d}, plan_))
                        ts_labels.setdefault(d, {})[sg] = lab
            per_ts, _kk, _ii = SM.solve_cases_si(cfg, tcs, 2, fs_)
            for lab, res in per_ts.items():
                for t in reg:
                    if reg[t][0] == "brace":
                        r_ = res.get(frozenset((reg[t][2], reg[t][3])))
                        if r_ is not None:
                            ts_rec.setdefault(t, {})[lab] = [float(x) for x in r_]
        except Exception as ex:
            ts_labels = {"_error": str(ex)}
    md = section12_model_data(cfg, reg, length, role_of, envt,
                              {"records": {t: envt[t].get("records") or {} for t in reg}, "lateral_beams": sfrs_beams,
                               "ts_records": ts_rec, "ts_labels": {k: v for k, v in ts_labels.items() if k in ("X", "Y")}},
                              cases, info0, run=run)
    mem_by_id = {m["id"]: m for m in md["members"]}
    if info0.get("truss_knees"):
        # MSME (2026-10): knee-braced truss portals (truss_design.knee_checks, IS 800 12.10.2.1 / 12.10.2.4)
        md["truss_knees"] = _truss_knee_records(cfg, info0, reg, length, elem_results)
    s12_cfg = section12_cfg(cfg)
    joint_conn = {}
    try:
        import india_is800_s12 as S12
        nodes = {nd: tuple(ops.nodeCoord(nd)) for nd in ops.getNodeTags()}
        frame = {m["id"] for m in md["members"] if m.get("sfrs")}
        md["joints"] = S12.joints_from_model(nodes, md["members"], frame_members=frame)
        md["peb_job"] = bool(_PB is not None and _peb)      # NDF joints: PEB knees are peb_checks' (D-T7)
        if _PB is not None and _peb:
            # PEB (2026-10, owner ruling D-T7): members enter the joint with the section at the joint face
            for j in md["joints"]:
                for x in (j.get("beams") or []) + (j.get("columns") or []):
                    try:
                        fs_ = _PB.face_section(int(str(x["member_id"]).lstrip("e")), j["node"])
                    except (TypeError, ValueError):
                        fs_ = None
                    if fs_:
                        x["face_section"] = fs_
        for j in md["joints"]:
            bm = mem_by_id.get(j["beams"][0]["member_id"]) if j.get("beams") else None
            j["roof"] = bool(bm and bm.get("roof"))
            # the joint's connection record comes from the first beam at the joint that has a declared beam_column
            # spec (an SFRS beam piece next to a gravity beam on the same line, WP6)
            for bb in (j.get("beams") or []):
                bm_ = mem_by_id.get(bb["member_id"])
                if bm_ and CD.spec_for(cfg, "beam_column", bm_["section"], "beam"):
                    bm = bm_
                    break
            if bm:
                bsec_ = next((bb.get("face_section") for bb in (j.get("beams") or [])
                              if bb.get("member_id") == bm["id"] and bb.get("face_section")), None)
                if bsec_ and CD.spec_for(cfg, "beam_column", bsec_, "beam"):
                    bm = dict(bm, section=bsec_)        # D-T7: the joint is declared for the face section
                pb = S.props(bm["section"])
                fyb = CD._fy(bm, pb)[0]
                cn = CD.beam_column_connection(cfg, bm, pb, fyb)
                if cn and _PL.deliverable_applies(cfg, system=cfg.get("system"))[0]:
                    # PEB-LEVERS: joint_demand 'deliverable' -- the 12.10.2.1 moment that the beam can deliver: the
                    # largest factored moment at this joint over every strength combination (12.2.3 rows included)
                    import peb_checks as _PC
                    _nf = _PC._node_forces(reg, envt, j.get("node"))
                    _Mj = max([abs(v[0]) for v in _nf.values()] or [0.0])
                    _fdl = float(_PL.rules(cfg)["deliverable_factor"])
                    from is800_edition import design_edition as _ed
                    if _ed(cfg) == "2026":
                        # 18.10.4.1 applies its own factor to the deliverable moment (india_is800_s12): hand over
                        # the moment itself and the lever's factor, so 1.2 is applied once (S11, Dec 2026).
                        cn = dict(cn, max_deliverable_moment_Nmm=_Mj, deliverable_factor=_fdl,
                                  max_deliverable_basis="PEB-LEVERS joint_demand 'deliverable': %.1f x %.0f kN-m"
                                                        % (_fdl, _Mj / 1e6))
                    else:
                        cn = dict(cn, max_deliverable_moment_Nmm=_fdl * _Mj,
                                  max_deliverable_basis="PEB-LEVERS joint_demand 'deliverable': %.1f x %.0f kN-m"
                                                        % (_fdl, _Mj / 1e6))
                if cn:
                    j["connection"] = cn
                    joint_conn[bm["section"]] = cn
                    # t for the OMF 12.10.2.5 check; the doubler grade / fy for the 12.11.2.3 panel zone (2026-11)
                    for k in ("continuity_plates", "continuity_plate_t_mm", "doubler_t_mm", "doubler_grade",
                              "doubler_fy_MPa"):
                        if k in cn:
                            j[k] = cn[k]
    except Exception as ex:
        md["joints_error"] = str(ex)
    try:
        import india_is800_s12 as S12
        s12 = S12.section12_checks(cfg.get("system"), md, s12_cfg)
        pkg["capacity_design"] = {"system": cfg.get("system"), "R": G.declared_R(cfg), "section12": _jsonable(s12),
                                  "checks": {c.get("id", "c%d" % i) + ("@" + str(c.get("member")) if c.get("member") else ""):
                                             capacity_check_entry(c) for i, c in enumerate(s12.get("checks") or [])}}
    except ImportError as ex:
        s12 = {"checks": []}
        pkg["capacity_design"] = {"system": cfg.get("system"), "R": G.declared_R(cfg), "checks": {},
                                  "error": "india_is800_s12.section12_checks unavailable: %s" % ex}
    except Exception as ex:
        s12 = {"checks": []}
        pkg["capacity_design"] = {"system": cfg.get("system"), "R": G.declared_R(cfg), "checks": {},
                                  "error": "section12_checks failed: %s" % ex}
    if cfg.get("delegated_design"):
        # the delegated-design register (consistency B8): items handed off with their criteria and interface forces
        pkg["capacity_design"]["delegated_design"] = _jsonable(cfg["delegated_design"])
    s12_by_member = {}
    for c in s12.get("checks") or []:
        s12_by_member.setdefault(c.get("member"), []).append(c)

    # ---- connections: demands + capacities from the declared geometry (india_connection_design) ----
    def _row(name, c, **extra):
        r = {"name": name, "value": c.get("value"), "limit": c.get("limit"), "dc": c.get("dc"), "ok": c.get("ok"),
             "clause": c.get("clause"), "cite": c.get("cite"), "source": c.get("source", CD.SRC)}
        if c.get("sense"):
            r["sense"] = c["sense"]
        if c.get("reason"):
            r["reason"] = c["reason"]
        if c.get("ok") is None:
            r["found"] = False
        elif (r["value"] is None and r["limit"] is None) or c.get("gate") is True:
            r["gate"] = True                     # boolean detailing gate (weld type / bolt type / load sharing)
        r.update(extra)
        return r

    def _conn_force_sls(t, kind):
        best = 0.0
        for lab, r in (sls_rec.get(frozenset((reg[t][2], reg[t][3]))) or {}).items():
            # GOLD-5: a beam end transfers its axial force (collector / chord / flexible-deck) with the shear
            best = max(best, abs(r[0]) if kind == "brace" else math.hypot(r[3], r[0]))
        return best

    try:
        _os_conn = bool(amp1223 or S12.is18168_status(cfg.get("system"), s12_cfg)["applies"])
    except Exception:
        _os_conn = bool(amp1223)

    def _beam_end_resultant(tags):
        """GOLD-5 (IN_CFS_Ex11): the beam-end connection transfers the member's axial force -- the collector / chord
        force of the diaphragm load path (IS 1893 7.6.4 load path; india_diaphragm, in the records) or the
        flexible-deck axial (Table 5(ii)) -- together with the shear: R = sqrt(V^2 + N^2) per combination
        (concurrent V and N of the same record).  The overstrength (12.2.3 / IS 18168 5.5) rows count where
        IS 18168 applies (IS 18168 12.2.4.5 / 6.4: collector forces from the overstrength earthquake load) or
        cfg['collector_basis'] = 'is800_12_2_3'.  Returns (R, combo, V, N, collector?)."""
        best = (0.0, None, 0.0, 0.0)
        for t in tags:
            conn_l = envt[t].get("conn") or {}
            for lab, r in (envt[t].get("records") or {}).items():
                if lab in conn_l and not _os_conn:
                    continue
                V_, N_ = abs(r[3]), abs(r[0])
                R_ = math.hypot(V_, N_)
                if R_ > best[0]:
                    best = (R_, lab, V_, N_)
        return best + (any(t in coll_added for t in tags),)

    def _vp_demand(tags, V_env, dem, notes):
        """The shear-connection demand of a beam group: the envelope shear, or the V + N resultant when the beam end
        carries axial force (GOLD-5); records the basis in dem / notes.  Returns (demand, label prefix)."""
        R_, lab_, V_, N_, coll_ = _beam_end_resultant(tags)
        if N_ <= 1e-6 * max(V_env, 1.0) or R_ <= V_env:
            return V_env, ""
        what = "collector / chord" if coll_ else "member"
        dem.update(P_end_N=round(N_, 1), V_concurrent_N=round(V_, 1), V_P_resultant_N=round(R_, 1),
                   resultant_combo=lab_, resultant_basis=(
                       "IS 1893 (Part 1):2016 7.6.4 load path: the %s axial force is transferred through the beam-end "
                       "connection with the concurrent shear, R = sqrt(V^2 + N^2) per combination (IS 800:2007 10.3 bolts "
                       "under the resultant; plate / block shear / weld rows checked for R as a shear -- conservative)%s"
                       % (what, "; overstrength rows included (IS 18168:2023 12.2.4.5 / 6.4 / 5.5%s)"
                          % (", cfg collector_basis" if amp1223 else "") if _os_conn else "")))
        notes.append("beam-end connection checked for the V + N resultant %.1f kN (V %.1f kN, %s axial %.1f kN, %s)"
                     % (R_ / 1e3, V_ / 1e3, what, N_ / 1e3, lab_))
        return R_, "(V + N resultant) "

    _joint_nodes = {j.get("node") for j in (md.get("joints") or [])}

    def _peb_continuous_group(tags):
        if _PB is None or not _peb:
            return False
        for t in tags:
            if not _PB.element(t) or _PB.is_gravity(t) or (_PB.member_of(t) or {}).get("kind") != "rafter":
                return False
            if reg[t][2] in _joint_nodes or reg[t][3] in _joint_nodes:
                return False
        return True

    def _peb_knee_group(tags):
        """IS 800:2026 re-size (Dec 2026): PEB rafter elements that meet a knee joint (a column below) at an end that
        is not released -- a moment joint on a frame without Section 18 moment-frame connection rows."""
        if _PB is None or not _peb:
            return False
        if G.section12_system(cfg) and S12.normalize_system(cfg.get("system")) in ("SMF", "OMF"):
            return False
        rel_ = info0.get("beam_rel") or {}
        knees_ = {j.get("node") for j in (md.get("joints") or [])
                  if any(c.get("position") == "below" for c in (j.get("columns") or []))}
        for t in tags:
            if not _PB.element(t) or (_PB.member_of(t) or {}).get("kind") != "rafter":
                return False
            r_ = (rel_.get(t) or ("none",))[0]
            ends_ = [nd for k_, nd in (("I", reg[t][2]), ("J", reg[t][3])) if nd in knees_ and r_ not in ("both", k_)]
            if not ends_:
                return False
        return True

    def _conn_group(key, tags):
        kind, sec, role = key
        if role.startswith("truss_"):
            # MSME (2026-10): angle truss member ends bolted to the gussets (truss_design)
            import truss_design as _TD
            pkg["connections"].append(_TD.end_connection_record(
                cfg, role, sec, tags, envt, elem_results, length,
                sls_force_N=max(_conn_force_sls(t, "brace") for t in tags), sfrs=bool(info0.get("truss_knees"))))
            return
        g = {q: max(envt[t][q] for t in tags) for q in ("comp", "tens", "Mz", "My", "V")}
        conn_max = 0.0
        for t in tags:
            for r in (envt[t].get("conn") or {}).values():
                conn_max = max(conn_max, abs(r[0]))
        checks, notes = [], []
        if kind == "beam" and role == "link":
            # H39: an EBF link is continuous with the beam outside it (no link-to-column connection, IS 18168 12.3.1);
            # its shear is not a beam-to-column connection demand
            ctype = "EBF link (continuous with the beam)"
            dem = {"V_N": round(g["V"], 1), "M_Nmm": round(g["Mz"], 1)}
            lids = {"12.3.1_link_not_at_column", "11.4.1_end_stiffeners", "11.4.2_intermediate_stiffeners"}
            for t in tags:
                for c in s12_by_member.get("link-e%d" % t, []):
                    if c["id"] in lids:
                        checks.append(_row("EBF link %s: %s" % (c.get("member"), c["id"]), c))
            if not checks:
                checks.append(_row("EBF link detailing", {"ok": None, "clause": "IS 18168:2023 11 / 12.3",
                                                          "reason": "no IS 18168 link checks for this link group"}))
            notes.append("link continuous with the beam outside the link: no end connection of its own; excluded from "
                         "the beam-to-column shear demand (H39)")
        elif kind == "beam" and _peb_continuous_group(tags):
            # PEB (2026-10): stepped pieces of a welded / tapered rafter that meet no column -- continuous plate girder
            # through the station nodes (no connection); the bolted end-plate splices and the apex joint on the chain
            # are checked as their own connection records (conn-peb-splice-*, peb_checks.splice_checks)
            ctype = "PEB rafter piece (continuous; no beam-to-column connection)"
            dem = {"V_N": round(g["V"], 1), "M_Nmm": round(g["Mz"], 1), "P_N": round(max(g["comp"], g["tens"]), 1)}
            spl_ = sorted({nd for t in tags for nd in reg[t][2:4] if nd in (_peb.get("splices") or {})})
            checks.append(_row("continuity of the stepped tapered member", {
                "ok": True, "gate": True, "clause": "docs/PEB_TAPERED_SCOPE.md (stepped model); IS 800:2007 10.5",
                "cite": "the station nodes are depth changes inside one welded plate girder (continuous flange and web "
                        "plates, shop flange-to-web fillet welds, D-T6): no connection at the station"}))
            if spl_:
                notes.append("end-plate splice / apex joint at node(s) %s: see conn-peb-splice-<node>" % spl_)
        elif kind == "beam":
            ctype = "beam-to-column"
            dem = {"V_N": round(g["V"], 1), "M_Nmm": round(g["Mz"], 1), "P_N": round(max(g["comp"], g["tens"]), 1)}
            sfrs_tags = [t for t in tags if t in sfrs_beams]
            # moment-connection rows only for the SFRS beams that are rigid at (at least) one end; a braced-bay beam
            # pinned at both ends (eave strut / collector of a mixed OMF+OCBF job) takes the shear-connection path (WP6-fix)
            rel0_ = info0.get("beam_rel") or {}
            mf_tags = [t for t in sfrs_tags if (rel0_.get(t) or ("none",))[0] != "both"]
            comps_ = S12.system_components(cfg.get("system"))
            if mf_tags and "EBF" in comps_ and not any(c_ in ("SMF", "OMF") for c_ in comps_):
                # H39: rigid beam-column joints of an EBF get a moment-connection row: IS 18168 12.3.4.4 where a brace /
                # gusset frames into the joint, otherwise the connection for the end moment of the 5.5 / Table 4
                # combinations (IS 18168 5.5(d): all connections of the structural system)
                mids = {"e%d" % t for t in mf_tags}
                jids = {j["id"] for j in (md.get("joints") or []) if any(b["member_id"] in mids for b in j.get("beams") or [])}
                worst = {}
                for jid in jids:
                    for c in s12_by_member.get(jid, []):
                        if str(c.get("id", "")).startswith("12.3.4.4"):
                            w = worst.get(c["id"])
                            k_ = (c.get("ok") is False, c.get("ok") is None, c.get("dc") if c.get("dc") is not None else -1)
                            if w is None or k_ > w[0]:
                                worst[c["id"]] = (k_, c)
                for cid, (_, c) in worst.items():
                    checks.append(_row("IS 18168 12.3.4.4 %s (joint %s)" % (cid, c.get("member")), c))
                if "12.3.4.4_connection_moment" not in worst:
                    Mend = max([max(abs(r[4]), abs(r[5])) for t in mf_tags for r in (envt[t].get("records") or {}).values()]
                               + [0.0])
                    cn = joint_conn.get(sec) or CD.beam_column_connection(cfg, {"section": sec, "role": "beam"},
                                                                          S.props(sec), CD._fy(mem_by_id["e%d" % mf_tags[0]],
                                                                                               S.props(sec))[0])
                    cap = (cn or {}).get("moment_capacity_Nmm")
                    checks.append(_row("EBF rigid beam-column moment connection", C_._check(
                        Mend, cap, clause="IS 18168:2023 5.5(d) / IS 800:2007 10",
                        cite="rigid EBF beam-column joint (no brace at the joint): connection moment capacity >= the "
                             "largest end moment of the Table 4 / 5.5 combinations") if cap else {
                        "ok": None, "clause": "IS 18168:2023 5.5(d) / 12.3.4.4",
                        "reason": "cfg['connections']['beam_column'] not declared for %s (rigid EBF beam-column joint)" % sec}))
            if mf_tags and G.section12_system(cfg) and S12.normalize_system(cfg.get("system")) in ("SMF", "OMF"):
                sfrs_tags = mf_tags
                # moment connection: the per-joint 12.11.2 checks (demand 1.2 Mp, shear) live in capacity_design
                ids = {"connection_moment", "connection_shear", "12.4.2_weld_type", "12.4.1_bolt_type"}
                worst = {}
                for t in sfrs_tags:
                    for c in s12_by_member.get("e%d" % t, []):
                        if c["id"] in ids:
                            w = worst.get(c["id"])
                            k_ = (c.get("ok") is False, c.get("ok") is None, c.get("dc") if c.get("dc") is not None else -1)
                            if w is None or k_ > w[0]:
                                worst[c["id"]] = (k_, c)
                _mcl = _mf_conn_clause(cfg)
                for cid, (_, c) in worst.items():
                    checks.append(_row(_mf_conn_label(cfg, cid, c), c))
                cn = joint_conn.get(sec)
                if cn and cn.get("moment_capacity_Nmm"):
                    dem["M_1p2Mp_Nmm"] = None
                    notes.append("moment capacity %.1f kN-m (%s)" % (cn["moment_capacity_Nmm"] / 1e6, cn.get("type")))
                if not checks:
                    checks.append(_row("IS 800 %s moment connection" % _mcl, {"ok": None, "clause": "IS 800:2007 %s" % _mcl,
                                                                            "reason": "no joint checks for this beam group"}))
                # a moment-frame beam pinned at one end (corner bay whose corner column belongs to the orthogonal
                # frame): that end is a shear connection under the governing V (WP6-fix)
                rel_ = info0.get("beam_rel") or {}
                if any((rel_.get(t) or ("none",))[0] in ("I", "J") for t in sfrs_tags):
                    Vpin, pfx_ = _vp_demand(tags, g["V"], dem, notes)
                    r = CD.beam_shear_connection_checks(cfg, {"section": sec, "role": "beam"}, Vpin,
                                                        V_shear_N=dem.get("V_concurrent_N") if pfx_ else None,
                                                        N_axial_N=dem.get("P_end_N") if pfx_ else None)
                    if r is None:
                        checks.append(_row("IS 800 10 shear connection (pinned end)", {
                            "ok": None, "clause": "IS 800:2007 10.3 / 8.4.1 / 6.4.1",
                            "reason": "cfg['connections']['beam_shear'] not declared for %s (pinned end of the SMF beam)" % sec}))
                    else:
                        for nm, c in r["checks"].items():
                            checks.append(_row("pinned-end shear connection: %s%s" % (pfx_, nm), c))
            elif _peb_knee_group(tags):
                # IS 800:2026 re-size (Dec 2026): a rafter rigid at a PEB knee on a frame with no Section 18 moment-frame
                # connection rows (18.3.5 NDF, or no seismic system) -- the knee's bolted end-plate joint, not a shear
                # tab: the moment is checked in conn-peb-knee-* (1.2 Mp of the face section, which covers 18.13.3 full
                # member capacity), the shear here on the knee spec's declared shear bolt group (its 'shear' block, as
                # the 18.10.4.1(d) / 12.10.2.4 row checks it on a moment frame) under the V + N resultant
                ctype = "beam-to-column (PEB knee)"
                Vd, pfx_ = _vp_demand(tags, g["V"], dem, notes)
                kn_ = sorted({nd for t in tags for nd in reg[t][2:4] if nd in _joint_nodes})
                checks.append(_row("rigid end at the PEB knee: moment joint", {
                    "ok": True, "gate": True, "clause": "IS 800:2026 10.3 / 10.4.7; 18.13.3",
                    "cite": "the rafter end plate on the column flange at node(s) %s: checked for the knee moment in "
                            "conn-peb-knee-* (end plate and column flange at 1.2 Mp of the face section, panel, "
                            "stiffeners)" % kn_}))
                fsec_ = next((_PB.face_section(t, nd) for t in tags for nd in reg[t][2:4] if nd in _joint_nodes
                              and _PB.face_section(t, nd)), None) or sec
                sp_ = CD.spec_for(cfg, "beam_column", fsec_, "beam") or {}
                sh_ = CD._with_grades(sp_.get("shear"), cfg, sp_) if sp_.get("shear") else None
                if not sh_:
                    checks.append(_row("knee joint shear", {
                        "ok": None, "clause": "IS 800:2026 10.3 / 8.4.1",
                        "reason": "cfg['connections']['beam_column'] for %s declares no 'shear' bolt group" % fsec_}))
                else:
                    sh_ = dict(sh_)
                    sh_.pop("V_N", None)
                    r = C_.fin_plate_shear_checks(V_N=Vd, **sh_)
                    for nm, c in ((r or {}).get("checks") or {}).items():
                        checks.append(_row("knee joint shear: %s%s" % (pfx_, nm), c))
                    notes.append("knee joint shear on the declared end-plate shear bolts of %s" % fsec_)
            else:
                # braced-bay / gravity beam: shear connection under the governing V; a beam end carrying axial force
                # (collector / chord / flexible deck) is checked for the V + N resultant per combination (GOLD-5)
                Vd, pfx_ = _vp_demand(tags, g["V"], dem, notes)
                r = CD.beam_shear_connection_checks(cfg, {"section": sec, "role": "beam"}, Vd,
                                                    V_shear_N=dem.get("V_concurrent_N") if pfx_ else None,
                                                    N_axial_N=dem.get("P_end_N") if pfx_ else None)
                if r is None:
                    checks.append(_row("IS 800 10 shear connection", {"ok": None, "clause": "IS 800:2007 10.3 / 8.4.1 / 6.4.1",
                                                                       "reason": "cfg['connections']['beam_shear'] not declared for %s" % sec}))
                else:
                    for nm, c in r["checks"].items():
                        checks.append(_row("beam-end shear connection: %s%s" % (pfx_, nm), c))
                    sp = CD.spec_for(cfg, "beam_shear", sec, "beam") or {}
                    if sp.get("bolts") and (sfrs_tags or sp.get("bolt_type")):
                        sl = CD.hsfg_slip_checks(sp.get("bolts"), sp.get("bolt_type"),
                                                 max(_conn_force_sls(t, "beam") for t in tags), Vd,
                                                 slip_surface=sp.get("slip_surface"), mu_f=sp.get("mu_f"))
                        for nm, c in (sl or {}).items():
                            checks.append(_row("beam-end bolts %s" % nm, c))
                    if sfrs_tags:
                        checks.append(_row("12.4.2 weld type", dict(C_.cjp_weld_gate(sp.get("weld_type") or ("cjp" if sp.get("cjp") else None),
                                                                             location="beam_column", sfrs=True,
                                                                             eor_exception=cfg.get("eor_weld_exception")))))
                        if sp.get("bolts"):
                            checks.append(_row("12.4.1 bolt type", dict(C_.hsfg_gate(sp.get("bolt_type")))))
        elif kind == "brace":
            ctype = "brace-to-gusset"
            dem = {"axial_N": round(max(g["comp"], g["tens"]), 1), "axial_12_2_3_N": round(conn_max, 1)}
            try:
                m0 = mem_by_id["e%d" % tags[0]]
                cf = S12.brace_connection_force(cfg.get("system"), m0, md, conn=CD.brace_end_connection(cfg, m0), cfg=s12_cfg)
                dem["Pu_capacity_design_N"] = round(cf["demand_N"], 1) if cf.get("found") else None
                dem["Pu_capacity_design_basis"] = cf.get("basis")
            except Exception as ex:
                dem["Pu_capacity_design_N"] = None
                dem["Pu_capacity_design_error"] = str(ex)
            ids = {"brace_conn_bolts", "brace_conn_welds", "brace_conn_block_shear", "brace_conn_net_rupture",
                   "gusset_whitmore_yield", "gusset_out_of_plane_buckling", "brace_conn_1p2Mp", "12.4.2_weld_type",
                   "12.4.1_bolt_type", "12.4.3_no_load_sharing", "brace_conn_fasteners", "brace_connection",
                   "brace_connection_force", "brace_conn_pinned_12.3.4.6"}
            worst = {}
            for t in tags:
                for c in s12_by_member.get("e%d" % t, []):
                    if c["id"] in ids:
                        w = worst.get(c["id"])
                        k_ = (c.get("ok") is False, c.get("ok") is None, c.get("dc") if c.get("dc") is not None else -1)
                        if w is None or k_ > w[0]:
                            worst[c["id"]] = (k_, c)
            for cid, (_, c) in worst.items():
                if cid == "brace_connection_force":
                    continue
                checks.append(_row("brace end: %s" % cid, c))
            sp = CD.spec_for(cfg, "brace_end", sec, "brace") or {}
            if sp.get("bolts"):
                sl = CD.hsfg_slip_checks(sp.get("bolts"), sp.get("bolt_type"), max(_conn_force_sls(t, "brace") for t in tags),
                                         dem.get("Pu_capacity_design_N"), slip_surface=sp.get("slip_surface"),
                                         mu_f=sp.get("mu_f"), slip_at_ultimate=bool(sp.get("slip_at_ultimate")))
                for nm, c in (sl or {}).items():
                    checks.append(_row("brace end bolts %s" % nm, c))
            if not checks:
                checks.append(_row("IS 800 12.8.3 / 12.7.3 brace connection", {"ok": None, "clause": "IS 800:2007 12.8.3",
                                                                                "reason": "cfg['connections']['brace_end'] not declared for %s" % sec}))
        else:
            ctype = "column splice / base"
            dem = {"P_N": round(g["comp"], 1), "T_N": round(g["tens"], 1), "M_Nmm": round(g["Mz"], 1),
                   "V_N": round(g["V"], 1), "P_12_2_3_N": round(conn_max, 1)}
            base_tags = [t for t in tags if reg[t][2] // 100000 == 0]
            bchecks = {}
            for t in base_tags:
                for c in s12_by_member.get("base-e%d" % t, []):
                    w = bchecks.get(c["id"])
                    k_ = (c.get("ok") is False, c.get("ok") is None, c.get("dc") if c.get("dc") is not None else -1)
                    if w is None or k_ > w[0]:
                        bchecks[c["id"]] = (k_, c)
            for cid, (_, c) in bchecks.items():
                det = c.get("detail") or {}
                for nm, cc in (det.get("checks") or {}).items():
                    if isinstance(cc, dict) and ("limit" in cc or cc.get("ok") is None):
                        checks.append(_row("column base (%s): %s" % (c.get("member"), nm), cc,
                                           governing_combo=c.get("governing_combo")))
                dem["base_demands"] = det.get("demands")
            if base_tags and not bchecks:
                checks.append(_row("IS 800 7.4 / 12.12 column base", {"ok": None, "clause": "IS 800:2007 7.4 / 12.12",
                                                                        "reason": "cfg['connections']['column_base'] not declared for %s" % sec}))
            upper = [t for t in tags if t not in base_tags]
            if _PB is not None and _peb:
                cont_ = [t for t in upper if _PB.is_continuous(reg[t][2]) and reg[t][2] not in (_peb.get("splices") or {})]
                if cont_:
                    checks.append(_row("continuity of the stepped tapered column", {
                        "ok": True, "gate": True, "clause": "docs/PEB_TAPERED_SCOPE.md (stepped model)",
                        "cite": "station nodes are depth changes inside one welded column (continuous plates): no splice"}))
                upper = [t for t in upper if t not in cont_]
            if upper:
                m0 = mem_by_id["e%d" % upper[0]]
                p0 = S.props(sec); fy0 = CD._fy(m0, p0)[0]
                # H10: every (combination, element) record is one concurrent (P, Mz, My) case (was the largest |N|
                # per label); H41: 5.1.2 tie force = largest factored DL+LL floor reaction at the splice level
                # (N of the column below minus N of this column), clear height and the smaller connected member
                recs_u, tie_N, Hc_u, Zlow = {}, 0.0, None, None
                grav = lambda l: not any(x in l for x in ("EQ", "W_", "N_", "SLS", "TS:", "[CL"))
                for t in upper:
                    for l, r in (envt[t].get("records") or {}).items():
                        recs_u["%s@e%d" % (l, t)] = r
                    n1_, n2_ = reg[t][2], reg[t][3]
                    below = [tb for tb in reg if reg[tb][0] == "col" and reg[tb][3] == n1_]
                    for tb in below:
                        rb, ru = envt[tb].get("records") or {}, envt[t].get("records") or {}
                        for l in rb:
                            if l in ru and grav(l):
                                tie_N = max(tie_N, abs(rb[l][0]) - abs(ru[l][0]))
                        try:
                            zb = S.props(reg[tb][1])["Zx"]
                            Zlow = zb if Zlow is None else min(Zlow, zb)
                        except Exception:
                            pass
                    dbeam = lambda nd: max([S.props(reg[tt][1])["d"] for tt in reg if reg[tt][0] == "beam"
                                            and nd in (reg[tt][2], reg[tt][3])] or [0.0])
                    hc = length[t] - 0.5 * (dbeam(n1_) + dbeam(n2_))
                    Hc_u = hc if Hc_u is None else min(Hc_u, hc)
                spl = CD.column_splice(cfg, m0, p0, fy0, recs_u, sfrs=(role == "lateral_col"), tags_of=tagof,
                                       seismic_cfg=s12_cfg, tie_force_N=tie_N, Hc_mm=Hc_u, Zx_lower_mm3=Zlow)
                # SECT review (2026-11-07): a 'none' splice means the column is continuous over its length -- it holds
                # for a column that starts at the base and is the same section all the way down.  A piece of this
                # section that sits on another section (or on no column) has a splice at that change, which must be
                # designed: an open item, not a pass.
                if spl is not None and spl.get("none"):
                    open_ = none_splice_open_row(sec, reg, upper)
                    if open_ is not None:
                        spl = {"checks": {open_.pop("name"): open_}}
                if spl is None:
                    checks.append(_row("IS 800 12.5.2 column splice", {"ok": None, "clause": "IS 800:2007 12.5.2 / 10",
                                                                        "reason": "cfg['connections']['column_splice'] not declared for %s" % sec}))
                else:
                    for nm, cc in spl["checks"].items():
                        checks.append(_row("column splice: %s" % nm, cc))
        # H31: gates (geometry fits, boolean detailing) carry no D/C and never govern; the connection record carries
        # the value / limit / clause of its governing strength check
        strength = [c for c in checks if isinstance(c.get("dc"), (int, float)) and not isinstance(c.get("dc"), bool)
                    and c.get("gate") is not True]
        gov = max(strength, key=lambda c: c["dc"]) if strength else None
        crec = {"id": "conn-%s-%s" % (role, sec), "type": ctype, "section": sec, "demand": dem,
                "inputs": dict(dem, V_N=dem.get("V_N", dem.get("axial_N"))),
                "design_basis": "IS 800:2007 Section 10 / 7.4 / Section 12 (india_connections, "
                                "india_connection_design; declared geometry in cfg['connections'])",
                "checks": checks, "DC": gov["dc"] if gov else None,
                "limit_state": "IS 800:2007 10 / 7.4 / 12", "cited": gov.get("clause") if gov else None, "notes": notes}
        if gov is not None:
            crec["governing_check"] = gov.get("name")
            crec["clause"] = gov.get("clause")
            gv, gl = gov.get("value"), gov.get("limit")
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (gv, gl)) and gl and \
                    abs(abs(gv) / gl - gov["dc"]) <= 0.02 * max(gov["dc"], 1e-3) + 1e-4:
                crec["value"], crec["limit"] = gv, gl
        pkg["connections"].append(crec)

    for key, tags in sorted(by.items()):
        # H37: one failing connection group becomes a found:false row, never a lost package
        try:
            _conn_group(key, tags)
        except Exception as ex:
            kind, sec, role = key
            err = "%s: %s" % (type(ex).__name__, ex)
            pkg["connections"].append({"id": "conn-%s-%s" % (role, sec), "type": kind, "section": sec, "demand": {},
                                       "inputs": {}, "design_basis": "IS 800:2007 Section 10 / 7.4 / Section 12",
                                       "checks": [{"name": "connection design (%s)" % kind, "value": None, "limit": None,
                                                   "dc": None, "ok": None, "found": False, "clause": "IS 800:2007 10",
                                                   "cite": "connection row build failed", "reason": err,
                                                   "source": CD.SRC}],
                                       "DC": None, "found": False, "error": err,
                                       "limit_state": "IS 800:2007 10 / 7.4 / 12", "cited": None, "notes": [err]})

    # ---- first wave item 2: crane bracket at the column face (cfg['crane']['bracket']) ----
    if (cfg.get("crane") or {}).get("bracket"):
        try:
            import crane_bracket as _CB
            _rec = _CB.bracket_record(cfg)
            if _rec:
                pkg["connections"].append(_rec)
        except Exception as ex:
            pkg["connections"].append({"id": "conn-crane-bracket", "type": "crane bracket", "DC": None, "found": False,
                                       "demand": {}, "inputs": {}, "error": str(ex),
                                       "checks": [{"name": "crane bracket checks", "ok": None, "found": False,
                                                   "dc": None, "reason": "%s: %s" % (type(ex).__name__, ex)}]})

    # ---- PEB (2026-10): splices / apex joints, flange braces, frame stability, tonnage ----
    if _PB is not None and _peb:
        import peb_checks as PC
        peb_out = {"stations": {}, "chains": {}, "splices": {}, "errors": []}
        try:
            # column half depth at the knee for the IS 18168 6.5 splice location (face of the column)
            for nd, spl in (_peb.get("splices") or {}).items():
                ln_ = (_peb.get("rafter_lines") or {}).get((spl.get("plane"), spl.get("line")))
                if ln_:
                    cols_ = [tc for tc in reg if reg[tc][0] == "col" and reg[tc][3] in (ln_["supports"] or [])]
                    spl["col_half_depth_mm"] = 0.5 * max([S.props(_PB.face_section(tc, reg[tc][3]) or reg[tc][1])["d"]
                                                          for tc in cols_] or [0.0])
                    nc_ = _PB.nearest_column_face_mm(nd)
                    if nc_:
                        dcs_ = [S.props(_PB.face_section(tc, nc_[1]) or reg[tc][1])["d"] for tc in reg
                                if reg[tc][0] == "col" and reg[tc][3] == nc_[1]]
                        spl["col_face_dist_mm"] = nc_[0] - 0.5 * max(dcs_ or [0.0])
                        spl["nearest_column_node"] = nc_[1]
            pkg["connections"] += PC.splice_records(cfg, _peb, reg, envt, s12_cfg, cfg.get("system"))
        except Exception as ex:
            peb_out["errors"].append("splice checks: %s: %s" % (type(ex).__name__, ex))
            pkg["connections"].append({"id": "conn-peb-splices", "type": "PEB splices", "DC": None, "found": False,
                                       "demand": {}, "inputs": {},
                                       "checks": [{"name": "PEB splice checks", "ok": None, "found": False,
                                                   "dc": None, "reason": str(ex)}], "error": str(ex)})
        try:
            pkg["connections"] += PC.knee_records(cfg, _peb, md.get("joints"), reg, envt, cfg.get("system"), s12_cfg)
        except Exception as ex:
            peb_out["errors"].append("knee checks: %s: %s" % (type(ex).__name__, ex))
            pkg["connections"].append({"id": "conn-peb-knees", "type": "PEB knees", "DC": None, "found": False,
                                       "demand": {}, "inputs": {},
                                       "checks": [{"name": "PEB knee checks", "ok": None, "found": False,
                                                   "dc": None, "reason": str(ex)}]})
        try:
            pkg["connections"] += PC.is18168_6_2_records(cfg, cfg.get("system"), s12_cfg)   # first wave item 6
        except Exception as ex:
            peb_out["errors"].append("IS 18168 6.2: %s: %s" % (type(ex).__name__, ex))
        try:
            pkg["connections"] += PC.flange_brace_records(cfg, _peb, reg, envt)
        except Exception as ex:
            peb_out["errors"].append("flange braces: %s: %s" % (type(ex).__name__, ex))
            pkg["connections"].append({"id": "conn-peb-flange-braces", "type": "PEB flange braces", "DC": None,
                                       "demand": {}, "inputs": {},
                                       "found": False, "checks": [{"name": "flange brace checks", "ok": None,
                                                                   "found": False, "dc": None, "reason": str(ex)}]})
        try:
            peb_out["frame_stability"] = PC.frame_stability(cfg)
            if peb_out["frame_stability"].get("checks"):
                rows_ = peb_out["frame_stability"]["checks"]
                gov_ = max(rows_, key=lambda r_: r_.get("dc") or 0)
                pkg["connections"].append({"id": "peb-frame-stability", "type": "frame stability (IS 800 4.6)",
                                           "section": "-", "demand": {}, "inputs": {}, "checks": rows_,
                                           "DC": gov_.get("dc"), "governing_check": gov_.get("name"),
                                           "clause": gov_.get("clause"), "limit_state": "IS 800:2007 4.6",
                                           "cited": "IS 800:2007 4.6.2", "notes": [],
                                           "design_basis": peb_out["frame_stability"]["method"]})
            info0 = E.build(cfg, "PDelta")                     # restore the design domain (frame_stability rebuilt)
        except Exception as ex:
            peb_out["errors"].append("frame stability: %s: %s" % (type(ex).__name__, ex))
        for t in reg:
            st_ = (elem_results.get(t) or {}).get("stations")
            if st_:
                peb_out["stations"][str(t)] = st_
        peb_out["chains"] = _jsonable(_peb.get("chains"))
        peb_out["members"] = _jsonable(_peb.get("members"))
        peb_out["splices"] = _jsonable({str(k): v for k, v in (_peb.get("splices") or {}).items()})
        try:
            peb_out["tonnage"] = PC.tonnage(cfg, info0, length, role_of, _peb)
        except Exception as ex:
            peb_out["errors"].append("tonnage: %s: %s" % (type(ex).__name__, ex))
        # deliverables: reactions.csv, bom.csv, anchor_bolt_plan.svg, model.std (peb_outputs)
        import peb_outputs as PO
        peb_out["outputs"] = {}
        for nm_, fn_ in (("reactions", lambda: PO.write_reactions(cfg, outdir)),):
            try:
                peb_out["outputs"][nm_] = fn_()
            except Exception as ex:
                peb_out["errors"].append("%s: %s: %s" % (nm_, type(ex).__name__, ex))
        try:
            info0 = E.build(cfg, "PDelta")
            peb_out["outputs"]["bom"] = PO.write_bom(cfg, info0, length, outdir, pkg,
                                                      tonnage=peb_out.get("tonnage"))
            peb_out["outputs"]["anchor_bolt_plan"] = PO.write_anchor_plan(cfg, info0, outdir,
                                                                          peb_out["outputs"].get("reactions"))
            peb_out["outputs"]["staad"] = PO.write_staad(cfg, info0, os.path.join(job_dir, "model.std"),
                                                          {"load_combinations": [_combo_record(c) for c in cases]})
        except Exception as ex:
            peb_out["errors"].append("outputs: %s: %s" % (type(ex).__name__, ex))
        info0 = E.build(cfg, "PDelta")
        pkg["peb"] = peb_out

    # ---- composite floors (WP2.9) ----
    _blob = (str(cfg.get("floor_system", "")) + " " + str(cfg.get("notes", "")) + " " + str(cfg.get("arch", ""))).lower()
    if "composite" in _blob or cfg.get("composite") or cfg.get("composite_scope"):
        try:
            # H40: construction stage per floor-beam element and direction (role 'floor' only), with the bays
            # present beside each beam (edge beam: half a bay) and the element's own grade
            _bel = []
            for (t_, k_, s_, n1_, n2_) in info0["ele"]:
                if k_ == "beam":
                    c1_, c2_ = ops.nodeCoord(n1_), ops.nodeCoord(n2_)
                    _bel.append({"tag": t_, "section": s_, "role": role_of.get(t_),
                                 "dir": "X" if abs(c2_[0] - c1_[0]) >= abs(c2_[1] - c1_[1]) else "Y",
                                 "L_mm": length[t_], "c1": c1_, "c2": c2_,
                                 "grade": _member_input_record(cfg, t_, "beam", s_, n1_, n2_, length[t_],
                                                               role_of.get(t_)).get("grade")})
            try:
                _dmax = 1.5 * max(float(cfg["SX"]), float(cfg["SY"]))
            except Exception:
                _dmax = float("inf")
            for e_ in _bel:
                ax_, pr_ = (0, 1) if e_["dir"] == "X" else (1, 0)
                lo_, hi_ = sorted((e_["c1"][ax_], e_["c2"][ax_]))
                sides_ = set()
                for o_ in _bel:
                    if o_ is e_ or o_["dir"] != e_["dir"] or abs(o_["c1"][2] - e_["c1"][2]) > 1.0:
                        continue
                    olo_, ohi_ = sorted((o_["c1"][ax_], o_["c2"][ax_]))
                    if min(hi_, ohi_) - max(lo_, olo_) <= 1.0:
                        continue
                    dp_ = o_["c1"][pr_] - e_["c1"][pr_]
                    if 1.0 < abs(dp_) <= _dmax:
                        sides_.add(1 if dp_ > 0 else -1)
                e_["nb"] = len(sides_)
            _bel = [{k: v for k, v in e_.items() if k not in ("c1", "c2")} for e_ in _bel]
            pkg["composite_design"] = {"status": "evaluated", "chI_worksheet": CD.composite_design_record(cfg, pkg["members"], beam_elems=_bel),
                                       "note": "WP2.9: IS 11384 not in the corpus; scope per COMPOSITE_INDIA.md"}
            pkg["composite_design"]["blocks_complete"] = pkg["composite_design"]["chI_worksheet"].get("blocks_complete")
        except Exception as ex:
            pkg["composite_design"] = {"status": "error", "error": str(ex), "blocks_complete": True}

    # ---- seismic analysis record, combinations, drift, irregularity, W ----
    rsa = run.get("rsa")
    sa = {"method": run.get("method"), "esm_permitted": run.get("esm_permitted"),
          "esm_reasons": run.get("esm_reasons"), "rsa_used_in_demands": bool(rsa_el),
          "cite": "IS 1893 7.6 / 7.7.1 / 7.7.3 / 7.7.5"}
    if rsa:
        sa["scale"] = {d: {"VB_rsa_kN": round(rsa[d]["VB_rsa_N"] / 1e3, 2), "VBbar_kN": round(rsa[d]["VBbar_N"] / 1e3, 2),
                           "scale": round(rsa[d]["scale"], 4), "VB_scaled_kN": round(rsa[d]["VB_scaled_N"] / 1e3, 2),
                           "mass_participation": round(rsa[d]["mass_participation"], 4)} for d in ("X", "Y")}
        sa["modes"] = [{k: (round(v, 5) if isinstance(v, float) else v) for k, v in m_.items()} for m_ in rsa["modes"][:15]]
    pkg["seismic_analysis"] = sa
    pkg["load_combinations"] = [_combo_record(c) for c in cases]
    pkg["drift_table"] = []
    for d, rec in (run.get("drift") or {}).items():
        for i, x in enumerate(rec["drift"]):
            lim = (run.get("drift_limits") or [0.004] * len(rec["drift"]))[i]
            pkg["drift_table"].append({"storey": i + 1, "dir": d, "drift": round(x, 6), "limit": lim,
                                       "value": x, "dc": x / lim if lim else None, "ok": x <= lim,
                                       "clause": "IS 1893 7.11.1.1 (edges, 7.8.2 eccentricity, gamma 1.0)"})
    flex_d764 = None
    if flex_on:
        # X01: record of the Table 5(ii) flexible-diaphragm run (periods, base shears, envelope ratios, drift, 7.6.4)
        frec = {"trigger": flex_why, "clause": FD.T5II_CLAUSE + "; 7.7.5; 7.7.3.1; 7.6.4; 7.11.1.1",
                "cite": FD.T5II_QUOTE}
        if flex_note:
            frec["method_note"] = flex_note
        if flex is None:
            sa["flexible_diaphragm_engine_error"] = flex_err
            frec.update(status="not run", error=flex_err)
        else:
            st_ = flex["stiffness"]
            frec.update(status="run", basis="engine",
                        model=FD.MODEL_TEXT % ("2 x 2" if st_["mesh"] == 2 else "1 x 1"),
                        diaphragm_stiffness=_jsonable({k: v for k, v in st_.items() if k != "void_cells"}),
                        deck=_jsonable(flex["deck"]), n_modes=len(flex["modes"]),
                        periods_s=[round(m_["T"], 4) for m_ in flex["modes"][:12]],
                        periods_rigid_s=[round(m_["T"], 4) for m_ in (rsa or {}).get("modes", [])[:12]],
                        modes=[{k: (round(v, 5) if isinstance(v, float) else v) for k, v in m_.items()}
                               for m_ in flex["modes"][:15]],
                        base_shear={d: {"VB_rsa_kN": round(flex[d]["VB_rsa_N"] / 1e3, 2),
                                        "VBbar_kN": round(flex[d]["VBbar_N"] / 1e3, 2),
                                        "scale": round(flex[d]["scale"], 4),
                                        "VB_scaled_kN": round(flex[d]["VB_scaled_N"] / 1e3, 2),
                                        "rigid_VB_rsa_kN": round(rsa[d]["VB_rsa_N"] / 1e3, 2),
                                        "mass_participation": round(flex[d]["mass_participation"], 4)}
                                    for d in ("X", "Y")})
            chks = []
            for d in ("X", "Y"):
                mp_ = flex[d]["mass_participation"]
                chks.append({"name": "7.7.5.2 modal mass %s (flexible run)" % d, "value": round(mp_, 4), "limit": 0.90,
                             "dc": round(0.90 / mp_, 4) if mp_ > 0 else None, "ok": mp_ >= 0.90, "sense": ">=",
                             "clause": "IS 1893 7.7.5.2", "cite": "sum of modal masses >= 90 % of the seismic mass",
                             "source": "india_flexible_diaphragm.rsa_flexible"})
                vs, vb = flex[d]["VB_scaled_N"], flex[d]["VBbar_N"]
                chks.append({"name": "7.7.3.1 scaled base shear %s (flexible run)" % d, "value": round(vs / 1e3, 2),
                             "limit": round(vb / 1e3, 2), "dc": round(vb / vs, 4) if vs > 0 else None,
                             "ok": vs >= vb * 0.999, "sense": ">=", "clause": "IS 1893 7.7.3.1",
                             "cite": "force responses x V-bar_B / VB when VB < V-bar_B",
                             "source": "india_flexible_diaphragm.rsa_flexible"})
            frec["checks"] = chks
            if flex_env is not None:
                rofs = {frozenset((reg[t][2], reg[t][3])): role_of[t] for t in reg}
                frec["envelope"] = {"method": FD.ENVELOPE_TEXT, "n_cases": flex_env["n_cases"],
                                    "n_records": flex_env["n_records"],
                                    "n_components_flexible_governs_by_1pct": flex_env["n_flexible_governs"],
                                    "ratio_flexible_over_rigid_by_group": FD.group_ratios(
                                        flex_env["per_rigid"], flex_env["per_flex"], rofs, list(flex_env["per_flex"]))}
            try:
                sup = set(info0.get("moment_nodes") or set())
                for (t_, k_, s_, n1_, n2_) in info0["ele"]:
                    if k_ == "brace":
                        sup.update((n1_, n2_))
                fdr = FD.drift_and_764(cfg, run.get("eccentricity"), support_nodes=sup or None)
                flex_d764 = fdr
                frec["drift"] = {"basis": fdr["basis"], "flexible": _jsonable(fdr["drift"]),
                                 "rigid": {d: _jsonable((run.get("drift") or {}).get(d, {}).get("drift"))
                                           for d in fdr["drift"]}}
                for row in pkg["drift_table"]:
                    fv = (fdr["drift"].get(row["dir"]) or [None] * 999)[row["storey"] - 1]
                    row["drift_rigid"] = row["drift"]
                    row["drift_flexible"] = round(fv, 6) if fv is not None else None
                    if fv is not None and fv > row["value"]:
                        row.update(drift=round(fv, 6), value=fv, dc=fv / row["limit"] if row["limit"] else None,
                                   ok=fv <= row["limit"], governs="flexible-diaphragm run")
                    row["clause"] += "; worse of the rigid and flexible-diaphragm runs (Table 5(ii))"
            except Exception as ex:
                frec["drift_error"] = "%s: %s" % (type(ex).__name__, ex)
                chks.append({"name": "7.11.1.1 drift (flexible run)", "value": None, "limit": None, "dc": None,
                             "ok": None, "clause": "IS 1893 7.11.1.1 / Table 5(ii)", "cite": "flexible-run drift",
                             "reason": frec["drift_error"], "source": "india_flexible_diaphragm.drift_and_764"})
            sa["flexible_diaphragm_run"] = True
            sa["flexible_diaphragm_basis"] = "engine"
        sa["flexible_diaphragm"] = _jsonable(frec)
    pkg["unit_displacements"] = _unit_displacements(cfg, run)       # X04: per-level input of the multi-unit 7.11.3 driver
    pkg["irregularity"] = run.get("irregularity") or {"error": "irregularity screens not run"}
    # IS 1893 7.6.4 diaphragm classification (rigid: 7.8.2 torsion in the model; flexible: tributary distribution)
    try:
        import india_diaphragm as DIA
        d764 = dict(cfg.get("diaphragm_7_6_4") or {})
        d764.setdefault("declared", str(cfg.get("diaphragm") or "rigid").lower())
        d764.setdefault("plan_aspect_ratio", max(cfg["NX"] * cfg["SX"], cfg["NY"] * cfg["SY"]) /
                        max(min(cfg["NX"] * cfg["SX"], cfg["NY"] * cfg["SY"]), 1.0))
        rec764 = DIA.classify_7_6_4(**d764)
        rec764["model"] = "rigid diaphragm constraint + 7.8.2 eccentricity" if not rec764.get("flexible") else \
            "tributary-width storey-shear distribution to the lateral lines (no diaphragm torsion)"
        _flv = DIA.flexible_levels(cfg)
        if cfg.get("diaphragm_by_level"):
            # GOLD-COLL: per-level labels (e.g. a composite podium rigid under flexible CFS floors)
            rec764["declared_by_level"] = {str(k): v for k, v in sorted(DIA.diaphragm_labels(cfg)[0].items())}
            if _flv and not rec764.get("flexible"):
                rec764["model"] += ("; levels %s declared flexible: tributary-width distribution to the lateral "
                                    "lines" % sorted(_flv))
        if rec764.get("flexible") or _flv:
            rec764["line_shears"] = _jsonable(DIA.flexible_diaphragm_line_shears(cfg, "EQ"))
        pkg["diaphragm_7_6_4"] = rec764
    except Exception as ex:
        pkg["diaphragm_7_6_4"] = {"clause": "IS 1893 (Part 1):2016 7.6.4", "ok": None, "error": str(ex)}
    if flex_d764:
        # X01: per-level in-plane deformation from the chord vs the average displacement of the entire diaphragm
        # (7.6.4 literal; the storey-drift ratio is informative only) measured on the flexible-diaphragm run (record)
        pkg["diaphragm_7_6_4"]["flexible_run"] = {"levels": _jsonable(flex_d764["d764"]), "cite": FD.Q_7_6_4,
                                                  "basis": flex_d764["basis_7_6_4"],
                                                  "ratio_basis": FD.RATIO_BASIS, "fig6_note": FD.FIG6_NOTE,
                                                  "source": "india_flexible_diaphragm.drift_and_764 (Table 5(ii) run)"}
    # AUD-3: the 7.6.4 record reports what the analysis found (flexible when any level's literal ratio > 1.2), the declared
    # label kept beside it; a contradiction is a non-blocking warning (consistency.package_warnings)
    try:
        import india_diaphragm as DIA
        DIA.reconcile_7_6_4(pkg["diaphragm_7_6_4"], (flex_d764 or {}).get("d764"),
                            declared=str(cfg.get("diaphragm") or "rigid").lower(),
                            declared_by_level=(DIA.diaphragm_labels(cfg)[0] if cfg.get("diaphragm_by_level")
                                               else None))
    except Exception as ex:
        pkg["diaphragm_7_6_4"]["reconcile_error"] = str(ex)
    # IS 875 (Part 4):2021 4.4 ponding screen for long-span flat roofs (WP6-fix): the job declares the roof slope,
    # the governing span and the mid-span deflection under the impounded rain / snow load (transparent formula
    # in cfg['ponding']); india_loads.ponding_screen_4_4 records the engineering-practice screen and its verdict
    if cfg.get("ponding"):
        try:
            pin = dict(cfg["ponding"])
            rec_p = IL.ponding_screen_4_4(span_mm=float(pin["span_mm"]), delta_snow_mm=float(pin["delta_mm"]),
                                          roof_slope=pin.get("roof_slope"), end_drainage=bool(pin.get("end_drainage", True)))
            rec_p["inputs"] = _jsonable(pin)
            pkg["ponding"] = rec_p
        except Exception as ex:
            pkg["ponding"] = {"clause": "IS 875 (Part 4):2021 4.4", "ok": None, "error": str(ex)}
    if (pkg["irregularity"].get("reentrant") or {}).get("irregular"):
        _sa = pkg["seismic_analysis"]
        _sa["reentrant_flexible_required"] = True
        # H01: never from a cfg flag.  True only when (a) an engine flexible-diaphragm run recorded it in
        # pkg['seismic_analysis'] (flexible_diaphragm_run True + basis 'engine', set by the X01 run above) or (b) a
        # complete EOR record cfg['flexible_diaphragm_eor'] = {analysis_ref, results, source, cite}.
        if not (_sa.get("flexible_diaphragm_run") is True and _sa.get("flexible_diaphragm_basis") == "engine"):
            _feor, _fmiss = G.flexible_diaphragm_eor(cfg)
            _sa["flexible_diaphragm_run"] = _feor is not None
            if _feor is not None:
                _sa["flexible_diaphragm_basis"] = "EOR-documented"
                _sa["flexible_diaphragm_eor"] = _jsonable(_feor)
            else:
                _sa.pop("flexible_diaphragm_basis", None)
                if _fmiss:
                    _sa["flexible_diaphragm_eor_missing"] = _fmiss
            if cfg.get("_flexible_diaphragm_run"):
                _sa["flexible_diaphragm_note"] = ("cfg['_flexible_diaphragm_run'] is not evidence of the Table 5(ii) "
                                                  "analysis and is ignored (H01)")
    plan = cfg.get("load_plan") or {}
    ss = plan.get("seismic_summary") or {}
    pkg["seismic_calc"] = {"system": cfg.get("system"), "R": G.declared_R(cfg), "Z": ss.get("Z"), "I": G.importance_of(cfg),
                           "zone": G.zone_of(cfg), "W_engine_kN": round(sum(E.floor_w(cfg, k) for k in range(1, NFlev + 1)) / 1e3, 1),
                           "W_design_kN": ss.get("W_kN"),
                           "W_by_floor_engine_kN": [round(E.floor_w(cfg, k) / 1e3, 1) for k in range(1, NFlev + 1)]}
    # H43: the whole load plan (wind / gravity summaries, member_wind, retrieval, ...) minus the bulky story-force arrays
    pkg["load_plan"] = _jsonable({k: v for k, v in plan.items() if k != "story_forces"})
    pkg["load_plan"]["seismic_summary"] = ss
    pkg["load_plan"]["story_forces_keys"] = sorted((plan.get("story_forces") or {}).keys()) \
        if isinstance(plan.get("story_forces"), dict) else None
    if cfg.get("vibration_screen"):
        pkg["vibration_screen"] = _jsonable(cfg["vibration_screen"])     # H31: structured footfall screen record
    pkg["zero_demand_elements"] = zero
    pkg["beam_deflection"] = run.get("beam_deflection_rows")
    pkg["gates"] = {k: bool(v) for k, v in (run.get("chk") or {}).items()}
    if cfg.get("crane") or cfg.get("cranes"):
        try:
            gd = IL.gantry_girder_demands(cfg)
            pkg["gantry_girder"] = {"demands": _jsonable(gd), "section": (IL._crane_def(cfg).get("gantry_section")),
                                    "note": "IS 800 checks: LTB with the declared restraint, top-flange surge, web "
                                            "bearing / buckling under the wheel, Table 6 deflections, Section 13 fatigue"}
            pkg["gantry_girder"].update(_jsonable(gantry_girder_checks(cfg, gd)))
        except Exception as ex:
            pkg["gantry_girder"] = {"error": str(ex), "checks": [], "DC": None}
        pkg["crane_sway"] = _jsonable(run.get("crane_sway"))
    pkg["wind_serviceability"] = _jsonable(run.get("wind_serviceability"))     # IS 800 Table 6 wind sway, every job (H43)
    if (sinfo or {}).get("erection"):          # X07: erection-sequence assumption (braces after the dead load)
        pkg["erection_sequence"] = _jsonable(sinfo["erection"])
    if ((plan.get("wind_summary") or {}).get("across_wind")):
        try:                                   # X05: IS 875-3 10.3 across-wind patterns + 10.4 rows actually used
            import india_combos as _IC
            _awp = _IC.across_wind_patterns(plan, cfg)
            pkg["across_wind"] = _jsonable({"evaluated": _awp["evaluated"], "reason": _awp.get("reason"),
                                            "patterns": _awp["summary"], "resolved": _awp.get("resolved"),
                                            "n_combinations": sum(1 for c in cases if "across_wind" in
                                                                  ((getattr(c, "meta", {}) or {}).get("tags") or [])),
                                            "cite": _IC.ACROSS_10_4_CITE})
        except Exception as ex:
            pkg["across_wind"] = {"evaluated": None, "error": str(ex)}
    pkg["_coll_added"] = {str(t): round(v, 1) for t, v in coll_added.items()}
    pkg["_coll_error"] = coll_error; pkg["_coll_amp"] = amp1223
    pkg["_coll_x01"] = per_flex is not None
    for hook in (_collector_demands, _secondary_member_demands, _deformation_compatibility):
        try:
            hook(cfg, pkg, run, envt, reg)
        except Exception as ex:
            pkg.setdefault("hook_errors", []).append("%s: %s" % (hook.__name__, ex))
    _flexible_over_rigid(cfg, pkg)
    pkg["provenance"] = provenance_record(job_dir)
    json.dump(cfg_snapshot(cfg), open(os.path.join(outdir, "cfg_snapshot.json"), "w"), indent=1, default=str)
    if edition == "2026":
        from is800_edition import analysis_review
        pkg["edition_review"] = REVIEW
        from is800_edition import translate_clauses
        translate_clauses(pkg)       # S13: 2007 labels of rules carried unchanged into 2026 get their 2026 numbers
        pkg["is800_2026_analysis"] = analysis_review(cfg, cases)
        if any("14.1.2.1" in flag for res in elem_results.values() for flag in res.get("flags", [])):
            pkg["compression_equation_review"] = (
                "14.1.2.1 prints a plus under the radical; Table 8 gives different factors. "
                "Compression members use the lower, printed-equation resistance.")
    st = G.design_status(cfg, pkg, job_dir=job_dir)
    pkg["design_status"] = G.status_record(st)      # RR-BUG-4: ordered by class, element rows grouped, no class dropped
    json.dump(_jsonable(pkg), open(os.path.join(outdir, "calc_package.json"), "w"), indent=1)

    # ---- member_demands.md / connection_demands.csv / design_report.md ----
    with open(os.path.join(outdir, "member_demands.md"), "w") as f:
        f.write("# %s - member demands and IS 800 checks (N-mm engine, kN / kN-m display)\n\n" % name)
        seismic_clause = "18.2.3" if edition == "2026" else "12.2.3"
        f.write("Combinations: %d (IS 800:%s Table 4 / IS 1893 6.3 / IS 800:%s %s). Analysis: %s.\n\n"
                % (len(cases), edition, edition, seismic_clause, run.get("method")))
        f.write("| role | section | n | governing combo | P_comp (kN) | P_tens (kN) | M_maj (kN-m) | M_min (kN-m) | V (kN) | D/C |\n")
        f.write("|---|---|---:|---|---:|---:|---:|---:|---:|---:|\n")
        for m_ in pkg["members"]:
            i_ = m_["inputs"]
            f.write("| %s | %s | %d | %s | %.1f | %.1f | %.1f | %.1f | %.1f | %s |\n"
                    % (i_["role"], i_["section"], i_["n_elements"], i_["governing_combo"], i_["P_comp_N"] / 1e3,
                       i_["P_tens_N"] / 1e3, i_["Mz_Nmm"] / 1e6, i_["My_Nmm"] / 1e6, i_["V_N"] / 1e3,
                       ("%.3f" % m_["DC"]) if isinstance(m_.get("DC"), (int, float)) else "not evaluated"))
    with open(os.path.join(outdir, "connection_demands.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["connection", "type", "demand (N, N-mm)"])
        for c in pkg["connections"]:
            w.writerow([c["id"], c["type"], json.dumps(c["demand"])])
    with open(os.path.join(outdir, "design_report.md"), "w", encoding="utf-8") as f:
        response = G.resolve_system_R(cfg)
        f.write("# %s - demand and check summary\n\nSystem %s, R_x %s and R_y %s (%s). %d storeys, %s analysis.\n\n"
                % (name, cfg.get("system"), response["R_x"], response["R_y"], response["cite"] or response["basis"],
                   NFlev, run.get("method")))
        f.write("Status (india_seismic_gates.design_status): **%s** (%d reasons).\n" % (st["status"], len(st["reasons"])))
        if edition == "2026":
            f.write("\nIS 800:2026. " + REVIEW + "\n")
    print("[%s] %d combinations, %d elements, %s -> demands + IS 800 checks written; status %s"
          % (name, len(cases), len(reg), run.get("method"), st["status"]))
    return {"members": len(reg), "combos": len(cases), "outdir": outdir, "status": st["status"]}


def _mf_conn_clause(cfg):
    """H44 (HR-B-14): moment-frame connection clause -- OMF IS 800 12.10.2, SMF 12.11.2."""
    import india_is800_s12 as _S12
    return "12.10.2" if _S12.normalize_system(cfg.get("system")) == "OMF" else "12.11.2"


def _mf_conn_label(cfg, cid, c):
    """Connection row name built from the check's own clause (fallback: the system's 12.10.2 / 12.11.2)."""
    lab = str(c.get("clause") or ("IS 800:2007 " + _mf_conn_clause(cfg))).replace("IS 800:2007", "IS 800").strip()
    return "%s %s (joint %s)" % (lab, cid, c.get("member"))


def _governing_result(res):
    """H43 (HR-C-08): the member result without the per-combination list, but keeping the governing combination's
    check record (incl. the LTB Md / chi_LT / lambda_LT that live only in per_combo)."""
    out = {k: v for k, v in res.items() if k != "per_combo"}
    pcs = res.get("per_combo")
    gc = res.get("interaction_governing_combo") or res.get("governing_combo")   # RR-BUG-5: the 9.3 record
    gov = None
    if isinstance(pcs, dict):
        gov = pcs.get(gc)
        if gov is not None and not isinstance(gov, dict):
            gov = None
        if gov is not None:
            gov = dict(gov, combo=gc)
    elif isinstance(pcs, list):
        cand = [p for p in pcs if isinstance(p, dict)]
        gov = next((p for p in cand if gc is not None and (p.get("combo") == gc or p.get("label") == gc)), None)
        if gov is None and cand:
            gov = max(cand, key=lambda p: p.get("dc") if isinstance(p.get("dc"), (int, float)) else -1)
    if gov is not None:
        out["governing_combo_record"] = gov
        ltb = [c for c in (gov.get("checks") or []) if isinstance(c, dict) and c.get("Mdz_LTB_Nmm") is not None]
        if ltb:
            g = max(ltb, key=lambda c: c.get("dc") if isinstance(c.get("dc"), (int, float)) else -1)
            out["governing_ltb"] = {k: g.get(k) for k in ("moment_sign", "LLT_mm", "Mdz_LTB_Nmm", "chi_LT",
                                                         "lambda_LT", "dc")}
            out["governing_ltb"]["combo"] = gov.get("combo")
            out["governing_ltb"]["clause"] = g.get("cite") if res.get("is800_edition") == "2026" else "IS 800:2007 8.2.2 (LTB) in the 9.3 interaction"
    return _jsonable(out)


def _collector_demands(cfg, pkg, run, envt, reg):
    """WP2.6: collector / chord rows (india_diaphragm); the forces were already added to the beam
    records before the member checks."""
    from india_diaphragm import collector_demands
    rows = collector_demands(cfg, run, reg, x01_flexible=bool(pkg.get("_coll_x01")))
    pkg["collectors"] = {"rows": rows, "applied_to_member_checks": bool(pkg.get("_coll_added")),
                         "n_beams_with_axial": len(pkg.get("_coll_added") or {}),
                         "basis_12_2_3": pkg.get("_coll_amp"), "error": pkg.get("_coll_error"),
                         "cite": "india_diaphragm (equilibrium of the analysed model); IS 800 9.3"}
    try:                                    # GOLD-COLL: per-level diaphragm labels, flexible-collector basis
        import india_diaphragm as DIA
        labels, _errs = DIA.diaphragm_labels(cfg)
        flex = sorted(k for k, v in labels.items() if v == "flexible")
        if flex:
            pkg["collectors"].update(
                flexible_levels=flex, flexible_basis=DIA.CITE_FLEX_COLL,
                upper_bound_lines=[r for r in rows if r.get("upper_bound")] and sorted(
                    {(r["dir"], r["level"], r["line"]) for r in rows if r.get("upper_bound")}),
                x01_flexible_case=(DIA.X01_COLLECTOR_NOTE if pkg.get("_coll_x01") else None))
        if cfg.get("diaphragm_by_level"):
            pkg["collectors"]["diaphragm_by_level"] = {str(k): v for k, v in sorted(labels.items())}
    except Exception as ex:
        pkg["collectors"]["labels_error"] = str(ex)
    for k in ("_coll_added", "_coll_error", "_coll_amp", "_coll_x01"):
        pkg.pop(k, None)


def _secondary_member_demands(cfg, pkg, run, envt, reg):
    """WP2.7 secondary members (joists / purlins / girts) -- simple-span demands per combination + the
    IS 800 checks (WP6-fix: the demand-only record blocked COMPLETE for every job that declared them).
    2026-12 (owner decision, D-T5 rewritten): the PEB purlins and girts (cfg['peb_secondary']) are positioned only;
    their design is by others.  Their records go to pkg['secondary_by_others'] (listed in the report as by-others
    scope), never to pkg['secondary_members'] (the designed records that the design status reads)."""
    sec = cfg.get("secondary_members") or []
    peb_sec = cfg.get("peb_secondary") or []
    if peb_sec:
        pkg["secondary_by_others"] = [peb_secondary_record(cfg, r_) for r_ in peb_sec]
    if not sec:
        return
    out = []
    for s_ in sec:
        if str(s_.get("kind") or "").lower() == "strut":
            out.append(secondary_strut_checks(cfg, s_))            # declared compression member (lean-to column, WP6-fix)
            continue
        rec = secondary_member_demand(cfg, s_)
        rec.update(secondary_member_checks(cfg, s_, rec))
        out.append(rec)
    pkg["secondary_members"] = out


BY_OTHERS_BASIS = "by others (manufacturer load-span tables)"
BY_OTHERS_RESTRAINT = ("the restraint the purlins / girts (and the fly braces) give the frame flanges at their "
                       "declared positions is an assumption of the frame design (IS 800 8.3.2 LTB lengths, owner ruling D-T1), "
                       "to be confirmed by the purlin / girt designer")


def peb_secondary_record(cfg, r_):
    """PEB purlin / girt (owner decision 2026-12, D-T5 rewritten): positioned at the declared spacing with the declared
    section; its design is by others (manufacturer load-span tables).  No check, no D/C, no pass / fail: the record says
    what is positioned, its nominal mass (in the take-off as 'secondary - by others (nominal)', outside the designed
    kg/m2) and that its restraint of the frame is an assumption for the purlin / girt designer to confirm.
    cfg['peb_secondary'] = [{id, kind, section, span_mm, spacing_mm, continuity, mass_kg, ...}].  A record of a job
    made before 2026-12 may still carry the CFS engine's check rows ('checks') and result file ('file', 'sha256'):
    they are ignored (the file is not read) and the record says so."""
    rec = {"id": r_.get("id"), "kind": r_.get("kind"), "section": r_.get("section"),
           "span_mm": r_.get("span_mm"), "spacing_mm": r_.get("spacing_mm"), "continuity": r_.get("continuity"),
           "mass_kg": r_.get("mass_kg"), "mass_basis": "nominal, from the declared section and layout",
           "design": "by others", "design_basis": BY_OTHERS_BASIS, "by_others": True,
           "restraint_assumption": BY_OTHERS_RESTRAINT}
    legacy = [k for k in ("checks", "file", "sha256", "limit_state", "DC") if r_.get(k)]
    if legacy or "CFS" in str(r_.get("design_basis") or "") or "IS 801" in str(r_.get("design_basis") or ""):
        rec["note"] = ("legacy CFS-engine design data in cfg['peb_secondary'] (%s) ignored: the purlins and girts are "
                       "by others" % (", ".join(legacy) or "design_basis"))
    return rec


def secondary_strut_checks(cfg, s_):
    """IS 800 7.1.2 check of a declared secondary compression member (e.g. the columns of an attached lean-to whose
    beams are secondary members): {kind: 'strut', id, section, L_mm, Kz, Ky, demands: [{combo, P_N, M_Nmm?}],
    basis} -- the factored axial demands come from the job script (transparent formula in `basis`)."""
    import india_is800 as I8
    sec = s_.get("section")
    L = float(s_["L_mm"])
    # PEB (2026-10): optional LLT_mm -- the lateral-torsional buckling length between restraints of a strut that also
    # carries bending (e.g. a gable rafter acting as the roof-girder chord, its top flange held by the purlins)
    llt = float(s_.get("LLT_mm") or L)
    mem = {"id": s_.get("id"), "section": sec, "grade": s_.get("grade") or cfg.get("steel_grade"), "role": "column",
           "L_mm": L, "Kz": float(s_.get("Kz") or 1.0), "Ky": float(s_.get("Ky") or 1.0), "LLT_sag_mm": llt, "LLT_hog_mm": llt,
           "process": s_.get("process")}
    # MSME (2026-10): an angle strut (roof bracing) -- pin-ended, axial only: the single-angle end condition (7.5.1.2) and
    # the end-connection tension inputs (6.3.3 / 6.4.1) pass through to the axial check
    for k_ in ("angle_connection", "tension_inputs", "axial_only", "support_stiffeners"):   # 2026: 15.4.2.2(a)
        if s_.get(k_) is not None:
            mem[k_] = s_[k_]
    cf = [{"combo": d["combo"], "P_N": abs(float(d["P_N"])), "Mz_i_Nmm": float(d.get("M_Nmm") or 0.0), "Mz_j_Nmm": 0.0,
           "Mz_mid_Nmm": 0.0, "My_i_Nmm": 0.0, "My_j_Nmm": 0.0, "Vy_N": abs(float(d.get("V_N") or 0.0)), "Vz_N": 0.0}
          for d in (s_.get("demands") or [])]                     # PEB (2026-10): optional V_N (e.g. a crane bracket)
    try:
        res = I8.member_check_is800(mem, cf, cfg=cfg)
    except Exception as ex:
        res = {"found": False, "ok": None, "dc": None, "reason": "member_check_is800 failed: %s" % ex}
    rows = _check_rows(res)
    dcs = [c["dc"] for c in rows if isinstance(c.get("dc"), (int, float))]
    return {"id": s_.get("id"), "kind": "strut", "section": sec, "L_mm": L, "demands": s_.get("demands"), "basis": s_.get("basis"),
            "check": "india_is800.member_check_is800 (7.1.2 compression, 9.3 with the declared end moment, Table 3 KL/r)",
            "checks": rows, "DC": (max(dcs) if dcs and all(isinstance(c.get("dc"), (int, float)) for c in rows) else None),
            "member_result": _jsonable({k: v for k, v in (res or {}).items() if k != "per_combo"})}


def secondary_member_demand(cfg, s_):
    """{id, section, span_mm, spacing_mm, level ('floor'|'roof'), wind_uplift_kNm2?, D_kNm2?, L_kNm2?,
    snow_kNm2?, extra_cases[{label, w_kNm2}]?} -> simple-span demands per combination for the IS 800 check
    (sagging LTB restrained by the deck, hogging / uplift needs the fly-brace / sag-rod spacing)."""
    roof = s_.get("level") == "roof"
    D = float(s_["D_kNm2"]) if s_.get("D_kNm2") is not None else float(cfg.get("D_roof" if roof else "D_floor") or 0.0)
    if s_.get("L_kNm2") is not None:
        Lp = float(s_["L_kNm2"])
    else:
        Lp = float(cfg.get("Lr") or 0.0) if roof else (float(cfg.get("L_floor") or 0.0) +
                                                        float(cfg.get("partition_load_kNm2") or 0.0))
    S_ = float(s_["snow_kNm2"]) if s_.get("snow_kNm2") is not None else (float(cfg.get("snow") or 0.0) if roof else 0.0)
    sp = float(s_["spacing_mm"]); L = float(s_["span_mm"])
    try:
        A_sw = float(S.props(s_["section"])["A"]) if s_.get("section") else 0.0
    except Exception:
        A_sw = 0.0
    from static_model import STEEL_UNIT_WEIGHT_N_PER_MM3 as _SW
    wsw = A_sw * _SW                                              # N/mm self-weight
    up = float(s_.get("wind_uplift_kNm2") or 0.0)
    cases = [("1.5DL+1.5LL", 1.5, 1.5, 0.0, 0.0)]
    if S_ > 0:
        cases.append(("1.5DL+1.5SL", 1.5, 0.0, 1.5, 0.0))
    if up > 0:
        cases.append(("0.9DL+1.5WL(uplift)", 0.9, 0.0, 0.0, 1.5))
    rows = []
    Dn = E.roof_nonpermanent_kNm2(cfg) if (roof and s_.get("D_kNm2") is None) else 0.0   # first wave item 5
    for lab, fD, fL, fS, fW in cases:
        wv = (fD * D + E.nonpermanent_factor(fD) * Dn + fL * Lp + fS * S_ - fW * up) * sp / 1000.0 + fD * wsw
        rows.append({"combo": lab, "w_N_per_mm": round(wv, 3), "M_Nmm": round(wv * L * L / 8.0, 1),
                     "V_N": round(abs(wv) * L / 2.0, 1), "sign": "sagging" if wv >= 0 else "hogging"})
    for ex in (s_.get("extra_cases") or []):                    # e.g. IS 875-4 5.2.4 drift snow on a lean-to
        wv = float(ex["w_kNm2"]) * sp / 1000.0 + float(ex.get("fD", 1.5)) * wsw
        rows.append({"combo": ex["label"], "w_N_per_mm": round(wv, 3), "M_Nmm": round(wv * L * L / 8.0, 1),
                     "V_N": round(abs(wv) * L / 2.0, 1), "sign": "sagging" if wv >= 0 else "hogging",
                     "cite": ex.get("cite")})
    return {"id": s_.get("id"), "section": s_.get("section"), "span_mm": L, "spacing_mm": sp, "level": s_.get("level"),
            "loads_kNm2": {"D": D, "D_collateral_pv": Dn, "L": Lp, "S": S_, "wind_uplift": up}, "self_weight_N_per_mm": round(wsw, 4),
            "demands": rows, "check": "india_is800.member_check_is800 with LLT_sag = deck restraint, "
                                      "LLT_hog = fly-brace spacing (IS 800 8.2.2)"}


def _sls_deflection_row(cfg, s_, L, w_service_N_per_mm, sec, key_default):
    """IS 800 Table 6 deflection of a simply supported secondary member under the service load."""
    A, Ix, Iy, J = E.Ipack(sec)
    delta = 5.0 * w_service_N_per_mm * L ** 4 / (384.0 * E.E * Ix)
    key = s_.get("deflection_key") or key_default
    div = float(IL.IS800_TABLE6[key])
    lim = L / div
    return {"name": "IS 800 Table 6 deflection (%s, span/%d)" % (key, int(div)), "value": round(delta, 2),
            "limit": round(lim, 2), "dc": delta / lim, "ok": delta <= lim, "clause": "IS 800:2007 5.6.1 / Table 6",
            "cite": IL.IS800_TABLE6_CITE, "source": "design_pipeline._sls_deflection_row (5 w L^4 / 384 E I)"}


def secondary_member_checks(cfg, s_, rec):
    """IS 800 member check of a declared secondary member (purlin / girt / joist / filler beam / lean-to beam)
    from its simple-span demands: 8.2.2 LTB with LLT_sag (deck / sheeting restraint) and LLT_hog (fly braces
    or sag rods), shear 8.4, Table 6 deflection under the service imposed / snow / wind load."""
    sec = s_.get("section")
    if not sec:
        return {"checks": [{"name": "IS 800 member check", "value": None, "limit": None, "dc": None, "ok": None,
                            "found": False, "reason": "secondary member has no section"}], "DC": None}
    L = float(s_["span_mm"])
    mem = {"id": s_.get("id"), "section": sec, "grade": s_.get("grade") or cfg.get("steel_grade"), "role": "beam",
           "L_mm": L, "Kz": 1.0, "Ky": 1.0, "LLT_sag_mm": float(s_.get("LLT_sag_mm") or L),
           "LLT_hog_mm": float(s_.get("LLT_hog_mm") or L), "process": s_.get("process")}
    if s_.get("support_stiffeners") is not None:           # IS 800:2026 15.4.2.2(a) declaration
        mem["support_stiffeners"] = s_["support_stiffeners"]
    cf = []
    for r in rec["demands"]:
        M = float(r["M_Nmm"])
        cf.append({"combo": r["combo"], "P_N": 0.0, "Mz_i_Nmm": 0.0, "Mz_j_Nmm": 0.0, "Mz_mid_Nmm": M,
                   "My_i_Nmm": 0.0, "My_j_Nmm": 0.0, "Vy_N": float(r["V_N"]), "Vz_N": 0.0})
    try:
        import india_is800 as I8
        res = I8.member_check_is800(mem, cf, cfg=cfg)
    except Exception as ex:
        res = {"found": False, "ok": None, "dc": None, "reason": "member_check_is800 failed: %s" % ex}
    rows = _check_rows(res)
    # service deflection: imposed (or snow) load only, IS 800 Table 6
    sp = float(s_["spacing_mm"])
    lo = rec["loads_kNm2"]
    w_sls = max(lo["L"], lo["S"]) * sp / 1000.0
    for ex in (s_.get("extra_cases") or []):
        if ex.get("service_w_kNm2") is not None:
            w_sls = max(w_sls, float(ex["service_w_kNm2"]) * sp / 1000.0)
    if w_sls > 0:
        key = "purlin_girt_elastic" if s_.get("level") == "roof" else "floor_roof_live_cracking"
        rows.append(_sls_deflection_row(cfg, s_, L, w_sls, sec, key))
    dcs = [c["dc"] for c in rows if isinstance(c.get("dc"), (int, float))]
    return {"checks": rows, "DC": (max(dcs) if dcs and all(isinstance(c.get("dc"), (int, float)) for c in rows) else None),
            "member_result": _jsonable({k: v for k, v in (res or {}).items() if k != "per_combo"}),
            "LLT_sag_mm": mem["LLT_sag_mm"], "LLT_hog_mm": mem["LLT_hog_mm"]}


def gantry_girder_checks(cfg, gd):
    """IS 800 checks of the declared gantry girder (cfg['crane']['gantry_section'], 'gantry_LLT_mm' = spacing of
    the compression-flange lateral restraints, 'gantry_grade'): 8.2.2 LTB on the vertical moment (crane vertical
    load with the 6.3(a) impact + self-weight, IS 800 Table 4 DL+LL+CL factor 1.5), surge on the top flange
    (9.3.1.1 biaxial, surge moment resisted by the top flange alone -> checked against Mdy/2, and the linear sum
    with the LTB moment as the conservative practice bound), 8.4 shear, 8.7.4 web bearing and 8.7.3.1 web
    buckling under the wheel (stiff bearing = rail foot + 2 x flange thickness at 45 deg), Table 6 vertical
    deflection span/750 (static wheel loads, no impact) and 10 mm lateral / span/400.  IS 800 Section 13 fatigue:
    stress range at the bottom flange under the static wheel loads vs the detail category's fatigue strength at
    the EOR-declared cycle count (cfg['crane']['fatigue'] = {detail_category_MPa, cycles, cite})."""
    import india_is800 as I8
    cr = IL._crane_def(cfg)
    sec = cr.get("gantry_section")
    if not sec:
        return {"checks": [{"name": "gantry girder", "value": None, "limit": None, "dc": None, "ok": None, "found": False,
                            "reason": "cfg['crane']['gantry_section'] not declared"}], "DC": None}
    p = S.props(sec)
    grade = cr.get("gantry_grade") or cfg.get("steel_grade")
    mat = I8.material_for_section(p, grade)
    fy = mat.get("fy_MPa")
    L = float(cr["gantry_span_mm"])
    LLT = float(cr.get("gantry_LLT_mm") or L)
    from static_model import STEEL_UNIT_WEIGHT_N_PER_MM3 as _SW
    wsw = float(p["A"]) * _SW + float(cr.get("rail_weight_N_per_mm") or 0.0)
    Msw = wsw * L * L / 8.0; Vsw = wsw * L / 2.0
    fC = 1.5; fD = 1.5                                            # IS 800 Table 4 DL+LL+CL (CL leading): 1.5 / 1.5
    Mz = fD * Msw + fC * gd["M_vertical_Nmm"]
    My = fC * gd["M_surge_Nmm"]
    V = fD * Vsw + fC * gd["V_vertical_N"]
    mem = {"id": "gantry", "section": sec, "grade": grade, "role": "beam", "L_mm": L, "Kz": 1.0, "Ky": 1.0,
           "LLT_sag_mm": LLT, "LLT_hog_mm": L}
    cap = cr.get("top_flange_cap") or {}                          # EOR-declared surge system on the top flange
    # (e.g. channel cap / surge girder): {Iy_mm4, Zpy_mm3, cite} -> lateral stiffness and surge capacity of the
    # capped flange replace the bare top flange (Iy/2, Mdy/2)
    cf = [{"combo": "1.5DL+1.5CL(vertical+impact+surge)", "P_N": 0.0, "Mz_i_Nmm": 0.0, "Mz_j_Nmm": 0.0, "Mz_mid_Nmm": Mz,
           "My_i_Nmm": 0.0 if cap.get("Zpy_mm3") else 2.0 * My, "My_j_Nmm": 0.0 if cap.get("Zpy_mm3") else 2.0 * My, "Vy_N": V, "Vz_N": 0.0}]
    res = I8.member_check_is800(mem, cf, cfg=cfg)                  # 2 x My: bare top flange alone (Mdy/2)
    rows = _check_rows(res)
    caps = res.get("capacities") or {}
    Mdz_ltb = None
    Mdy = (caps.get("Mdy") or {}).get("Md_Nmm")
    for pc in res.get("per_combo") or []:
        for c in pc.get("checks") or []:
            if c.get("Mdz_LTB_Nmm"):
                Mdz_ltb = c["Mdz_LTB_Nmm"]
                Mdy = c.get("Mdy_Nmm", Mdy)
    fourth_revision = res.get("is800_edition") == "2026"
    surge_clause = "IS 800:2026 15.2.2 + 16.3" if fourth_revision else "IS 800:2007 8.2.2 + 9.3.1.1"
    cap_fy = res.get("fy_MPa") if fourth_revision else fy
    if cap.get("Zpy_mm3") and cap_fy:
        Mdy_top = float(cap["Zpy_mm3"]) * cap_fy / 1.10
        top_note = "capped top flange (%s): Mdy_top = Zpy fy / gamma_m0 = %.1f kN-m" % (cap.get("cite"), Mdy_top / 1e6)
    else:
        Mdy_top = 0.5 * Mdy if Mdy else None
        top_note = "bare top flange alone (Mdy/2)"
    if Mdz_ltb and Mdz_ltb > 0 and Mdy_top and Mdy_top > 0:
        lin = Mz / Mdz_ltb + My / Mdy_top
        rows.append({"name": "gantry biaxial: Mz/Mdz(LTB, LLT %.0f mm) + M_surge/Mdy_top (%s)" % (LLT, top_note),
                     "value": round(lin, 4), "limit": 1.0, "dc": lin, "ok": lin <= 1.0,
                     "Mdz_LTB_Nmm": Mdz_ltb, "Mdy_top_Nmm": Mdy_top,
                     "clause": surge_clause + " (linear sum, conservative practice bound)",
                     "cite": "top flange resists the surge alone; LTB moment capacity for the restraint spacing declared",
                     "source": "design_pipeline.gantry_girder_checks"})
    elif fourth_revision:
        rows.append({"name": "gantry biaxial: major-axis LTB and top-flange surge", "found": False,
                     "value": None, "limit": 1.0, "dc": None, "ok": None, "clause": surge_clause,
                     "reason": res.get("reason") or "Positive major-axis LTB and top-flange bending resistances required."})
    # web bearing (8.7.4) and web buckling (8.7.3.1) under one wheel with impact, factored
    W = fC * gd["wheel_load_with_impact_N"]
    tw, tf, d = float(p["tw"]), float(p["tf"]), float(p["d"])
    b1 = float(cr.get("rail_foot_mm") or 0.0)
    n2 = 2.5 * (tf + float(p.get("R1") or p.get("r1") or 0.0))          # 8.7.4: 1:2.5 dispersion through the flange
    Fw_bearing = (b1 + 2.0 * n2) * tw * fy / 1.10
    rows.append({"name": "gantry web bearing under the wheel (8.7.4, b1 = rail foot %.0f mm)" % b1, "value": round(W, 1),
                 "limit": round(Fw_bearing, 1), "dc": W / Fw_bearing, "ok": W <= Fw_bearing, "clause": "IS 800:2007 8.7.4",
                 "cite": "Fw = (b1 + n2) tw fyw / gamma_m0, n2 = 2.5 (tf + r) each side", "source": "design_pipeline.gantry_girder_checks"})
    # 8.7.3.1 web buckling: strut of width (b1 + n1), n1 = d/2 dispersion at 45 deg, KL = 0.7 d, r = tw/sqrt(12)
    n1 = d / 2.0
    bw = b1 + 2.0 * n1
    KL = 0.7 * d; r_ = tw / math.sqrt(12.0)
    Pd_web = None
    try:
        lam = (KL / r_) / (math.pi * math.sqrt(200000.0 / fy))
        chi = I8.chi_reduction(lam, I8.alpha_for_class("c")["alpha"])["chi"]     # Table 7 class c (7.1.2.2)
        if chi is not None:
            Pd_web = chi * bw * tw * fy / 1.10
    except Exception:
        Pd_web = None
    if Pd_web:
        rows.append({"name": "gantry web buckling under the wheel (8.7.3.1, strut width b1 + d, KL = 0.7 d)", "value": round(W, 1),
                     "limit": round(Pd_web, 1), "dc": W / Pd_web, "ok": W <= Pd_web, "clause": "IS 800:2007 8.7.3.1 / 7.1.2.1",
                     "cite": "web strut of width b1 + 2 x d/2 at 45 deg, buckling class c, KL = 0.7 d",
                     "source": "design_pipeline.gantry_girder_checks"})
    # deflection: static wheel loads (no impact) at the absolute-max moment position, simply supported
    A, Ix, Iy, J = E.Ipack(sec)
    Ws = gd["wheel_load_N"]; c = float(cr["wheel_base_mm"]); n = int(cr.get("wheels_per_side") or 2)
    xs0 = [i * c for i in range(n)]
    dmax = 0.0
    for s_ in range(0, 201):
        off = -xs0[-1] + (L + xs0[-1]) * s_ / 200.0
        pos = [x + off for x in xs0 if 0.0 <= x + off <= L]
        if not pos:
            continue
        # mid-span deflection of a simply supported beam under point loads (Ws at a): P b x (L^2 - b^2 - x^2)/(6 E I L) at x <= a
        dm = 0.0
        for a in pos:
            b = L - a
            x = L / 2.0
            if x <= a:
                dm += Ws * b * x * (L * L - b * b - x * x) / (6.0 * E.E * Ix * L)
            else:
                aa, bb = b, a
                dm += Ws * bb * x * (L * L - bb * bb - x * x) / (6.0 * E.E * Ix * L)
        dmax = max(dmax, dm)
    lim = gd["defl_limit_vertical_mm"]
    rows.append({"name": "gantry vertical deflection (%s)" % gd["defl_limit_basis"], "value": round(dmax, 2), "limit": round(lim, 2),
                 "dc": dmax / lim, "ok": dmax <= lim, "clause": "IS 800:2007 Table 6", "cite": IL.IS800_TABLE6_CITE,
                 "source": "design_pipeline.gantry_girder_checks (static wheel loads, no impact, absolute-max position)"})
    Hs = gd["M_surge_Nmm"] / max(gd["M_static_Nmm"], 1.0) * Ws                # surge per wheel (service)
    Iy_top = float(cap["Iy_mm4"]) if cap.get("Iy_mm4") else Iy / 2.0
    dlat = 0.0
    for a in (L / 2.0 - c / 2.0, L / 2.0 + c / 2.0):
        if 0 <= a <= L:
            b = L - a; x = L / 2.0
            if x <= a:
                dlat += Hs * b * x * (L * L - b * b - x * x) / (6.0 * E.E * Iy_top * L)
            else:
                dlat += Hs * a * x * (L * L - a * a - x * x) / (6.0 * E.E * Iy_top * L)
    rows.append({"name": "gantry lateral deflection under surge (top flange%s, Table 6 span/400 and 10 mm)"
                         % (" + cap" if cap else ""), "value": round(dlat, 2),
                 "limit": round(min(gd["lateral_limit_mm"], gd["lateral_relative_rails_limit_mm"]), 2),
                 "dc": dlat / min(gd["lateral_limit_mm"], gd["lateral_relative_rails_limit_mm"]),
                 "ok": dlat <= min(gd["lateral_limit_mm"], gd["lateral_relative_rails_limit_mm"]), "clause": "IS 800:2007 Table 6",
                 "cite": IL.IS800_TABLE6_CITE + "; lateral stiffness Iy_top = %.3e mm4 (%s)" % (Iy_top, top_note),
                 "source": "design_pipeline.gantry_girder_checks"})
    # Section 13 fatigue: stress range at the bottom flange under the static wheel loads (13.2.2: no impact / partial
    # factors on the load), constant-amplitude, vs the detail category strength at the declared cycle count (13.5.2.1)
    fat = cr.get("fatigue") or {}
    fr = gd["M_static_Nmm"] / float(p["Sx"])
    if fat.get("detail_category_MPa") and fat.get("cycles"):
        ffn = float(fat["detail_category_MPa"]); Nsc = float(fat["cycles"])
        if Nsc <= 5.0e6:
            ff = ffn * (5.0e6 / Nsc) ** (1.0 / 3.0)
        elif Nsc <= 1.0e8:
            ff = ffn * (5.0e6 / Nsc) ** (1.0 / 5.0)
        else:
            ff = ffn * (5.0e6 / 1.0e8) ** (1.0 / 5.0)
        gmft = float(fat.get("gamma_mft") or 1.35)                  # Table 25 fail-safe / non-fail-safe: EOR-declared
        ffd = ff / gmft
        rows.append({"name": "gantry fatigue (IS 800 13.5.2.1, detail category %.0f MPa, %.2e cycles, gamma_mft %.2f)" % (ffn, Nsc, gmft),
                     "value": round(fr, 2), "limit": round(ffd, 2), "dc": fr / ffd, "ok": fr <= ffd,
                     "clause": "IS 800:2007 13.5.2.1 / 13.2.2 / Table 25 / Table 26", "cite": fat.get("cite"),
                     "source": "design_pipeline.gantry_girder_checks (stress range = M_static / Ze at the bottom flange)"})
    else:
        rows.append({"name": "gantry fatigue (IS 800 Section 13)", "value": round(fr, 2), "limit": None, "dc": None, "ok": None,
                     "found": False, "clause": "IS 800:2007 13.5.2.1", "reason": "cfg['crane']['fatigue'] = {detail_category_MPa, "
                     "cycles, gamma_mft, cite} (Table 26 detail category, duty cycles) not declared",
                     "source": "design_pipeline.gantry_girder_checks"})
    dcs = [c["dc"] for c in rows if isinstance(c.get("dc"), (int, float))]
    return {"checks": rows, "DC": (max(dcs) if dcs and all(isinstance(c.get("dc"), (int, float)) for c in rows) else None),
            "factored": {"Mz_Nmm": round(Mz, 1), "M_surge_Nmm": round(My, 1), "V_N": round(V, 1), "wheel_with_impact_N": round(W, 1)},
            "self_weight_N_per_mm": round(wsw, 4), "LLT_mm": LLT, "grade": grade, "fy_MPa": fy,
            "member_result": _jsonable({k: v for k, v in res.items() if k != "per_combo"})}


def _strength_dc(m):
    """Largest strength ratio of a member record (IS 800 9.3 / 7.1 / 8 rows), slenderness and detailing rows left out."""
    best = None
    for c in (m.get("checks") or []):
        if not isinstance(c, dict) or not isinstance(c.get("dc"), (int, float)):
            continue
        nm = str(c.get("name") or "").lower()
        if "slenderness" in nm or "table 3" in nm or "kl/r" in nm or "width" in nm or "b/t" in nm:
            continue
        if any(w in nm for w in ("interaction", "resistance", "compression", "tension", "shear", "bending")):
            best = c["dc"] if best is None else max(best, c["dc"])
    return best


def _flexible_over_rigid(cfg, pkg):
    """First wave item 6: a diaphragm declared flexible (IS 1893 7.6.4) but analysed with the rigid in-plane
    constraint (no Table 5(ii) flexible run).  The lateral lines' shears from the rigid model are compared with the
    tributary-width shares; where a line receives more under the flexible distribution, the lateral members'
    strength ratios are scaled by that factor (forces in a braced / frame line are proportional to the line shear
    for the EQ part, so scaling the whole ratio is conservative).  A scaled ratio above 1.0 becomes an open reason."""
    d764 = pkg.get("diaphragm_7_6_4") or {}
    sa = pkg.get("seismic_analysis") or {}
    if not d764.get("flexible") or sa.get("flexible_diaphragm_run"):
        return
    try:
        import india_diaphragm as DIA
        rec = DIA.rigid_vs_tributary(cfg, "EQ")
    except Exception as ex:
        d764["rigid_vs_tributary"] = {"error": "%s: %s" % (type(ex).__name__, ex)}
        return
    ratio = rec.get("max_ratio") or 1.0
    lat = []
    for m in pkg.get("members") or []:
        inp = m.get("inputs") or {}
        role = str(inp.get("role") or "")
        if inp.get("kind") == "brace" or role.startswith("lateral") or m.get("sfrs"):
            sdc = _strength_dc(m)
            if sdc is not None:
                lat.append({"id": m.get("id"), "strength_DC": round(sdc, 3),
                            "scaled_DC": round(sdc * max(ratio, 1.0), 3)})
    rec["lateral_members"] = lat
    worst = max([r["scaled_DC"] for r in lat] or [0.0])
    rec["ok"] = worst <= 1.0
    rec["conclusion"] = (("the rigid-model design covers the flexible distribution: the worst lateral line takes %.1f %% "
                          "more under tributary sharing and the largest lateral-member strength ratio scaled by that is "
                          "%.3f" % (100.0 * (max(ratio, 1.0) - 1.0), worst)) if worst <= 1.0 else
                         ("NOT covered: a lateral line takes %.1f %% more under tributary sharing and a lateral member's "
                          "strength ratio scaled by that is %.3f" % (100.0 * (ratio - 1.0), worst)))
    d764["rigid_vs_tributary"] = rec
    if worst > 1.0:
        pkg.setdefault("_extra_reasons", []).append("IS 1893 7.6.4 flexible diaphragm: " + rec["conclusion"])


def _deformation_compatibility(cfg, pkg, run, envt, reg):
    """IS 1893 7.11.2 (Zones III-V): members that are not part of the SFRS must keep their vertical
    load capacity under storey deformations equal to R x the 7.11.1 storey displacements.  The ESM
    story forces x R (gamma 1.0, 1.0 DL + 1.0 LL, P-Delta) impose R x Delta on the whole model; the
    gravity columns are then checked with india_is800.member_check_is800.  Also 7.11.3 separation."""
    import static_model as SM
    import india_loads as IL
    import india_seismic_gates as G
    z = G.zone_of(cfg)
    out = {"clause": "IS 1893 7.11.2", "zone": z, "checks": []}
    R = G.declared_R(cfg)
    _separation_7_11_3(cfg, run, R, out)                    # 7.11.3 applies in every zone (WP6: Zone II units too)
    if z not in ("III", "IV", "V"):
        out["note"] = "Zone %s: 7.11.2 applies in Zones III-V only" % z
        pkg["deformation_compatibility"] = out
        return
    plan = cfg.get("load_plan") or {}
    cases = []
    for d in ("X", "Y"):
        raw = (plan.get("story_forces") or {}).get("EQ_" + d)
        if not raw:
            continue
        c = {"label": "7.11.2 1.0DL+1.0LL+R.EQ_%s" % d, "fD": 1.0, "fL": 1.0, "fLr": 1.0, "fE": float(R),
             "lateral_ref": "EQ_" + d}
        cases.append(IL.case_from_combination(c, plan))
    per_case, kinds, _ = SM.solve_cases_si(cfg, cases, int(cfg.get("demand_nseg", 6)),
                                           "two-way" if "two" in str(cfg.get("floor_system")) else "one-way")
    env = SM.envelope_from_records(per_case, kinds, cases)
    info0 = E.build(cfg, "Linear")
    lat_lines = set()
    for (t, kind, sec, n1, n2) in info0["ele"]:
        if kind == "brace":
            for nd in (n1, n2):
                lat_lines.add(((nd % 100000) // 100, nd % 100))
    lat_lines |= {((nd % 100000) // 100, nd % 100) for nd in info0.get("moment_nodes", set())}
    worst = None
    n_candidates = 0
    for t, (kind, sec, n1, n2) in reg.items():
        if kind != "col" or ((n1 % 100000) // 100, n1 % 100) in lat_lines:
            continue
        n_candidates += 1
        e = env.get(frozenset((n1, n2)))
        if not e:
            continue
        length = math.dist(ops.nodeCoord(n1), ops.nodeCoord(n2))
        mem = _member_input_record(cfg, t, kind, sec, n1, n2, length, "gravity_col")
        res = member_checks_is800(cfg, {"member": mem, "kind": kind, "records": e.get("records") or {}})
        rec = {"element": t, "section": sec, "value": res.get("dc"), "limit": 1.0, "dc": res.get("dc"),
               "ok": (res.get("dc") <= 1.0) if isinstance(res.get("dc"), (int, float)) else None,
               "clause": "IS 1893 7.11.2 + IS 800 9.3", "cite": "R x storey displacement imposed (R = %s)" % R,
               "source": "design_pipeline._deformation_compatibility", "reason": res.get("reason")}
        if worst is None or (rec["dc"] or 9e9 if rec["dc"] is None else rec["dc"]) > (worst["dc"] or -1):
            worst = rec
    if worst:
        out["checks"].append(worst)
    if n_candidates == 0:
        # every column line carries a moment-frame beam or a brace: there is no non-SFRS column to check (WP6)
        out["no_non_sfrs_columns"] = True
        out["note"] = ("every column belongs to a lateral-load-resisting line (moment or braced frame); IS 1893 7.11.2 "
                       "has no non-SFRS member to check -- the SFRS members are designed for the 7.11.1 drift")
    pkg["deformation_compatibility"] = out


def _separation_D1(u, disp_max):
    """H45 (HR-D-13): D1 for 7.11.3.  With same_floor_levels the (R1 D1 + R2 D2)/2 form compares the two units at a
    matching floor level: D1 is this unit's displacement at that level -- adjacent_units[].level (1-based; e.g. the
    lower unit's roof) or, when absent, min(this unit's levels, adjacent_units[].n_levels).  Otherwise (or when no
    level can be identified) the largest displacement over all levels (conservative).  Returns (D1, basis, level)."""
    dm = [float(x or 0.0) for x in (disp_max or [0.0])] or [0.0]
    if u.get("same_floor_levels"):
        lev = u.get("level", u.get("matching_level"))
        if lev is None and u.get("n_levels") is not None:
            lev = min(len(dm), int(u["n_levels"]))
        try:
            lev = int(lev) if lev is not None else None
        except (TypeError, ValueError):
            lev = None
        if lev is not None and 1 <= lev <= len(dm):
            return dm[lev - 1], "displacement at the matching level %d (same_floor_levels)" % lev, lev
        return max(dm), "max over levels: declare adjacent_units[].level (or n_levels) for the matching level", None
    return max(dm), "max over levels (R x (D1 + D2))", None


def _unit_displacements(cfg, run):
    """X04 (HR-D-13): per direction, the 7.11.1 storey displacement of every level (the larger of the two extreme plan
    edges, lateral part only, of the governing drift run: design lateral force, gamma 1.0, 7.8.2 eccentricity) with the
    level elevations above the base and the R of that direction -- what multi_unit.design_units reads to compute the
    IS 1893 7.11.3 separation between seismically separated units of one job."""
    out = {}
    try:
        prm = E.india_seismic_params(cfg)
    except Exception:
        prm = {}
    for d, rec in ((run or {}).get("drift") or {}).items():
        hs = [float(h) for h in (rec.get("heights") or cfg.get("heights") or [])]
        z, acc = [], 0.0
        for h in hs:
            acc += h
            z.append(acc)
        R = prm.get("R_" + d.lower(), prm.get("R"))
        out[d] = {"disp_max_mm": [float(x) for x in (rec.get("disp_max") or [])], "z_mm": z,
                  "R": float(R) if R is not None else None,
                  "basis": "IS 1893 7.11.1: larger extreme-edge lateral displacement per level, design lateral force "
                           "(gamma 1.0) with the 7.8.2 eccentricity, governing drift run (%s %s)"
                           % (rec.get("variant") or "no ecc.", rec.get("sign") or "")}
    return out


def _separation_7_11_3(cfg, run, R, out):
    """IS 1893 7.11.3 separation from the declared adjacent units: R (D1 + D2) (or (R1 D1 + R2 D2)/2 at matching floor
    levels, Amd 1); D1 = this unit's largest edge displacement in the joint direction (7.11.1 drift run)."""
    sep = cfg.get("adjacent_units") or []
    if not sep:
        return
    import india_seismic as IS
    dr = run.get("drift") or {}
    for u in sep:
        d = u.get("direction", "X")
        dm = list((dr.get(d) or {}).get("disp_max") or [0.0])
        D1, D1_basis, lev = _separation_D1(u, dm)
        r_ = IS.separation_required(float(R), D1, float(u.get("R2", R)), float(u.get("delta2_mm", 0.0)),
                                    bool(u.get("same_floor_levels")))
        gap = u.get("gap_mm")
        out.setdefault("separation", []).append({"unit": u.get("id"), "value": r_["required_mm"], "limit": gap,
                                                 "D1_mm": D1, "D1_basis": D1_basis, "level": lev,
                                                 "delta2_mm": u.get("delta2_mm"), "R1": R, "R2": u.get("R2", R),
                                                 "dc": (r_["required_mm"] / gap) if gap else None,
                                                 "ok": (gap is not None and r_["required_mm"] <= gap),
                                                 "clause": "IS 1893 7.11.3", "cite": r_["cite"]})
