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
