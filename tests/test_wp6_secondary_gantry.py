"""WP6-fix: numeric IS 800 checks for declared secondary members (purlins / joists / filler beams) and the gantry
girder -- the demand-only records blocked COMPLETE for every job that declared them (Ex13/14/15 gold runs)."""
import os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))
import design_pipeline as DP
import india_loads as IL
import sections as S


def _cfg():
    import engine3d as E
    E.activate_si_units()
    return {"units": "N-mm", "steel_grade": "E250 B0", "D_roof": 0.85, "D_floor": 3.0, "Lr": 0.75, "L_floor": 4.0,
            "partition_load_kNm2": 1.0, "snow": 0.0}


def test_secondary_member_purlin_checks_numeric():
    cfg = _cfg()
    s_ = {"id": "roof purlin", "section": "MB200", "span_mm": 7500.0, "spacing_mm": 1500.0, "level": "roof",
          "wind_uplift_kNm2": 1.2, "LLT_sag_mm": 1500.0, "LLT_hog_mm": 2500.0}
    rec = DP.secondary_member_demand(cfg, s_)
    labs = [r["combo"] for r in rec["demands"]]
    assert "1.5DL+1.5LL" in labs and "0.9DL+1.5WL(uplift)" in labs
    w = 1.5 * (0.85 + 0.75) * 1.5                                     # kN/m -> N/mm without self-weight
    assert rec["demands"][0]["w_N_per_mm"] == pytest.approx(w + 1.5 * rec["self_weight_N_per_mm"], abs=2e-3)
    assert rec["demands"][0]["M_Nmm"] == pytest.approx(rec["demands"][0]["w_N_per_mm"] * 7500.0 ** 2 / 8.0, rel=1e-3)
    up = rec["demands"][-1]
    assert up["sign"] == "hogging" and up["w_N_per_mm"] < 0
    chk = DP.secondary_member_checks(cfg, s_, rec)
    assert isinstance(chk["DC"], float) and chk["DC"] > 0
    names = [c["name"] for c in chk["checks"]]
    assert any("Table 6 deflection" in n for n in names)
    assert all(isinstance(c.get("dc"), float) and c.get("ok") is not None for c in chk["checks"])
    # a member too small for the span fails, a bigger one passes
    rec2 = DP.secondary_member_demand(cfg, dict(s_, section="MB100"))
    assert DP.secondary_member_checks(cfg, dict(s_, section="MB100"), rec2)["DC"] > 1.0


def test_secondary_member_extra_case_drift_snow():
    cfg = _cfg()
    s_ = {"id": "lean-to beam", "section": "NPB300X150X36.53", "span_mm": 6000.0, "spacing_mm": 1500.0, "level": "roof",
          "LLT_sag_mm": 1500.0, "extra_cases": [{"label": "1.5DL+1.5SL(drift)", "w_kNm2": 1.5 * (0.85 + 5.44),
                                                 "service_w_kNm2": 5.44, "cite": "IS 875-4 5.2.4"}]}
    rec = DP.secondary_member_demand(cfg, s_)
    assert rec["demands"][-1]["combo"] == "1.5DL+1.5SL(drift)"
    assert rec["demands"][-1]["w_N_per_mm"] == pytest.approx(1.5 * (0.85 + 5.44) * 1.5 + 1.5 * rec["self_weight_N_per_mm"], abs=2e-3)
    chk = DP.secondary_member_checks(cfg, s_, rec)
    assert chk["DC"] is not None


EX14 = {"capacity_kN": 200.0, "crab_kN": 40.0, "bridge_kN": 180.0, "span_mm": 19500.0, "hook_approach_mm": 1000.0,
        "wheel_base_mm": 3500.0, "gantry_span_mm": 9000.0, "class": "III", "type": "electric",
        "gantry_section": "NPB700X250X171.48", "gantry_LLT_mm": 4500.0, "rail_foot_mm": 100.0,
        "fatigue": {"detail_category_MPa": 112.0, "cycles": 2.0e6, "gamma_mft": 1.35, "cite": "EOR: Table 26 detail category 112 (rolled section), 2e6 cycles"}}


def test_gantry_girder_checks_numeric():
    cfg = dict(_cfg(), crane=EX14)
    gd = IL.gantry_girder_demands(cfg)
    g = DP.gantry_girder_checks(cfg, gd)
    names = [c["name"] for c in g["checks"]]
    assert any("biaxial" in n for n in names) and any("web bearing" in n for n in names)
    assert any("vertical deflection" in n for n in names) and any("fatigue" in n for n in names)
    assert all(isinstance(c.get("dc"), float) for c in g["checks"]), [c for c in g["checks"] if c.get("dc") is None]
    assert isinstance(g["DC"], float)
    # factored vertical moment = 1.5 x (M_vertical with impact) + 1.5 x self-weight moment
    p = S.props("NPB700X250X171.48")
    from static_model import STEEL_UNIT_WEIGHT_N_PER_MM3 as SW
    Msw = p["A"] * SW * 9000.0 ** 2 / 8.0
    assert g["factored"]["Mz_Nmm"] == pytest.approx(1.5 * gd["M_vertical_Nmm"] + 1.5 * Msw, rel=1e-6)
    # unrestrained over 9 m the same section is over-stressed (HREX3-Ex14-01 recheck: D/C 1.54 unrestrained)
    g2 = DP.gantry_girder_checks(dict(cfg, crane=dict(EX14, gantry_LLT_mm=9000.0)), gd)
    bi = lambda gg: next(c["dc"] for c in gg["checks"] if "biaxial" in c["name"])
    assert bi(g2) > bi(g) > 1.0
    # top-flange cap (surge channel, EOR data) raises the lateral stiffness and the surge capacity
    cap = dict(EX14, top_flange_cap={"Iy_mm4": 4.0e8, "Zpy_mm3": 1.8e6, "cite": "EOR: MC300 cap on the top flange"})
    g4 = DP.gantry_girder_checks(dict(cfg, crane=cap), gd)
    lat = lambda gg: next(c["dc"] for c in gg["checks"] if "lateral deflection" in c["name"])
    assert lat(g4) < lat(g) and bi(g4) < bi(g)
    # no fatigue declaration -> that row is not evaluated and DC is None (blocks COMPLETE)
    g3 = DP.gantry_girder_checks(dict(cfg, crane={k: v for k, v in EX14.items() if k != "fatigue"}), gd)
    assert g3["DC"] is None


@pytest.mark.parametrize("cap", [{}, {"Iy_mm4": 4e8}, {"Zpy_mm3": 1.8e6, "Iy_mm4": 4e8}])
def test_fourth_revision_keeps_gantry_ltb_and_top_flange_surge(cap):
    cfg = dict(_cfg(), is800_edition="2026", crane=dict(EX14))
    cfg["crane"]["top_flange_cap"] = cap
    demands = IL.gantry_girder_demands(cfg)
    result = DP.gantry_girder_checks(cfg, demands)
    row = next(r for r in result["checks"] if r["name"].startswith("gantry biaxial"))
    import india_is800 as I8
    section = EX14["gantry_section"]
    length = EX14["gantry_span_mm"]
    actions = result["factored"]
    member = dict(id="runway", role="beam", section=section, grade=cfg["steel_grade"],
                  L_mm=length, Kz=1.0, Ky=1.0, LLT_sag_mm=EX14["gantry_LLT_mm"], LLT_hog_mm=length)
    weak = 0.0 if "Zpy_mm3" in cap else 2.0 * actions["M_surge_Nmm"]
    force = dict(combo="crane", P_N=0, Mz_mid_Nmm=actions["Mz_Nmm"], My_i_Nmm=weak,
                 My_j_Nmm=weak, Vy_N=actions["V_N"], Vz_N=0)
    member_result = I8.member_check_is800(member, [force], cfg=cfg)
    bending = member_result["per_combo"][0]["checks"][0]
    flange = cap["Zpy_mm3"] * member_result["fy_MPa"] / 1.10 if "Zpy_mm3" in cap else bending["Mdy_Nmm"] / 2
    expected = actions["Mz_Nmm"] / bending["Mdz_LTB_Nmm"] + actions["M_surge_Nmm"] / flange
    assert row["dc"] == pytest.approx(expected, rel=1e-6)
    assert "IS 800:2026" in row["clause"]


def test_table3_row_by_member_action():
    """WP6-fix: IS 800 Table 3 row (iv) 300 on LLT/ry for a beam with no axial compression; row (i) 180 stays for
    members in compression under DL + LL; row (iii) 250 when compression comes only from EQ / WL combinations."""
    import india_is800 as I8
    _cfg()
    mem = {"id": "b", "section": "NPB450X190X67.16", "grade": "E250 B0", "role": "beam", "L_mm": 8500.0, "Kz": 1.0, "Ky": 1.0,
           "LLT_sag_mm": 600.0, "LLT_hog_mm": 2833.0}
    cf = [{"combo": "1.5DL+1.5LL", "P_N": 0.0, "Mz_i_Nmm": -2.0e8, "Mz_j_Nmm": -2.0e8, "Mz_mid_Nmm": 2.5e8, "Vy_N": 1.5e5}]
    r = I8.member_check_is800(mem, cf)
    t3 = r["table3_slenderness"]
    assert t3["limit"] == 300 and t3["value"] == pytest.approx(2833.0 / 41.1, rel=0.02) and t3["ok"]
    assert r["ok"] and r["dc"] < 1.0
    # the same beam with a DL+LL axial compression -> row (i) 180 on KL/r (8500 / 41.1 = 207 > 180)
    r2 = I8.member_check_is800(mem, [dict(cf[0], P_N=5.0e4)])
    assert r2["table3_slenderness"]["limit"] == 180 and not r2["table3_slenderness"]["ok"]
    # compression only in an EQ combination (collector) -> row (iii) 250
    r3 = I8.member_check_is800(mem, cf + [dict(cf[0], combo="1.5DL+1.5EQ_X", P_N=5.0e4)])
    assert r3["table3_slenderness"]["limit"] == 250


def test_construction_stage_skips_deck_parallel_beams():
    """WP6-fix: with deck_span declared, beams parallel to the deck span carry no wet-deck load in the WP2.9
    construction-stage check (the tie beams were failing at D/C 6.8 under a full-bay wet load they never see)."""
    import india_connection_design as CD
    cfg = dict(_cfg(), SX=8500.0, SY=8500.0, deck_span="X", composite_scope="bare_steel",
               construction_stage={"D_wet_kNm2": 3.0, "L_const_kNm2": 0.75, "LLT_mm": 2833.0})
    mem = [{"inputs": {"role": "floor", "section": "NPB300X165X45.76", "length_mm": 8500.0}, "DC": 0.1},
           {"inputs": {"role": "floor", "section": "NPB600X220X154.47", "length_mm": 8500.0}, "DC": 0.9}]
    rec = CD.composite_design_record(cfg, mem, beam_dirs={"NPB300X165X45.76": {"X"}, "NPB600X220X154.47": {"Y"}})
    cs = next(s for s in rec["slots"] if s["component"] == "construction_stage")
    assert cs["detail"]["section"] == "NPB600X220X154.47" and cs["DC"] < 1.0
    rec2 = CD.composite_design_record(cfg, mem, beam_dirs={"NPB300X165X45.76": {"Y"}, "NPB600X220X154.47": {"Y"}})
    cs2 = next(s for s in rec2["slots"] if s["component"] == "construction_stage")
    assert cs2["detail"]["section"] == "NPB300X165X45.76" and cs2["DC"] > 1.0


def test_table5_square_plan_first_band():
    """WP6-fix: IS 875-3 Table 5 for a square plan (l/w = 1.0) resolves to the '1 <= l/w <= 3/2' band in every
    height band (the 17 x 17 m gym was refused with h/w 0.47, l/w 1.0)."""
    import india_wind_tables as WT
    for hw in (0.47, 1.0, 2.0):
        r = WT.cpe_walls(hw, 1.0, 0.0)
        assert r["found"], r
        assert r["Cpe"]["A"] in (0.7, 0.8)
    mw = WT.lowrise_member_wind(1.0, 8.0, 17.0, 17.0, 0.0, 0.05, ridge_axis="X")
    assert mw["found"] and len(mw["patterns"]) == 4


def test_member_wind_rows_pass_table4_validation():
    """WP6-fix: the generated member-wind rows (1.2DL+1.2LL+1.2WM.., +0.6WM..) carry the lateral factor in fWM and
    must validate against IS 800 Table 4 (the gym run was blocked by its own generator's rows)."""
    import india_loads as IL
    rows = [{"label": "1.2DL+1.2LL+1.2WM0+", "fD": 1.2, "fL": 1.2, "fLr": 1.2, "fWM": 1.2},
            {"label": "1.2DL+1.2LL+0.6WM0+", "fD": 1.2, "fL": 1.2, "fLr": 1.2, "fWM": 0.6},
            {"label": "0.9DL+1.5WM0-", "fD": 0.9, "fL": 0.0, "fLr": 0.0, "fWM": 1.5}]
    assert IL.validate_table4(rows) == []
    assert IL.validate_table4([{"label": "x", "fD": 1.2, "fL": 1.2, "fLr": 0.0, "fWM": 0.9}])


def test_sfrs_beam_one_end_rigid_needs_column_node():
    """WP6-fix: a beam pinned at one end and rigid at a hanging mid node (two-element girder, no column there) is a
    gravity member; the one-end-rigid moment-frame rule needs the rigid end at a column node."""
    import engine3d as E
    reg = {1: ("col", "WPB300X300X88.34", E.ntag(0, 0, 0), E.ntag(0, 0, 1)),
           2: ("beam", "NPB700X250X171.48", E.ntag(0, 0, 1), E.ntag(0, 1, 1)),      # I pinned at the column, rigid at the hanging node
           3: ("beam", "NPB700X250X171.48", E.ntag(0, 1, 1), E.ntag(0, 2, 1)),
           4: ("beam", "NPB400X180X66.31", E.ntag(0, 0, 1), E.ntag(1, 0, 1))}       # corner-bay MF beam: rigid at the column
    info0 = {"beam_rel": {2: ("I", "none"), 3: ("J", "none"), 4: ("J", "none")},
             "moment_nodes": {E.ntag(0, 1, 1), E.ntag(0, 0, 1)}}
    tags = DP.sfrs_beam_tags(reg, info0)
    assert 2 not in tags and 3 not in tags and 4 in tags


def test_builtup_box_section_registry_and_checks():
    """WP6-fix: built-up welded box sections (L6) -- properties from the four plates, IS 800 Table 2 internal-element
    classification, Table 10 welded-box class, no LTB (8.2.2(b)), two-web shear area; member_check_is800 runs."""
    import sections as S, engine3d as E, india_is800 as I8
    E.activate_si_units()
    p = S.register_box("BOX600X600X32", 600.0, 600.0, 32.0, 32.0)
    assert S.props("BOX600X600X32")["A"] == pytest.approx(2 * 600 * 32 + 2 * 536 * 32)
    assert p["section_type"] == "box" and abs(p["rx"] - 232.0) < 5.0
    assert E.Ipack("BOX600X600X32")[0] == pytest.approx(p["A"])
    sc = I8.section_class_table2(p, 240.0)
    assert sc["section_class"] == "plastic"                     # (600 - 64)/32 = 16.8 < 29.3 eps; 536/32 = 16.8 < 84 eps
    assert I8.buckling_class_for_section(p, "y")["buckling_class"] in ("b", "c")
    comp = I8.compression_capacity(p, 240.0, KLz_mm=6600.0, KLy_mm=6600.0)
    assert comp["found"] and comp["Pd_N"] > 12.0e6                # > 12 MN at 6.6 m
    sh = I8.shear_capacity(p, 240.0, axis="z")
    assert sh["Av_mm2"] == pytest.approx(2 * 536 * 32)
    mem = {"id": "c", "section": "BOX600X600X32", "grade": "E250 B0", "role": "column", "L_mm": 6600.0, "Kz": 1.0, "Ky": 1.0}
    r = I8.member_check_is800(mem, [{"combo": "1.5DL+1.5LL", "P_N": 10.5e6, "Mz_i_Nmm": 1.0e8, "Mz_j_Nmm": -1.0e8,
                                     "My_i_Nmm": 5.0e7, "My_j_Nmm": 0.0, "Vy_N": 5.0e4, "Vz_N": 0.0}])
    assert r["found"] and r["ok"] and 0.7 < r["dc"] < 1.0
    # cfg registration
    S.register_custom_sections({"custom_sections": {"BOX500X500X25": {"type": "box", "B_mm": 500, "D_mm": 500, "tf_mm": 25, "tw_mm": 25}}})
    assert "BOX500X500X25" in S.CUSTOM
