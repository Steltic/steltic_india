"""IS 800:2026 re-size of the PEB golds (Dec 2026): the route patches, the 14.4.3 anchor minimum, the SCBF brace pick and
the 2026 class screen constants of the sizer."""
import os
import re
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [os.path.join(ROOT, "steel_engine"), os.path.join(ROOT, "scripts")]

import peb_autosize as A  # noqa: E402

SPEC_OMRF = {"seismic": {"zone": "II", "route": "OMRF", "R_consts": {"R_Y": "y", "R_X": "x"}}}
SPEC_SMRF = {"seismic": {"zone": "IV", "route": "SMRF_IS18168", "R_consts": {"R_Y": "y", "R_X": "x"}}}


def test_ndf_route_patch():
    ov, patch, rules, waivers, note = A.route_2026(SPEC_OMRF, "ndf", geometry={"storeys": 1})
    assert ov == {"R_Y": 1.5, "R_X": 1.5}
    assert patch["system_x"] == patch["system_y"] == patch["system"] == "NDF"
    assert patch["load_plan/seismic_summary/system"] == "NDF" and patch["ndf"] == {"storeys": 1}
    assert patch["is800_edition"] == "2026" and rules == {"_anchor_min_2026": True, "_strut_support_stiffeners": True}
    assert "18.3.5" in note


def test_ductile_route_patch_moves_smf_members_to_e250():
    _, patch, _, _, note = A.route_2026(SPEC_SMRF, "ductile")
    assert patch == {"is800_edition": "2026", "steel_grade": "E250 B0"} and "18.11.1" in note
    _, patch, _, _, _ = A.route_2026(SPEC_OMRF, "ductile")
    assert patch == {"is800_edition": "2026"}
    with pytest.raises(ValueError):
        A.route_2026(SPEC_OMRF, "market")


def test_2007_route_is_the_gold_basis_on_the_same_engine():
    ov, patch, rules, waivers, note = A.route_2026(SPEC_SMRF, "2007")
    assert ov == {} and rules == {} and patch == {"is800_edition": "2007"}
    assert waivers == A.DECLARATION_WAIVERS and "2007" in note


def test_waivers_cover_edition_notes_and_declarations_only():
    w = A.EDITION_2026_WAIVERS + A.DECLARATION_WAIVERS
    hit = lambda r: any(re.search(p, r) for p in w)  # noqa: E731
    assert hit("Fourth-revision review is open for the frame analysis under 11.7, ...")
    assert hit("14.1.2.1 prints a plus under the radical; Table 8 gives different factors.")
    assert hit("capacity_design.checks.joint_rigidity@J100001-Y not evaluated")
    assert hit("connection 'conn-brace-WPB160X160X30.44' / brace end: 12.4.1_bolt_type: not evaluated (found:false / DC None)")
    assert not hit("capacity_design.checks.frame_member_class@e12 fails (pass/ok false)")
    assert not hit("secondary_member 'gable-rafter-as-girder-chord' / IS 800 member check: not evaluated (found:false / DC None)")
    assert not hit("member 'roof-WI500X200X12X6' / IS 800:2026 member resistance: ok:false")


def test_anchor_minimum_raises_slab_bases_only():
    slab = {"anchors": {"n_total": 4, "n_tension": 2}}
    gusset = {"anchors": {"n_total": 4}, "stiffeners": {"t_mm": 10}}
    six = {"anchors": {"n_total": 6}}
    cfg = {"connections": {"bases": [slab, gusset, six]}}
    out = A.raise_anchor_minimum(cfg)
    assert slab["anchors"] == {"n_total": 6, "n_tension": 2}
    assert gusset["anchors"]["n_total"] == 4 and six["anchors"]["n_total"] == 6
    assert out == [("connections/bases[0]", 4, 6)]
    assert A.raise_anchor_minimum(cfg) == []                       # idempotent


def test_class_rows_screened():
    assert A.CLASS26_ROWS["frame_member_class"] == "compact"
    assert {A.CLASS26_ROWS[k] for k in ("smf_beam_class", "smf_column_class", "scbf_column_plastic")} == {"plastic"}


def test_plastic_brace_pick():
    import peb_resize_2026 as R
    import sections as S
    pick = R.plastic_brace("WPB160X160X30.44")
    assert pick.startswith("WPB") and pick != "WPB160X160X30.44"
    p0, p = S.props("WPB160X160X30.44"), S.props(pick)
    assert p["A"] >= p0["A"] and min(p["rx"], p["ry"]) >= min(p0["rx"], p0["ry"])
    assert R.plastic_brace(pick) == pick


def test_strut_support_stiffeners_declared_for_welded_struts_only():
    chord = {"id": "gable-rafter-as-girder-chord", "kind": "strut", "section": "WI350X160X8X5"}
    angle = {"id": "brace", "kind": "strut", "section": "ISA75X75X6"}
    kept = {"id": "k", "kind": "strut", "section": "WI300X150X8X5", "support_stiffeners": False}
    cfg = {"secondary_members": [chord, angle, kept, {"id": "p", "kind": "purlin", "section": "WI200X100X6X4"}]}
    assert A.declare_strut_support_stiffeners(cfg) == ["gable-rafter-as-girder-chord"]
    assert chord["support_stiffeners"] is True and "support_stiffeners" not in angle and kept["support_stiffeners"] is False


def test_secondary_strut_passes_support_stiffeners_to_the_2026_check():
    import design_pipeline as DP
    import sections as S
    S.register_welded_I("WI350X160X8X5", 350, 160, 8, 5)
    s_ = {"id": "c", "kind": "strut", "section": "WI350X160X8X5", "L_mm": 7500.0, "LLT_mm": 3000.0,
          "demands": [{"combo": "1.5DL+1.5WL", "P_N": 60e3, "M_Nmm": 8e6, "V_N": 20e3}]}
    cfg = {"is800_edition": "2026", "steel_grade": "E350"}
    bare = DP.secondary_strut_checks(cfg, s_)
    stiff = DP.secondary_strut_checks(cfg, dict(s_, support_stiffeners=True))
    assert bare["DC"] is None                                   # 15.4.2.2(a): stiffeners not declared
    assert isinstance(stiff["DC"], float)


def test_base_widened_for_an_18_12_2_key():
    base = {"B_mm": 260.0, "L_mm": 400.0, "t_plate_mm": 20.0, "fck_MPa": 30.0}
    cfg = {"connections": {"column_base": {"gable": base}}}
    need = 1.0e6                                     # 1000 kN: no key under a 260 mm side (b <= 250)
    assert A.size_key(need, 30.0, b_max=260.0)[0] == "none_fits"
    w = A.widen_for_key(cfg, "gable", 0.95e6, 30.0, 1.0)
    # the concrete grade rises first (no steel): the key's bearing 0.45 fck b (h - 25) under the declared plate
    assert w and w["plan"] == {"fck_MPa": w["fck"]} and 30.0 < w["fck"] <= 50.0 and w["b_max"] == 260.0
    assert A.size_key(0.95e6, 30.0, b_max=260.0)[0] == "none_fits"
    assert A.shear_key(*w["key"], A.plate_fy(w["key"][1], "E250"), w["fck"])["capacity_N"] >= 0.95e6
    w = A.widen_for_key(cfg, "gable", 1.3e6, 30.0, 1.0)          # beyond M50 under 260 mm: the plate widens too
    assert w and w["plan"]["fck_MPa"] == 50.0 and 260.0 < w["plan"]["B_mm"] <= 400.0
    assert w["key"][0] <= w["b_max"] == w["plan"]["B_mm"]
    assert A.shear_key(*w["key"], A.plate_fy(w["key"][1], "E250"), 50.0)["capacity_N"] >= 1.3e6
    assert A.widen_for_key(cfg, "gable", 1.0e8, 30.0, 1.0) is None          # nothing up to square
    assert A.widen_for_key(cfg, "missing", need, 30.0, 1.0) is None


def test_patch_connections_writes_the_widened_plan():
    base = {"B_mm": 260.0, "L_mm": 400.0, "t_plate_mm": 20.0, "fck_MPa": 30.0,
            "shear_key": {"size": "cruciform 2 x 250 x 56, 300 deep"}}
    cfg = {"connections": {"column_base": {"gable": base}}}
    slot = [s for s, k in A.base_slots(cfg["connections"]) if k == "gable"][0]
    A.patch_connections(cfg, {slot: {"key": [300.0, 40.0, 300.0], "fck": 30.0, "plan": {"B_mm": 320.0}}}, {})
    assert base["B_mm"] == 320.0 and base["peb_levers_plan_widened"] == {"B_mm": 320.0}
    assert "300 x 40" in base["shear_key"]["size"]


def test_base_clear_height_declared_on_sfrs_bases_only():
    fixed = {"fixed": True}
    pinned = {"fixed": False}
    sfrs_pin = {"fixed": False}
    kept = {"fixed": True, "Hc_mm": 8000.0}
    cfg = {"connections": {"column_base": {"a": fixed, "b": pinned, "c": kept, "lateral_col:W": sfrs_pin}}}
    assert A.declare_base_clear_height(cfg, 9900.0) == {"a": 9900.0}
    assert fixed["Hc_mm"] == 9900.0 and "Hc_mm" not in pinned and kept["Hc_mm"] == 8000.0 and "Hc_mm" not in sfrs_pin
    assert A.declare_base_clear_height(cfg, {"fixed": 1.0, "lateral_pinned": 14900.0}) == {"lateral_col:W": 14900.0}
    assert sfrs_pin["Hc_mm"] == 14900.0 and "Hc_mm" not in pinned


def test_stiffened_plans_grow_length_and_width_smallest_area_first():
    plans = A.stiffened_plans({"B_mm": 500.0, "L_mm": 1100.0})
    assert len(plans) == 21 * 21 - 1
    area = [p.get("L_mm", 1100.0) * p.get("B_mm", 500.0) for p in plans]
    assert area == sorted(area)
    assert plans[0] == {"L_mm": 1120.0}                       # +20 on L adds less area than +20 on B
    assert {"L_mm": 1300.0, "B_mm": 600.0} in plans and {"L_mm": 1500.0, "B_mm": 900.0} == plans[-1]


def test_worst_first_drops_duplicate_cases_and_leads_with_the_heaviest():
    e1 = {"el": 1, "sec": "S", "cases": [(1e5, 2e8, 0.0, 1e5), (1e5, 9e8, 0.0, 1e5), (1.0001e5, 2.0001e8, 0.0, 1e5)]}
    e2 = {"el": 2, "sec": "S", "cases": [(1e5, 9e8, 0.0, 1e5)]}
    e3 = {"el": 3, "sec": "S", "cases": [(1e5, 1e9, 0.0, 1e5)]}
    out = A.worst_first([e1, e2, e3])
    assert [e["el"] for e in out] == [3, 1]                    # e2 only repeats a case of e1
    assert out[1]["cases"] == [(1e5, 9e8, 0.0, 1e5), (1.0001e5, 2.0001e8, 0.0, 1e5)]   # heaviest of the pair kept
