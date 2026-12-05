"""India report mode (WP1.13 / WP2.10): the 13-chapter EOR report built from the India analysis
(engine3d.run_india), the generated combinations and the calc package -- the selected IS 800 edition, IS 875 Parts 1-5
and IS 1893 (Part 1):2016 with Amendments 1 and 2 only.  Units: kN, kN-m, m, mm, MPa.

report.build_report dispatches here for India jobs.  Nothing in this module falls back to a foreign
code: a missing input is shown as "not evaluated" with the reason.
"""
from __future__ import annotations

import report_first_wave as FW
import report_public as PUB
import report_second_wave as RS
import datetime
import json
import os
import re

import engine3d as E

CHAPTERS_IN = {
    1: ("Design basis & codes", [
        "Governing Indian Standards and editions stated: IS 800:2007, IS 875 (Parts 1 to 5), IS 1893 (Part 1):2016 "
        "with Amendments 1 and 2, IS 808, IS 2062 (Part 1), IS 1161, IS 816 / IS 4000 where used.",
        "Importance factor (IS 1893 Table 8), zone and soil type, occupancy and imposed loads match the brief.",
        "Units (N, mm, MPa; kN/m2 for area loads) stated and consistent.",
        "Design status (from every analysis gate and check) stated with every open reason."]),
    2: ("Structural system & load path", [
        "Lateral system per direction with its IS 1893 Table 9 R and the IS 800 Section 12 detailing class.",
        "Rigid diaphragm; collector and chord forces from the diaphragm load path added to the beam checks.",
        "Plan and vertical irregularities screened (IS 1893 Tables 5 and 6, Amd 2) with their consequences."]),
    3: ("Loads", [
        "Dead (incl. member self-weight), imposed (IS 875 Part 2 by occupancy, partitions 3.1.2), roof imposed "
        "and snow.",
        "Wind (IS 875 Part 3): Vb, k1-k4, Kd, Ka, Kc, pz, pd, Cpe / Cpi; dynamic effects where 9.1 applies.",
        "Earthquake (IS 1893): Z, I, R, soil, Ta, Sa/g, Ah, seismic weight W, V_B and its distribution.",
        "Governing lateral load per direction."]),
    4: ("Load combinations", [
        "IS 800 Table 4 set with both signs; IS 1893 6.3 directional and vertical rules; 7.8.2 eccentricity; "
        "IS 800 12.2.3; IS 800 4.3.6 notional loads; crane and member-wind rows where applicable.",
        "Each combination analysed as one factored second-order case."]),
    5: ("Analysis model", [
        "Geometry, sections and orientation match the drawings; joints and bases as detailed.",
        "Modal properties: periods and at least 90 % participating mass (IS 1893 7.7.5.2).",
        "Response spectrum scaled to V-bar_B (7.7.3.1); displacements not scaled (7.7.3.2)."]),
    6: ("Member design (IS 800)", [
        "Every member group checked per combination with concurrent forces: IS 800 6 (tension), 7.1.2 "
        "(compression), 8.2 (bending incl. LTB), 8.4 (shear), 9.3 (interaction).",
        "Governing D/C <= 1.0; inputs (grades by thickness, LLT per moment sign, K) sourced."]),
    7: ("Stability & second-order", [
        "P-Delta included in every combination; IS 800 4.3.6 notional horizontal loads with the gravity "
        "combinations."]),
    8: ("Serviceability", [
        "IS 1893 7.11.1.1 storey drift <= 0.004 h at gamma 1.0 at the extreme column lines.",
        "IS 1893 7.11.2 deformation compatibility (R x drift) and 7.11.3 separation.",
        "IS 800 Table 6: wind drift / deflection, floor and roof deflection, crane sway where applicable."]),
    9: ("Earthquake detailing (IS 800 Section 12)", [
        "Section 12 checks for the declared system; capacity-design forces for columns and connections."]),
    10: ("Connections", [
        "Every connection type designed to IS 800 Section 10 (bolts 10.3 / 10.4, welds 10.5, block shear 6.4) "
        "and IS 800 7.4 (bases) at the Section 12 forces where required."]),
    11: ("Foundations interface", [
        "Column base reactions (compression, uplift, shear) for the foundation design."]),
    12: ("Drawings, specifications & documentation", [
        "Drawings and specifications consistent with this package (outside the analysis package)."]),
    13: ("QA / professional acceptance", [
        "Analysis gates, design status, grounding in the Indian Standards corpus, numerical self-consistency.",
        "Independent check and the design engineer's signature (outside the automated package)."]),
}


def _R():
    import report as R
    return R


def _t(headers, rows):
    return _R()._table(headers, rows)


FOURTH_REVISION_CHAPTERS = {
    **CHAPTERS_IN,
    1: ("Design basis & codes", ["Confirm the recorded IS 800:2026 edition and material product standards.",
                                "Review outstanding checks in the design status."]),
    2: ("Structural system & load path", ["Check the lateral system, response reduction factor and detailing under clause 18."]),
    4: ("Load combinations", ["Verify the Table 4 combinations and the additional seismic cases in 18.2.3.",
                              "Verify the notional loads, crane actions, temperature and fire actions where applicable."]),
    6: ("Member design (IS 800:2026)", ["Review section classification in 10.8 and concurrent member actions under clauses 13–16.",
                                       "Review effective length, compression-flange restraints and open combinations."]),
    7: ("Stability & second-order", ["Check the required analysis method under 11.7 for each combination."]),
    9: ("Earthquake detailing (IS 800:2026 clause 18)", ["Review the declared system and applicable IS 18168 design checks."]),
    10: ("Connections", ["Verify each connection under clause 17 and applicable seismic provisions in clause 18."]),
    11: ("Column bases and foundations", ["Verify support bearing, plate, anchors and seismic transfer under 14.4 and 18.12."]),
}


def _chapter(n, status=None, chapters=CHAPTERS_IN):
    title, items = chapters[n]
    li = "".join(f"<li>{t}</li>" for t in items)
    extra = f" &mdash; <span class='chk-status'>{status}</span>" if status else ""
    return (f"<h2>Chapter {n} &mdash; {title}</h2>"
            f"<div class='chk'><div class='chk-h'>Reviewer acceptance items{extra}</div><ul>{li}</ul></div>")


def _toc(chapters=CHAPTERS_IN):
    rows = "".join(f"<li><b>Chapter {n}</b> &mdash; {chapters[n][0]}</li>" for n in range(1, 14))
    return ("<h2>Report structure &mdash; checking engineer's review checklist</h2><p>One chapter per checklist section. "
            "Appendix A: member checks by group; Appendix B: combinations; Appendix C: activity log.</p>"
            "<ol class='toc'>" + rows + "</ol>")


def _kN(v, d=1):
    try:
        return f"{float(v) / 1e3:,.{d}f}"
    except Exception:
        return "&mdash;"


def _kNm(v, d=1):
    try:
        return f"{float(v) / 1e6:,.{d}f}"
    except Exception:
        return "&mdash;"


def _m(v, d=2):
    try:
        return f"{float(v) / 1e3:,.{d}f}"
    except Exception:
        return "&mdash;"


def _num(v, d=3):
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return f"{v:.{d}f}".rstrip("0").rstrip(".") if abs(v) < 1e6 else f"{v:,.0f}"
    return "&mdash;" if v is None else str(v)


def _ok(v):
    return "&mdash;" if v is None else ("OK" if v else "<b>NG</b>")


def _plan_fig(cfg):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    NX, NY = cfg["NX"], cfg["NY"]
    pres = set(tuple(p) for p in E.grid(cfg, 1))
    fig, ax = plt.subplots(figsize=(8, 6))
    for (i, j) in pres:
        x, y = E._xy_in(cfg, i, j)
        ax.plot([x / 1e3], [y / 1e3], "ks", ms=4)
        ax.annotate(f"({i},{j})", (x / 1e3, y / 1e3), textcoords="offset points", xytext=(3, 3), fontsize=7)
    for i in range(NX + 1):
        pts = sorted([E._xy_in(cfg, i, j) for j in range(NY + 1) if (i, j) in pres], key=lambda p: p[1])
        if len(pts) > 1:
            ax.plot([p[0] / 1e3 for p in pts], [p[1] / 1e3 for p in pts], color="#bbb", lw=0.8)
    for j in range(NY + 1):
        pts = sorted([E._xy_in(cfg, i, j) for i in range(NX + 1) if (i, j) in pres], key=lambda p: p[0])
        if len(pts) > 1:
            ax.plot([p[0] / 1e3 for p in pts], [p[1] / 1e3 for p in pts], color="#bbb", lw=0.8)
    ax.set_aspect("equal"); ax.set_xlabel("X (m)"); ax.set_ylabel("Y (m)")
    ax.set_title("Plan grid, level 1: column positions (i, j)")
    return _R()._b64(fig)


def _drift_fig(cfg, run):
    import matplotlib.pyplot as plt
    NF = len(cfg["heights"])
    fig, ax = plt.subplots(figsize=(8, 5))
    for d, mk in (("X", "-o"), ("Y", "-s")):
        dr = (run.get("drift") or {}).get(d)
        if dr:
            ax.plot([x * 100 for x in dr["drift"]], list(range(1, NF + 1)), mk, label=f"storey drift {d}")
    lim = run.get("drift_limits") or [0.004] * NF
    ax.plot([x * 100 for x in lim], list(range(1, NF + 1)), "r--", label="limit (IS 1893 7.11.1.1)")
    ax.set_xlabel("storey drift (% of storey height)"); ax.set_ylabel("storey")
    ax.set_title("Storey drift at the extreme column lines (gamma 1.0, 7.8.2 eccentricity)")
    ax.legend(fontsize=8); ax.grid(alpha=0.3)
    return _R()._b64(fig)


def _codes_table(cfg, pkg):
    # second wave item 16: one citation per standard (IS 875 (Part 1):2026, IS 2062 (Part 1):2025, ...); IS 18168 is
    # listed wherever its checks were evaluated, not only where cfg['apply_is18168'] is set
    rows = [list(r) for r in RS.CODE_ROWS]
    from is800_edition import design_edition
    if design_edition(cfg) == "2026":
        rows[0] = ["IS 800:2026", "Member resistance and separately identified fourth-revision checks"]
    if RS.uses_is18168(cfg, pkg):
        rows.append(["IS 18168:2023", "Ductile design and detailing of steel structures (seismic)"])
    # 2026-12 (owner decision, D-T5 rewritten): the cold-formed purlins and girts are designed by others (manufacturer
    # load-span tables), so IS 801 / IS 811 are not standards of this design
    return _t(["Standard", "Scope"], rows)


def _status_block(pkg):
    st = (pkg or {}).get("design_status") or {}
    if not st:
        return "<p class='note'>Design status not recorded (run the pipeline).</p>"
    reasons = st.get("reasons") or []
    # Indian usage in the printed text: "design engineer", not "EOR" (the package keeps the engine wording)
    warns = [re.sub(r"\bEORs?\b", "design engineer", str(w)) for w in (st.get("warnings") or []) if w]
    # check fixes (2026-10-23, finding 5): no code module or specification reference in the printed status line
    head = (f"<p><b>Design status: {st.get('status', '?').upper()}</b> "
            f"({st.get('n_reasons', len(reasons))} open reason(s)"
            + (f", {len(warns)} point(s) for the checking engineer" if warns else "") + ").</p>")
    # second wave H1: the headline is the worst STRENGTH ratio; the slenderness ratio is printed beside it with its
    # limit, and the Section 12 / connection / drift ratios in their own rows (never one mixed 'governing D/C')
    hl = RS.headline(pkg)
    hs = RS.headline_sentence(hl)
    head += (f"<p><b>Headline:</b> {RS._e(hs)}.</p>" if hs else "") + RS.headline_html(pkg, hl)
    # first wave item 6: the non-blocking points are printed too, so COMPLETE never hides an open reading
    wtab = (("<p>Points the checking engineer should note (they do not block the status):</p>"
             + _t(["#", "note"], [[i + 1, w] for i, w in enumerate(warns)])) if warns else "")
    if not reasons:
        return head + wtab
    rows = [[i + 1, r] for i, r in enumerate(reasons[:60])]
    more = f"<p class='note'>&hellip; {len(reasons) - 60} further reasons in calc_package.json.</p>" if len(reasons) > 60 else ""
    return head + _t(["#", "open reason"], rows) + more + wtab


def _systems(cfg, pkg):
    import india_seismic_gates as G
    from is800_edition import design_edition
    fourth = design_edition(cfg) == "2026"
    ss = ((cfg.get("load_plan") or {}).get("seismic_summary") or {})
    sx, sy = cfg.get("system_x"), cfg.get("system_y")
    rx, ry_ = cfg.get("R_x"), cfg.get("R_y")
    _bs = RS.base_shear_notes(cfg, pkg, dims={})          # soil basis only here (no geometry needed)
    _soil = _bs.get("soil")
    rows = [["Seismic force-resisting system", str(cfg.get("system") or "&mdash;") +
             ((" (X: %s, Y: %s)" % (sx or "&mdash;", sy or "&mdash;")) if (sx or sy) else "")],
            ["System names (IS 1893 Table 9 / IS 800 %s)" % ("clause 18" if fourth else "Section 12"),
             RS._e(RS.system_names("+".join(x for x in (cfg.get("system"), sx, sy) if x)) or "&mdash;")],
            ["Response reduction factor R (%s)" % (G.resolve_R(cfg)["basis"] if fourth else "IS 1893 Table 9"),
             ("X %s / Y %s" % (_num(rx), _num(ry_))) if (rx is not None and ry_ is not None and rx != ry_)
             else _num(G.declared_R(cfg))],
            ["Importance factor I (IS 1893 Table 8)", _num(G.importance_of(cfg))],
            ["Zone / Z", "%s / %s" % (G.zone_of(cfg), _num(ss.get("Z")))],
            ["Soil type", RS._e(_soil["basis"]) if _soil else
             str(ss.get("soil") or (cfg.get("seis") or {}).get("soil") or "&mdash;")],
            ["Brace configuration", str(cfg.get("brace_config") or "&mdash;")],
            ["Column bases / joints", "%s / %s" % ((cfg.get("model") or {}).get("bases", cfg.get("base")),
                                                   (cfg.get("model") or {}).get("joints", "&mdash;"))],
            ["Diaphragm", str(cfg.get("diaphragm") or "rigid")]]
    return _t(["Item", "Value"], rows)


def _collectors(pkg):
    c = (pkg or {}).get("collectors")
    if not isinstance(c, dict):
        return "<p class='note'>Collector / chord forces not recorded.</p>"
    if c.get("error"):
        return f"<p class='note'><b>Collector / chord forces NOT computed:</b> {c['error']}</p>"
    rows = [r for r in (c.get("rows") or []) if isinstance(r, dict) and "N_N" in r]
    best = {}
    for r in rows:
        k = (r.get("kind"), r.get("dir"), r.get("level"), r.get("role"))
        if k not in best or abs(r["N_N"]) > abs(best[k]["N_N"]):
            best[k] = r
    tab = [[k[0], k[1], k[2], k[3], _kN(abs(v["N_N"]))] for k, v in sorted(best.items(), key=lambda kv: str(kv[0]))]
    flex = any("tributary" in str(r.get("cite") or r.get("basis") or "") for r in rows)
    return ("<p>Axial forces in collectors (drag struts) and chords per unit lateral factor from the diaphragm "
            + ("load path (flexible deck: storey shear to the braced lines by tributary width, IS 1893 7.6.4); "
               if flex else "load path (equilibrium of the analysed rigid-diaphragm model); ") +
            "they are multiplied by each "
            f"combination's f<sub>E</sub> / f<sub>W</sub> and added to the beam checks ({c.get('n_beams_with_axial', 0)} "
            "beams).</p>" + _t(["load", "dir", "level", "role", "max |N| (kN)"], tab[:40]))


def _irregularity(pkg):
    irr = (pkg or {}).get("irregularity") or {}
    if irr.get("error"):
        return f"<p class='note'>{irr['error']}</p>"
    rows = []
    for k, v in irr.items():
        if isinstance(v, dict):
            rows.append([k.replace("_", " "), _ok(not v.get("irregular")) if "irregular" in v else "&mdash;",
                         str(v.get("verdict") or "")[:220], str(v.get("clause") or "")])
    return _t(["screen", "regular?", "finding", "clause"], rows)


def _gravity_table(cfg):
    import report_first_wave as FW
    shed = len(cfg.get("heights") or []) == 1 and not float(cfg.get("L_floor") or 0.0)
    rows = [] if shed else [["Floor dead load D<sub>floor</sub>", _num(cfg.get("D_floor")), "kN/m2"]]
    rows.append(["Roof dead load D<sub>roof</sub> (permanent)", _num(cfg.get("D_roof")), "kN/m2"])
    rows += FW.dead_load_rows(cfg)
    if not shed:
        rows += [["Floor imposed load (IS 875 Part 2)", _num(cfg.get("L_floor")), "kN/m2"],
                 ["Partition allowance (IS 875-2 3.1.2)", _num(cfg.get("partition_load_kNm2")), "kN/m2"]]
    rows += [["Roof imposed load Lr (IS 875-2 Table 2)", _num(cfg.get("Lr")), "kN/m2"],
             ["Snow (IS 875 (Part 4):2021)", _num(cfg.get("snow")), "kN/m2"],
             ["Cladding", _num(cfg.get("clad")), "kN/m2 of wall"],
             ["Member self-weight", "from the sections (78.5 kN/m3)", ""]]
    if not shed:
        _dk = RS.deck_layout(cfg)            # second wave item 9: the deck span in metres and its basis
        _span = (" (deck span %s m: %s)" % (_num(round(_dk["span_m"], 2)), _dk["basis"])) if _dk.get("span_m") else ""
        rows.append(["Floor system", "%s%s%s" % (cfg.get("floor_system") or "one-way",
                                                 (", deck spans " + str(cfg.get("deck_span"))) if cfg.get("deck_span") else "",
                                                 _span if _dk.get("composite") else ""), ""])
    else:
        rows.append(["Roof system", "purlins and profiled metal sheeting", ""])
    return _t(["Load", "Value", "Unit"], rows)


def _erection_text(pkg):
    """X07: the braces-after-dead-load assumption as recorded in the package (default: braces carry all gravity)."""
    er = (pkg or {}).get("erection_sequence")
    if not er:
        return "braces present for all gravity loads (default; conservative for the braces)"
    rel = sorted({t for s in er.get("states") or [] for t in (s.get("braces_released") or [])})
    held = any(s.get("temporary_lateral_restraint") for s in er.get("states") or [])
    return ("braces connected after the dead load (%s; %d brace elements): %s. %s%s "
            "Basis: %s -- to be shown on the drawings and confirmed by the design engineer (verify)."
            % ("as declared" if er.get("braces_after_dead_load") else "not declared", len(rel), er.get("pre_brace_loads"),
               er.get("method"),
               " The frame needed temporary lateral restraint in the pre-brace state." if held else "",
               er.get("cite")))


def _seismic_table(cfg, pkg, run):
    plan = cfg.get("load_plan") or {}
    ss = plan.get("seismic_summary") or {}
    sc = (pkg or {}).get("seismic_calc") or {}
    keys = [("Z", "zone factor Z (Table 3 / Annex E)"), ("I", "importance factor I (Table 8)"),
            ("R", "response reduction factor R (Table 9)"), ("R_x", "R, X (Table 9)"), ("R_y", "R, Y (Table 9)"),
            ("soil", "soil type"), ("Ta_formula", "Ta formula (7.6.2)"),
            ("Ta_x_s", "Ta X (s) (7.6.2)"), ("Ta_y_s", "Ta Y (s) (7.6.2)"), ("Ta_s", "Ta (s)"),
            ("Sa_g_x", "Sa/g X"), ("Sa_g_y", "Sa/g Y"), ("Sa_g", "Sa/g"), ("Ah_x", "Ah X"), ("Ah_y", "Ah Y"),
            ("Ah", "Ah = (Z/2)(I/R)(Sa/g) (6.4.2)"), ("W_kN", "seismic weight W (kN) (7.4)"),
            ("VB_x_kN", "V_B X (kN)"), ("VB_y_kN", "V_B Y (kN)"), ("VB_kN", "V_B (kN)")]
    rows = [[lab, RS._e(ss.get(k)) if isinstance(ss.get(k), str) else _num(ss.get(k))]
            for k, lab in keys if ss.get(k) is not None]
    # second wave H8: the IS 1893 7.2.2 / Table 7 minimum design base shear, shown even where it does not govern
    try:
        import india_seismic as _IS
        _zone = str(ss.get("zone") or "").upper().replace("ZONE", "").strip()
        _rho = ss.get("rho_min") if isinstance(ss.get("rho_min"), (int, float)) else _IS.TABLE7_RHO.get(_zone)
        if _rho and all(isinstance(ss.get(k), (int, float)) for k in ("Z", "I")):
            _raw = []
            for d in ("x", "y"):
                _R, _sa = ss.get("R_" + d, ss.get("R")), ss.get("Sa_g_" + d, ss.get("Sa_g"))
                if isinstance(_R, (int, float)) and isinstance(_sa, (int, float)):
                    _raw.append((float(ss["Z"]) / 2.0) * (float(ss["I"]) / float(_R)) * float(_sa))
            if _raw:
                rows.append(["minimum design base shear (7.2.2, Table 7): &rho;",
                             "%s (Zone %s); (Z/2)(I/R)(Sa/g) = %s: %s" % (
                                 _num(_rho), _zone, " / ".join(_num(a) for a in _raw),
                                 "the minimum does not govern" if min(_raw) >= _rho else "the minimum governs (V_B = &rho; W)")])
    except Exception:
        pass
    rows.append(["engine seismic weight (kN)", _num(sc.get("W_engine_kN"), 1)])
    sa = (pkg or {}).get("seismic_analysis") or {}
    rows.append(["analysis method (7.7.1)", str(sa.get("method") or run.get("method"))])
    out = _t(["Quantity", "Value"], rows)
    sf = (plan.get("story_forces") or {})
    import india_loads as IL
    try:
        scl = IL._story_force_scale(plan)
    except Exception:
        scl = None
    if scl and (sf.get("EQ_X") or sf.get("EQ_Y")):
        NF = len(cfg["heights"])
        tab = []
        for k in range(1, NF + 1):
            fx = (sf.get("EQ_X") or {}).get(str(k), (sf.get("EQ_X") or {}).get(k, [0]))
            fy = (sf.get("EQ_Y") or {}).get(str(k), (sf.get("EQ_Y") or {}).get(k, [0, 0]))
            fx = fx.get("fx", 0) if isinstance(fx, dict) else fx[0]
            fy = fy.get("fy", 0) if isinstance(fy, dict) else (fy[1] if len(fy) > 1 else 0)
            tab.append([k, _kN(float(fx) * scl), _kN(float(fy) * scl)])
        out += "<h4>ESM story forces Q<sub>i</sub> (7.6.3), unfactored</h4>" + _t(["level", "X (kN)", "Y (kN)"], tab)
    if sa.get("scale"):
        tab = [[d, _num(v.get("VB_rsa_kN"), 1), _num(v.get("VBbar_kN"), 1), _num(v.get("scale"), 3),
                _num(v.get("mass_participation"), 3)] for d, v in sa["scale"].items()]
        out += ("<h4>Response spectrum analysis (7.7)</h4><p>CQC with 5 % damping (7.7.5.3); base shear scaled up to "
                "V&#772;<sub>B</sub> from Ta (7.7.3.1); displacements are not scaled (7.7.3.2).</p>"
                + _t(["dir", "V_B RSA (kN)", "V&#772;_B (kN)", "scale", "mass participation"], tab))
    fd = sa.get("flexible_diaphragm") if isinstance(sa.get("flexible_diaphragm"), dict) else None
    if fd:
        # X01: IS 1893 Table 5(ii) (Amd 2) flexible-diaphragm run, in addition to the rigid case
        import html
        out += "<h4>Flexible-diaphragm 3-D dynamic analysis (Table 5(ii), Amd 2)</h4><p>%s</p>" % html.escape(
            str(fd.get("cite") or ""))
        # second wave H8 (review Ex8): say why the run was made, and that a regular plan does not need it
        _trig = fd.get("trigger")
        _ree = ((pkg or {}).get("irregularity") or {}).get("reentrant") or {}
        if _trig:
            out += "<p><b>Why this run was made:</b> %s%s.</p>" % (
                html.escape(RS.plain(str(_trig)).replace("cfg['flexible_diaphragm_analysis'] = True",
                                                         "declared in the job (cfg['flexible_diaphragm_analysis'] = True)")),
                "; the plan has no re-entrant corner, so Table 5(ii) does not require it here: it was run as declared "
                "and the members are designed for the envelope of the rigid and flexible runs"
                if _ree.get("irregular") is False else "")
        if fd.get("status") != "run":
            out += "<p><b>Not run:</b> %s</p>" % html.escape(str(fd.get("error")))
        else:
            out += "<p>%s</p>" % html.escape(str(fd.get("model") or ""))
            deck_ = fd.get("deck") if isinstance(fd.get("deck"), dict) else {}
            if any(isinstance(v, dict) and v.get("Gt_N_per_mm") is not None for v in deck_.values()):
                # the in-plane deck stiffness of each level (per-level cfg['diaphragm_stiffness'] or one record)
                out += _t(["level", "deck G t (N/mm)", "panels", "basis"],
                          [[k, _num(v.get("Gt_N_per_mm"), 0), v.get("panels"), html.escape(str(v.get("stiffness_basis") or ""))]
                           for k, v in sorted(deck_.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0)
                           if isinstance(v, dict)])
            tab = [[d, _num(v.get("rigid_VB_rsa_kN"), 1), _num(v.get("VB_rsa_kN"), 1), _num(v.get("VBbar_kN"), 1),
                    _num(v.get("scale"), 3), _num(v.get("mass_participation"), 3)]
                   for d, v in (fd.get("base_shear") or {}).items()]
            out += _t(["dir", "V_B RSA rigid (kN)", "V_B RSA flexible (kN)", "V&#772;_B (kN)", "scale (flexible)",
                       "mass participation (flexible)"], tab)
            Tf, Tr = fd.get("periods_s") or [], fd.get("periods_rigid_s") or []
            out += _t(["mode", "T rigid (s)", "T flexible (s)"],
                      [[i + 1, _num(Tr[i] if i < len(Tr) else None), _num(Tf[i] if i < len(Tf) else None)]
                       for i in range(min(6, max(len(Tf), len(Tr))))])
            env = fd.get("envelope") or {}
            if env:
                out += "<p>%s</p>" % html.escape(str(env.get("method") or ""))
                rows = [[g, PUB.symbol(f), _num(v.get("rigid"), 0), _num(v.get("flexible"), 0), _num(v.get("ratio"), 3)]
                        for g, fl in sorted((env.get("ratio_flexible_over_rigid_by_group") or {}).items())
                        for f, v in fl.items() if isinstance(v, dict) and (v.get("rigid") or v.get("flexible"))]
                out += _t(["group", "field", "rigid max (N / N-mm)", "flexible max (N / N-mm)", "flexible / rigid"],
                          rows)
    return out


def _wind_table(cfg):
    ws = (cfg.get("load_plan") or {}).get("wind_summary") or {}
    if not ws:
        return "<p class='cnote'>No wind summary in the load plan.</p>"
    keys = ["Vb_mps", "Vb_source", "Vb_note", "terrain_category", "terrain_basis", "k1", "k2", "k3", "k3_basis", "k4",
            "Kd", "Ka", "Ka_basis", "Kc", "Vz_mps", "pz_kNm2", "pd_kNm2", "Cpe_windward", "Cpe_leeward", "Cpi",
            "cyclone_belt", "VB_x_kN", "VB_y_kN"]
    # check fixes (2026-10-23, finding 5): the quantities named in words (IS 875 (Part 3) 6.3 / 7.2), not by their keys
    rows = [[PUB.wind_label(k), RS._e(PUB.humanise(ws.get(k)) if re.fullmatch(r"[a-z]+(?:_[a-z]+)+", str(ws.get(k)))
                                      else ws.get(k)) if isinstance(ws.get(k), str) else _num(ws.get(k))]
            for k in keys if ws.get(k) is not None]
    if ws.get("across_wind"):                  # X05: 10.3 across-wind case and 10.4 combination
        try:
            import india_combos as _IC
            awp = _IC.across_wind_patterns(cfg.get("load_plan") or {}, cfg)
            if awp["evaluated"]:
                for ref, sm in sorted(awp["summary"].items()):
                    rows.append([ref + " (10.3, acts along %s)" % sm["force_dir"],
                                 "Mc %s kN-m (%s); V %s kN at the levels (+%s kN at the base), M_base %s kN-m; "
                                 "applied with the along-wind case, both signs (10.4)"
                                 % (_num(sm["Mc_kNm"], 1), sm.get("basis"), _num(sm["V_kN"], 1),
                                    _num(sm["F_ground_kN"], 1), _num(sm["M_base_kNm"], 1))])
            else:     # second wave H8: 'not required' with the 9.1 basis where the load plan records it
                rows.append(["across-wind (10.3)", RS._e(RS.across_wind_text(ws, awp.get("reason")))])
        except Exception as ex:
            rows.append(["across-wind (10.3)", "error: %s" % ex])
    return ("<p>IS 875 (Part 3):2015: V<sub>z</sub> = V<sub>b</sub> k<sub>1</sub> k<sub>2</sub> k<sub>3</sub> "
            "k<sub>4</sub> (6.3); p<sub>z</sub> = 0.6 V<sub>z</sub><sup>2</sup> (7.2); p<sub>d</sub> = K<sub>d</sub> "
            "K<sub>a</sub> K<sub>c</sub> p<sub>z</sub> &ge; 0.7 p<sub>z</sub> (7.2).</p>"
            + _t(["Quantity", "Value"], rows) + RS.gust_factor_html(cfg))


def _governing(cfg):
    plan = cfg.get("load_plan") or {}
    ss = plan.get("seismic_summary") or {}
    ws = plan.get("wind_summary") or {}
    rows = []
    import report_first_wave as FW
    wb = FW.wind_base_shear(cfg)
    for d in ("X", "Y"):
        eq = ss.get("VB_%s_kN" % d.lower(), ss.get("VB_kN"))
        w = ws.get("VB_%s_kN" % d.lower(), wb.get(d))
        gov = "&mdash;"
        if eq is not None and w is not None:
            gov = "earthquake (1.5 EL)" if 1.5 * float(eq) >= 1.5 * float(w) else "wind (1.5 WL)"
        rows.append([d, _num(eq, 1), _num(w, 1), gov])
    return ("<p>Characteristic base shears; both are carried through every combination, so the governing "
            "effect is taken member by member.</p>" + _t(["dir", "V_B earthquake (kN)", "V_B wind (kN)",
                                                           "larger lateral"], rows))


def _flexible_vs_rigid(pkg):
    rvt = ((pkg or {}).get("diaphragm_7_6_4") or {}).get("rigid_vs_tributary") or {}
    if not rvt.get("rows"):
        return ""
    rows = [[r["dir"], _m(r["line_mm"]), _num(r["V_rigid_kN"], 1), _num(r["V_tributary_kN"], 1), _num(r["ratio"], 3)]
            for r in rvt["rows"]]
    lm = [[x["id"], _num(x["strength_DC"], 3), _num(x["scaled_DC"], 3)] for x in rvt.get("lateral_members") or []]
    return ("<h3>Flexible deck against the rigid model (IS 1893 7.6.4 / 7.8.2)</h3><p>" + rvt.get("text", "") +
            " Base shears per unit earthquake factor.</p>" +
            _t(["force dir", "line at (m)", "rigid model (kN)", "tributary (kN)", "ratio"], rows) +
            (_t(["lateral member group", "strength ratio", "x worst line ratio"], lm) if lm else "") +
            "<p><b>Conclusion:</b> %s.</p>" % rvt.get("conclusion", ""))


def _diaphragm_as_modelled(cfg, pkg):
    """First wave item 6: say what the analysis did, not what the brief asked for."""
    decl = str(cfg.get("diaphragm") or "rigid").lower()
    fd = ((pkg or {}).get("seismic_analysis") or {}).get("flexible_diaphragm")
    if isinstance(fd, dict) and fd.get("status") == "run":
        return ("rigid in-plane (master node per level) AND a flexible-diaphragm 3-D dynamic run; members designed for "
                "the envelope of the two (see Chapter 3)")
    if decl.startswith("flex"):
        rvt = ((pkg or {}).get("diaphragm_7_6_4") or {}).get("rigid_vs_tributary") or {}
        if rvt.get("conclusion"):
            return ("declared flexible (IS 1893 7.6.4): collectors, chords and the deck shear by tributary width; the "
                    "braced lines analysed with a rigid in-plane master node and the 7.8.2 torsion, then compared line "
                    "by line with the tributary shares (Chapter 3): " + rvt["conclusion"])
        return ("declared flexible, analysed with a rigid in-plane master node per level: the flexible-diaphragm "
                "distribution was <b>not compared</b> with the rigid model")
    return "rigid in-plane, master node per level"


def _modal_table(run):
    modes = run.get("modes") or []
    rows = []
    for i, m in enumerate(modes[:9]):
        T = m.get("T") if isinstance(m, dict) else None
        rows.append([i + 1, _num(T, 3), _num(m.get("mass_x"), 3), _num(m.get("mass_y"), 3), _num(m.get("rot"), 3)])
    if not rows and run.get("T"):
        rows = [[i + 1, _num(t, 3), "", "", ""] for i, t in enumerate(run["T"][:9])]
    return _t(["mode", "T (s)", "mass X", "mass Y", "rotation"], rows)


def _members(pkg):
    mem = (pkg or {}).get("members") or []
    if not mem:
        return "<p class='note'>No members in the calc package.</p>"
    rows = []
    for m in mem:
        i = m.get("inputs") or {}
        # second wave H1: the strength ratio and the slenderness ratio in their own columns (one 'D/C' mixed them)
        rows.append([m.get("id"), i.get("section"), i.get("n_elements", ""), i.get("governing_combo", ""),
                     _kN(i.get("P_comp_N")), _kN(i.get("P_tens_N")), _kNm(i.get("Mz_Nmm")), _kNm(i.get("My_Nmm")),
                     _kN(i.get("V_N")), RS.kl_cell(m)] + RS.member_cells(m))
    return ("<p>Strength ratio: the largest IS 800 member resistance or interaction ratio over the combinations. "
            "Slenderness: the governing KL/r against its IS 800 Table 3 limit (ratio in brackets). Both must be at most "
            "1.0; the strength ratio is the design headline.</p>"
            + _t(["group", "section", "n", "governing combination", "P<sub>c</sub> (kN)", "P<sub>t</sub> (kN)",
                  "M<sub>z</sub> (kN-m)", "M<sub>y</sub> (kN-m)", "V (kN)", "KL<sub>z</sub> / KL<sub>y</sub> (m)",
                  "strength ratio", "KL/r / limit (ratio)"], rows))


def _checks_table(checks, max_rows=400):
    rows = []
    for c in (checks or [])[:max_rows]:
        if not isinstance(c, dict):
            continue
        rows.append([c.get("name") or c.get("id") or "", str(c.get("member") or ""), _num(c.get("value")),
                     _num(c.get("limit")), _num(c.get("dc")), _ok(c.get("ok")), c.get("clause") or "",
                     c.get("source") or ""])
    return _t(["check", "member", "value", "limit", "D/C", "status", "Ref. (IS 800)", "source"], rows)


def _is800_s12_detailing(cfg, pkg):
    """Chapter 9 from calc_package.capacity_design (india_is800_s12.section12_checks)."""
    from is800_edition import design_edition
    chapter = "Clause 18" if design_edition(cfg) == "2026" else "Section 12"
    cap = (pkg or {}).get("capacity_design") or {}
    if cap.get("error"):
        return f"<p class='note'><b>{chapter} checks not evaluated:</b> {cap['error']}</p>"
    s12 = cap.get("section12") or {}
    checks = s12.get("checks") or []
    if not checks:
        return f"<p class='note'>No {chapter} checks recorded.</p>"
    fails = [c for c in checks if c.get("ok") is False]
    # engine checks 2 (review R3-2): a row not applicable (no_seismic: no seismic detailing applies, R2-1) is reported
    # as such, not as 'not evaluated' -- it does not block COMPLETE
    na = [c for c in checks if c.get("ok") is None and c.get("not_applicable")]
    notev = [c for c in checks if c.get("ok") is None and not c.get("not_applicable")]
    na_txt = ""
    if na:
        why = sorted({str(c.get("reason") or "no reason recorded") for c in na})
        na_txt = ", %d not applicable (%s)" % (len(na), RS._e("; ".join(why)))
    summ = (f"<p>System <b>{cap.get('system')}</b>, R = {_num(cap.get('R'))}: {len(checks)} checks, "
            f"{len(fails)} failing, {len(notev)} not evaluated (missing inputs block COMPLETE){na_txt}.</p>")
    by = {}
    for c in checks:
        by.setdefault(c.get("id"), []).append(c)
    rows = []
    for cid, cs in by.items():
        worst = max(cs, key=lambda c: (c.get("ok") is False, c.get("ok") is None and not c.get("not_applicable"),
                                        c.get("dc") if isinstance(c.get("dc"), (int, float)) else -1))
        nf = sum(1 for c in cs if c.get("ok") is False)
        nn = sum(1 for c in cs if c.get("ok") is None and not c.get("not_applicable"))
        nna = sum(1 for c in cs if c.get("ok") is None and c.get("not_applicable"))
        if nna == len(cs):
            val, lim = "not applicable (%s)" % RS._e(str(worst.get("reason") or "")), ""
        else:
            # second wave H8: forces in kN, moments in kN-m, width-thickness records as 'b/tf .., d/tw ..' (not N,
            # N-mm, dicts)
            val, lim = RS.s12_value(cid, worst.get("value")), RS.s12_value(cid, worst.get("limit"))
        row = [RS._e(PUB.check_label(cid)), len(cs), nf, nn] + ([nna] if na else []) + [
            val, lim, _num(worst.get("dc")), worst.get("clause") or ""]
        rows.append(row)
    return summ + _t(["check", "n", "failing", "not evaluated"] + (["not applicable"] if na else []) + [
        "worst value", "limit", "worst D/C", "Ref. (IS 800)"], rows)


def _connections(pkg):
    con = (pkg or {}).get("connections") or []
    rows = []
    for c in con:
        dem = c.get("demand") or {}
        # check fixes (2026-10-23, finding 5): demand keys printed as symbols (M<sub>design</sub>, not M_design)
        dtxt = "; ".join((f"{PUB.symbol(k[:-4])} = " + _kNm(v) + " kN-m") if k.endswith("_Nmm") else
                         (f"{PUB.symbol(k[:-2])} = " + _kN(v) + " kN") if k.endswith("_N") else
                         (f"{PUB.symbol(k[:-3])} = " + _num(v, 0) + " mm") if k.endswith("_mm") else
                         f"{PUB.symbol(k)} = {_num(v)}"
                         for k, v in dem.items() if isinstance(v, (int, float)))
        _ck = c.get("checks") or []
        chks = [x for x in (_ck.values() if isinstance(_ck, dict) else _ck) if isinstance(x, dict)]
        n_ok = sum(1 for x in chks if x.get("ok") is True)
        if isinstance(c.get("DC"), (int, float)):
            dc_txt = _num(c.get("DC"))
        elif chks and all(x.get("ok") is True for x in chks):
            # no strength ratio by design: a continuous member (no joint), a declared 'no splice' or a CJP
            # full-strength splice that is deemed to comply -- say which
            nm = str(chks[0].get("name") or "")
            dc_txt = ("no joint (continuous member)" if "continuity" in nm else
                      "CJP full strength: deemed to comply" if "cjp" in nm.lower() else
                      "no splice (continuous)" if "no_splice" in nm or "no splice" in nm.lower() else "n/a (%s)" % nm)
        else:
            dc_txt = "<b>not designed</b>"
        rows.append([c.get("id"), c.get("type"), dtxt, len(chks), n_ok, dc_txt])
    return _t(["connection", "type", "demand (incl. IS 800 12.2.3 where tagged)", "checks", "passing", "D/C"], rows)


def _serviceability(cfg, pkg, run):
    out = []
    dt = (pkg or {}).get("drift_table") or []
    if dt:
        rows = [[r["storey"], r["dir"], _num(r["drift"], 5), _num(r["limit"], 4), _num(r.get("dc"), 3), _ok(r.get("ok"))]
                for r in dt]
        out.append("<h3>Storey drift (IS 1893 7.11.1.1)</h3><p>Under V<sub>B</sub> with &gamma; = 1.0, measured at every "
                   "column line with the 7.8.2 design eccentricity, P-&Delta; with 1.0 DL + 1.0 LL. Limit 0.004 h "
                   "(soft storeys per Table 6(i) as screened).</p>"
                   + _t(["storey", "dir", "drift / h", "limit", "D/C", "status"], rows))
        try:
            out.append(_R()._img(_drift_fig(cfg, run), "Storey drift profile"))
        except Exception as ex:
            out.append(f"<p class='note'>[drift figure failed: {ex}]</p>")
    dc = (pkg or {}).get("deformation_compatibility")
    if isinstance(dc, dict):
        rows = [[c.get("element"), c.get("section"), _num(c.get("value")), _num(c.get("limit")), _ok(c.get("ok")),
                 c.get("cite") or ""] for c in (dc.get("checks") or [])[:30]]
        # second wave H8: say why there is nothing to check (the record's own reason), not a fixed sentence
        out.append("<h3>Deformation compatibility (IS 1893 7.11.2)</h3>" +
                   (_t(["element", "section", "value", "limit", "status", "basis"], rows) if rows else
                    "<p>No member to check: %s.</p>" % RS._e(str(dc.get("note") or "no member outside the lateral "
                                                                 "system requires the check").rstrip("."))))
        sep = dc.get("separation") or []
        if sep:
            out.append("<h4>Separation between adjacent units (7.11.3)</h4>" + _checks_table(sep))
    out.append(_R()._india_wind_serviceability_html(cfg))
    bd = (pkg or {}).get("beam_deflection") or []
    if bd:
        rows = [[r["section"], _m(r["span_mm"]), "roof" if r["roof"] else "floor", _num(r["delta_mm"], 2),
                 _num(r["limit_mm"], 2), _num(r["ratio"], 3)] for r in bd]
        out.append("<h3>Imposed-load deflection (IS 800 Table 6)</h3><p>%s</p>" % bd[0].get("cite", "")
                   + _t(["section", "span (m)", "level", "&delta; (mm)", "limit (mm)", "ratio"], rows))
    cs = (pkg or {}).get("crane_sway")
    if isinstance(cs, dict):
        out.append("<h3>Crane frame sway (IS 800 Table 6)</h3>" + _t(
            ["sway (mm)", "limit (mm)", "ratio", "basis"],
            [[_num(cs.get("sway_mm"), 2), _num(cs.get("limit_mm"), 2), _num(cs.get("ratio"), 3), cs.get("cite")]]))
    return "".join(out)


def _base_reactions(cfg, root):
    try:
        d = json.load(open(os.path.join(root, "design", "member_combo_forces.json")))
    except Exception:
        return "<p class='note'>Member combination forces not available.</p>"
    info = E.build(cfg, "Linear")
    base = {str(t) for (t, k, s, n1, n2) in info["ele"] if k == "col" and min(n1, n2) // 100000 == 0}
    Pc = Pt = V = 0.0
    for t, e in d.get("elements", {}).items():
        if t not in base:
            continue
        for lab, r in (e.get("records") or {}).items():
            if lab.startswith("SLS"):
                continue
            Pc = max(Pc, -r[0]); Pt = max(Pt, r[0]); V = max(V, abs(r[3]))
    return _t(["quantity (factored, all strength combinations)", "value"],
              [["max column compression at the base", _kN(Pc) + " kN"],
               ["max column tension (uplift) at the base", _kN(Pt) + " kN" + (" &mdash; <b>net uplift</b>" if Pt > 0 else "")],
               ["max column shear at the base", _kN(V) + " kN"]])


def _PM_stem(name):
    """H45: figure file stem of a (possibly 'units/<unit>') job name -- plot_model.fig_stem."""
    return str(name).replace("\\", "/").strip("/").replace("/", "__")


def _title_name(name):
    """H45: report title uses the basename of a 'units/<unit>' job name."""
    return os.path.basename(str(name).replace("\\", "/").rstrip("/")) or str(name)


def _grounding(cfg, name, pkg):
    R = _R()
    recs, _ = R._load_activity(name)
    cols = {}
    for r in recs:
        if r.get("tool") == "search_engineering_standards":
            mm = re.search(r"\[([A-Za-z0-9_]+)\]", r.get("detail", ""))
            if mm:
                cols[mm.group(1)] = cols.get(mm.group(1), 0) + 1
    retr = ((cfg.get("load_plan") or {}).get("retrieval") or [])
    stems = " ".join(str(x.get("stem") or x.get("collection") or x.get("cite") or "") for x in retr if isinstance(x, dict))
    cited = json.dumps(pkg or {})

    def n(prefix):
        return sum(v for k, v in cols.items() if k.upper().startswith(prefix.upper()))
    from is800_edition import design_edition
    edition = design_edition(cfg)
    is800_queries = n("engineering_standards_IS800_" + edition) + n("IS_800_" + edition)
    if edition == "2007":
        is800_queries += cols.get("engineering_standards_IS800", 0)
    items = [("IS 800:" + edition, is800_queries, "IS 800:" + edition in cited),
             ("IS 875 (loads)", n("engineering_standards_IS875"), "875" in stems),
             ("IS 1893 (earthquake)", n("engineering_standards_IS1893"), "1893" in stems)]
    rows = [[lab, q, "yes" if c else "no", "grounded" if (q or c) else "<b>MISSING</b>"] for lab, q, c in items]
    return "<h3>Grounding verification</h3>" + _t(["standard", "RAG queries (activity log)",
                                                   "cited in load plan / package", "status"], rows)


def _consistency(name, root, pkg):
    import html as _html
    try:
        import consistency
        issues = consistency.check(name, root=root, pkg=pkg, verbose=False)
    except Exception as ex:
        return f"<h3>Numerical self-consistency check</h3><p class='note'>[consistency check unavailable: {ex}]</p>"
    if not issues:
        return "<h3>Numerical self-consistency check</h3><p class='cnote'><b>PASS</b></p>"
    rows = []
    for i, iss in enumerate(issues):
        txt = _html.escape(str(iss))
        if "residue" in txt.lower():
            txt = "<span class='residue-quote'>%s</span>" % txt
        rows.append([str(i + 1), txt])
    return ("<h3>Numerical self-consistency check</h3>"
            f"<p class='note'><b>{len(issues)} item(s) to reconcile</b> before the report is final.</p>"
            + _t(["#", "issue"], rows))


def build_report_india(name, root):
    R = _R()
    cfg = E.CFG[name]
    from is800_edition import design_edition, REVIEW
    fourth = design_edition(cfg) == "2026"
    chapters = FOURTH_REVISION_CHAPTERS if fourth else CHAPTERS_IN
    def chapter(n, status=None):
        return _chapter(n, status, chapters)
    NF = len(cfg["heights"])
    pkg, pkgsrc = R._load_pkg(name, root)
    figdir = os.path.join(root, "figs"); os.makedirs(figdir, exist_ok=True)
    R._FIGDIR = figdir; R._FIGSEQ[0] = 0
    run = E.india_run_cached(cfg, name)
    parts = [f"<h1>{_title_name(name)} &mdash; structural analysis &amp; design report (IS 800 / IS 875 / IS 1893)</h1>",
             f"<p><b>{cfg.get('arch', '')}</b> &middot; generated {datetime.date.today()} &middot; units: kN, kN-m, "
             "m, mm, MPa (engine N-mm)</p>", RS.framing_html(name, cfg), RS.context_html(cfg), _toc(chapters)]
    if fourth:
        parts.insert(1, "<h2>IS 800:2026 &mdash; partial fourth-revision assessment</h2><p>" + REVIEW +
                     " Unqualified legacy clause numbers in the supporting worksheets refer to IS 800:2007.</p>")
        if (pkg or {}).get("compression_equation_review"):
            parts.insert(2, "<p>" + pkg["compression_equation_review"] + "</p>")
        stability = ((pkg or {}).get("is800_2026_analysis") or {}).get("stability", {})
        if stability:
            rows = [[label, "%.3f" % item["ratio"], item["method"]]
                    for label, item in stability["by_combination"].items()]
            parts.insert(2, "<h3>Frame stability (11.7)</h3><p>Load factor ratios are missing for %d combinations.</p>" %
                         len(stability["missing"]) + (_t(["Combination", "Buckling / ultimate factor", "Required analysis"], rows)
                                                      if rows else ""))
    RS.write_headline(root, pkg)              # second wave H1: design/headline.json for the site build / harness
    try:
        import plot_model as PM
        PM.figures(name, figdir, deformed_fig=bool(cfg.get("deformed_shape_figure")))
    except Exception as ex:
        parts.append(f"<p class='note'>[model figures failed: {ex}]</p>")

    # second wave H5 (item 13): the strengthening option for the rooftop PV inside the PV answer section
    _pv, _so = FW.pv_check_section(cfg, root), RS.strengthening_html(root)
    parts.append(_pv + (_so if (_pv or not _so) else "<h2>Rooftop solar PV check: strengthening</h2>" + _so))
    # 1
    parts.append(chapter(1))
    parts.append(_status_block(pkg))
    parts.append("<h3>Codes</h3>" + _codes_table(cfg, pkg))
    _pts = [E._xy_in(cfg, i, j) for k_ in range(1, NF + 1) for (i, j) in E.grid(cfg, k_)]
    Lx = max(p_[0] for p_ in _pts) - min(p_[0] for p_ in _pts)
    Ly = max(p_[1] for p_ in _pts) - min(p_[1] for p_ in _pts)
    parts.append("<h3>Building description</h3>" + _t(["Item", "Value"], [
        ["Building type", cfg.get("arch", "")], ["Levels in the model", NF],
        ["Plan extents", f"{_m(Lx)} m (X) &times; {_m(Ly)} m (Y)"],
        ["Grid", f"{cfg['NX']} &times; {cfg['NY']} bays @ {_m(cfg['SX'])} m / {_m(cfg['SY'])} m"],
        ["Storey heights (m)", ", ".join(_m(h) for h in cfg["heights"])],
        ["Height", RS.height_text(cfg, sum(cfg['heights']))],
        ["Occupancy", FW.occupancy_text(cfg)]]))
    material_basis = ("%s (product and thickness minima per IS 800:2026 Table 1 and the applicable product standard)" if fourth
                      else "IS 2062 (Part 1) %s (fy by thickness per IS 2062 Table 3)")
    parts.append("<h3>Materials</h3>" + _t(["Item", "Value"], [
        ["Steel (rolled sections and welded plates)", material_basis % (cfg.get("steel_grade") or "&mdash;")],
        ["Braces", "%s %s" % (cfg.get("brace_grade") or cfg.get("steel_grade") or "&mdash;", cfg.get("brace_process") or "")],
        ["E", "200 000 MPa"]]))
    parts.append(RS.assumptions_html(cfg, pkg))      # second wave H8: the design engineer's recorded assumptions
    try:
        parts.append(R._img(_plan_fig(cfg), "Plan grid (level 1)"))
    except Exception as ex:
        parts.append(f"<p class='note'>[plan figure failed: {ex}]</p>")
    parts.append(R._img(R._png_file_b64(os.path.join(figdir, "%s_orientation.png" % _PM_stem(name))),
                        "Section orientation (web/depth ticks; beam strong axis vertical)"))
    # 2
    parts.append(chapter(2))
    parts.append(_systems(cfg, pkg))
    parts.append("<h3>Collectors and chords</h3>" + _collectors(pkg))
    parts.append(_flexible_vs_rigid(pkg))
    parts.append("<h3>Irregularity screens (IS 1893 Tables 5 and 6, Amd 2)</h3>" + _irregularity(pkg)
                 + RS.part_level_note(cfg, pkg))         # check fixes (2026-10-23, finding 11): a part level's flags
    try:
        import viewer3d
        viewer3d.report_section(cfg, name, root)
    except Exception as ex:
        print(f"[report] viewer_3d.html generation failed: {ex}")
    # 3
    parts.append(chapter(3))
    parts.append("<h3>Gravity loads</h3>" + _gravity_table(cfg))
    parts.append(FW.imposed_reduction_section(cfg))
    parts.append(RS.snow_html(cfg, pkg))              # second wave H8: snow zone, s0, drift (IS 875 (Part 4):2021)
    parts.append("<h3>Earthquake (IS 1893 (Part 1):2016)</h3>" + _seismic_table(cfg, pkg, run)
                 + RS.base_shear_html(cfg, pkg, RS.plan_dims_m(cfg)))     # second wave H2 (item 12)
    parts.append("<h3>Wind (IS 875 (Part 3):2015)</h3>" + _wind_table(cfg))
    parts.append("<h3>Governing lateral load</h3>" + _governing(cfg))
    # 4
    parts.append(chapter(4))
    try:
        cases = R.load_cases(cfg)
        parts.append(R._combo_notes(cfg, cases))
        parts.append(R._combo_legend(cfg))
        parts.append("<p>The full list of %d combinations with their factors is in Appendix B.</p>" % len(cases))
    except Exception as ex:
        cases = []
        parts.append(f"<p class='note'><b>Combinations could not be generated:</b> {ex}</p>")
    # 5
    parts.append(chapter(5))
    parts.append(_t(["Assumption", "As modelled"], [
        ["Column bases", str((cfg.get("model") or {}).get("bases", cfg.get("base")))],
        ["Joints", str((cfg.get("model") or {}).get("joints", "&mdash;"))],
        ["Diaphragm", _diaphragm_as_modelled(cfg, pkg)],
        ["Second order", "P-&Delta; on every gravity state (Newton), laterals as linear increments"],
        ["Floor load distribution", str(cfg.get("floor_system") or "one-way")],
        ["Erection sequence (braces)", _erection_text(pkg)]]))
    parts.append(RS.ridge_restraint_html(cfg, pkg))   # second wave H7: true-slope portals, the ridge out of plane
    try:
        parts.append(R._img(R._joint_figure(cfg), "Modelled joint and base fixity", full=True))
    except Exception as ex:
        parts.append(f"<p class='note'>[joint figure failed: {ex}]</p>")
    parts.append("<h3>Modal properties</h3>" + _modal_table(run))
    parts.append("<h3>Analysis gates</h3>" + _t(["gate", "status"], [[PUB.gate_label(k), _ok(v)]
                                                                    for k, v in (run.get("chk") or {}).items()]))
    # 6
    parts.append(chapter(6))
    parts.append(_members(pkg))
    parts.append(RS.composite_scope_html(cfg, pkg))   # second wave H3 (item 9): bare-steel scope, deck span
    parts.append(FW.crane_runway_section(cfg, pkg))
    parts.append(FW.takeoff_section(cfg, pkg, root))
    if (pkg or {}).get("peb"):
        try:
            import peb_report as _PR
            parts.append(_PR.section(cfg, pkg, root))
        except Exception as ex:
            parts.append(f"<p class='note'>[PEB section failed: {ex}]</p>")
        parts.append(FW.premium_note(cfg, pkg))
    parts.append(RS.compliance_html(root))            # second wave H5 (item 13): cost of compliance, when supplied
    # 7
    parts.append(chapter(7))
    n_not = sum(1 for c in cases if (getattr(c, "meta", {}) or {}).get("notional"))
    if fourth:
        parts.append(f"<p>The model includes P-&Delta; effects and {n_not} combinations with notional loads. "
                     "Review second-order analysis and restraint assumptions under 11.3.6, 11.7 and 14.2.</p>")
    else:
        parts.append(f"<p>Every strength combination is solved second-order (P-&Delta;). IS 800 4.3.6 notional horizontal "
                     f"loads (0.5 % of the factored gravity per level) are applied in {n_not} gravity combinations in both "
                     "directions and signs. Effective lengths per IS 800 7.2 / Annex D as recorded in the member inputs.</p>")
    # 8
    parts.append(chapter(8))
    parts.append(_serviceability(cfg, pkg, run))
    # 9
    parts.append(chapter(9))
    parts.append(_is800_s12_detailing(cfg, pkg))
    # 10
    parts.append(chapter(10))
    parts.append(_connections(pkg))
    # 11
    parts.append(chapter(11))
    parts.append(_base_reactions(cfg, root))
    # 12
    parts.append(chapter(12, status="outside the analysis package"))
    # 13
    parts.append(chapter(13))
    parts.append(_grounding(cfg, name, pkg))
    parts.append(_consistency(name, root, pkg))
    # appendices
    parts.append("<h2>Appendix A &mdash; IS 800 checks by member group</h2>")
    for m in (pkg or {}).get("members") or []:
        parts.append(f"<h4>{m.get('id')}</h4>" + _checks_table(m.get("checks")))
    parts.append("<h2>Appendix B &mdash; Combinations analysed</h2>")
    if cases:
        parts.append(R._combo_table(cases))
    # second wave item 16: one citation style and 'design engineer' wording in the printed text; the activity log
    # (Appendix C) is a record of the run and is left as logged
    body = RS.tidy_html("".join(parts)) + R._activity_section(name)
    html = (f"<!doctype html><html><head><meta charset='utf-8'><title>{_title_name(name)} report</title>"
            f"<style>{R.CSS}{R.CHK_CSS}</style>{R.MATHJAX}</head><body>" + body + "</body></html>")
    fc = [0]

    def _fignum(_m):
        fc[0] += 1
        return f"<b>Figure {fc[0]}.</b>"
    html = re.sub("@@FIGNUM@@", _fignum, html)
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "report.html")
    open(path, "w", encoding="utf-8").write(html)
    print(f"[{name}] wrote {path}")
    return path
