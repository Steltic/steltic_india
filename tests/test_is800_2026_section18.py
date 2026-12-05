"""IS 800:2026 Section 18 (phase 4 of the fix, Dec 2026): owner rulings S10, R5, R7 and the S3-S8 provisions, plus
the 13.2 tension fallback for members without declared end-connection geometry."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_is800_2026 as new  # noqa: E402
import india_is800_s12 as S12  # noqa: E402
import india_seismic_gates as G  # noqa: E402
import sections  # noqa: E402

EDITION = {"is800_edition": "2026", "zone": "II"}
SECTION = "NPB400X180X57.38"
P = sections.props(SECTION, unit_system="N-mm")


def col(id_="c", **kw):
    return dict(id=id_, section=SECTION, grade="E250B0", role="column", L_mm=4000, **kw)


def beam(id_="b", **kw):
    return dict(id=id_, section=SECTION, grade="E250B0", role="beam", L_mm=6000, **kw)


# ---------------------------------------------------------------------------------------------- S10 bases
def test_base_capacity_moment_only_with_earthquake_cases():
    base = dict(id="b", column_member_id="c", type="embedded", fixed=True, capacity_Nmm=1e12, capacity_N=1e9,
                source="calculation", cite="socket design",
                load_cases=[dict(combo="1.5DL+1.5LL", P_N=300e3, M_Nmm=10e6, V_N=5e3, seismic=False),
                            dict(combo="1.2DL+1.2LL+1.2EL", P_N=200e3, M_Nmm=20e6, V_N=8e3, seismic=True)])
    r = S12.base_checks("OMF", dict(members=[col()], bases=[base]), EDITION)[0]
    by = {c["combo"].split(" [")[0]: c for c in r["per_case"]}
    assert by["1.5DL+1.5LL"]["Mz_Nmm"] == pytest.approx(10e6)                      # its own moment
    assert by["1.2DL+1.2LL+1.2EL"]["Mz_Nmm"] == pytest.approx(1.2 * 250 * P["Zx"])  # 18.12.1 capacity moment
    assert "S10" in r["cite"]


# ---------------------------------------------------------------------------------------------- R5 OMF SCWB
def _joint(with_above):
    cols = [dict(member_id="c1", position="below", P_N=0.0)]
    if with_above:
        cols.append(dict(member_id="c2", position="above", P_N=0.0))
    return dict(id="J1", frame_dir="X", columns=cols, beams=[dict(member_id="b1"), dict(member_id="b2")][:len(cols)])


def test_omf_roof_knee_exempt_and_ratio_of_one_passes():
    md = dict(members=[col("c1"), col("c2"), beam("b1"), beam("b2")], is800_edition="2026", forces={})
    roof = S12.scwb_joint(_joint(False), md, ordinary=True)
    assert roof["ok"] is True and roof["note"] == "roof joint" and "R5" in roof["cite"]
    inner = S12.scwb_joint(_joint(True), md, ordinary=True)
    assert inner["value"] == pytest.approx(1.0) and inner["ok"] is True and inner["sense"] == ">="


# ---------------------------------------------------------------------------------------------- R7 per-direction R
def test_R_resolved_per_direction_supersedes_declared_2007_value():
    cfg = dict(EDITION, system="OMRF+OCBF", system_y="OMRF", system_x="OCBF", R_x=4.0, R_y=3.0)
    r = G.resolve_system_R(cfg)
    assert r["R_y"] == pytest.approx(4.0) and r["R_y_superseded"] == pytest.approx(3.0) and "R7" in r["R_y_basis"]
    assert r["R_x"] == pytest.approx(4.0)
    kept = G.resolve_system_R(dict(cfg, R_declared_governs=True))
    assert kept["R_y"] == pytest.approx(3.0)
    old = G.resolve_system_R(dict(cfg, is800_edition="2007"))
    assert old["R_y"] == pytest.approx(3.0)


# ---------------------------------------------------------------------------------------------- 13.2 fallback
def test_tension_without_connection_geometry_uses_gross_yield_and_flags():
    t = new.tension_capacity(P, 250.0, 410.0, None)
    assert t["found"] and t["complete"] is False and t["Td_N"] == pytest.approx(P["A"] * 250.0 / 1.1)
    r = new.member_check(dict(col(), Kz=1, Ky=1), [dict(combo="W", P_N=-100e3, Vy_N=0.0)])
    assert r["found"] and any("13.3 rupture" in f for f in r["flags"])


# ---------------------------------------------------------------------------------------------- S5 built-up braces
def test_built_up_brace_tack_spacing_and_bolts():
    m = dict(id="br", section=SECTION, built_up=True, tack_spacing_mm=600, element_r_min_mm=20)
    rows = {r["id"]: r for r in S12.built_up_brace_checks("OCBF", m, P, 100.0)}
    assert rows["built_up_tack_spacing"]["value"] == pytest.approx(30.0) and rows["built_up_tack_spacing"]["ok"]
    assert rows["built_up_tack_spacing"]["clause"] == "IS 800:2026 18.7.2.5"
    assert rows["built_up_bolts_middle_quarter"]["ok"] is None
    sc = {r["id"]: r for r in S12.built_up_brace_checks("SCBF", dict(m, tack_fastener="bolt", tack_spacing_mm=900),
                                                         P, 100.0)}
    assert sc["built_up_tack_spacing"]["ok"] is False and sc["built_up_no_bolts"]["ok"] is False
    assert S12.built_up_brace_checks("OCBF", dict(m, built_up=False), P, 100.0) == []


# ---------------------------------------------------------------------------------------------- S6 SCBF splice
def test_scbf_splice_location_and_shear():
    Vn = P["d"] * P["tw"] * 250.0 / math.sqrt(3.0)
    ok = {r["id"]: r for r in S12.scbf_splice_checks(col(splice=dict(height_mm=2000, shear_capacity_N=1.1 * Vn)))}
    assert ok["scbf_splice_location"]["ok"] and ok["scbf_splice_shear"]["ok"]
    bad = {r["id"]: r for r in S12.scbf_splice_checks(col(splice=dict(height_mm=900, shear_capacity_N=0.9 * Vn)))}
    assert bad["scbf_splice_location"]["ok"] is False and bad["scbf_splice_shear"]["ok"] is False


# ---------------------------------------------------------------------------------------------- S7 RBS
def test_rbs_minimum_strength():
    Mp = P["Zx"] * 250.0
    small_cut = S12.rbs_minimum_strength({"c_mm": 20}, beam(), P, 250.0, Mp)
    big_cut = S12.rbs_minimum_strength({"c_mm": 80}, beam(), P, 250.0, Mp)
    assert small_cut["ok"] and big_cut["ok"] is False and small_cut["clause"] == "IS 800:2026 18.11.2.1"
    assert S12.rbs_minimum_strength(True, beam(), P, 250.0, Mp)["ok"] is None


# ---------------------------------------------------------------------------------------------- S8
def test_18_5_1_2_cap_and_lateral_support_force():
    c = col(node_i=1, node_j=2)
    b = beam(node_i=2, node_j=3)
    br = dict(id="br", section=SECTION, grade="E250B0", role="brace", node_i=2, node_j=4)
    cap, terms = S12.transfer_cap_18_5_1_2(dict(members=[c, b, br]), c)
    assert cap == pytest.approx(1.2 * P["d"] * P["tw"] * 250.0 / math.sqrt(3.0) + 1.2 * P["A"] * 250.0)
    assert len(terms) == 2
    assert S12._column_beam_flange_force(dict(members=[c, b]), c) == pytest.approx(P["bf"] * P["tf"] * 250.0)


# ---------------------------------------------------------------------------------------------- S4 18.10.2
def test_orthogonal_omf_column_biaxial_demand():
    md = dict(members=[col("c1", major_axis_plane="X"), beam("bx"), beam("by")], forces={}, is800_edition="2026")
    joints = [dict(id="J-X", node=5, frame_dir="X", columns=[dict(member_id="c1", position="below")],
                   beams=[dict(member_id="bx")]),
              dict(id="J-Y", node=5, frame_dir="Y", columns=[dict(member_id="c1", position="below")],
                   beams=[dict(member_id="by")])]
    r = S12.omf_orthogonal_columns(joints, md, EDITION)
    assert len(r) == 1 and r[0]["clause"] == "IS 800:2026 18.10.2"
    assert r[0]["ok"] is False and r[0]["dc"] > 1.0          # same section both ways: minor axis is overwhelmed
    assert S12.omf_orthogonal_columns(joints[:1], md, EDITION) == []


# ---------------------------------------------------------------------------------------------- S3 NDF
def test_industrial_ndf_gates():
    cfg = dict(EDITION, ndf=dict(storeys=1, regular=True, height_mm=9000, span_mm=30000, width_mm=30000,
                                 connection_strength_ratio=1.05))
    r = S12.section12_checks("NDF", {}, cfg)
    assert r["supported"] and r["ok"] is True and "18.13" in r["cite"]
    tall = S12.section12_checks("NDF", {}, dict(cfg, ndf=dict(cfg["ndf"], height_mm=31000)))
    assert tall["ok"] is False
    zone5 = S12.section12_checks("NDF", {}, dict(cfg, zone="V"))
    assert zone5["ok"] is False                               # 1.05 < 1.5 in Zone V
    assert S12.section12_checks("NDF", {}, EDITION)["blocks_complete"]


# ---------------------------------------------------------------------------------------------- Table 2 web stress
def test_minor_axis_moment_does_not_compress_an_I_web():
    """An I-section web lies on the minor-axis neutral plane: a minor-axis moment must not turn a web in major-axis
    bending into a uniformly compressed one (found on the Ex1 / Ex3 wind posts, Dec 2026)."""
    sections.register_welded_I("WI300X180X8X5", 300, 180, 8, 5)
    p = sections.props("WI300X180X8X5", unit_system="N-mm")
    bend = new.section_class(p, 350.0, P_N=6e3, Mz_Nmm=20e6, My_Nmm=0.0, welded=True)
    both = new.section_class(p, 350.0, P_N=6e3, Mz_Nmm=20e6, My_Nmm=15e6, welded=True)
    assert both["r1"] == pytest.approx(bend["r1"], rel=0.15) and both["r1"] < 0.6        # was 1.0 (flange-tip stress)
    assert "slender" not in (both["web_class"], bend["web_class"])


def test_ndf_keeps_the_14_4_column_bases():
    """Dec 2026 re-size: an NDF job is exempt from 18.4-18.12 but not from the 14.4 bases -- every base is checked as
    a non-SFRS base (no 18.12 capacity moment) and a base transferring earthquake forces needs six anchors (14.4.3)."""
    cfg = dict(EDITION, ndf=dict(storeys=1, regular=True, height_mm=9000, span_mm=30000, width_mm=30000,
                                 connection_strength_ratio=1.05))
    base = dict(id="b", column_member_id="c", fixed=False, B_mm=400.0, L_mm=450.0, t_plate_mm=25.0,
                fy_plate_MPa=250.0, fck_MPa=30.0, P_N=200e3, V_N=10e3,
                anchors=dict(n_total=4, n_tension=2, d_mm=24, grade="8.8", f_mm=100.0, pitch_mm=160.0))
    r = S12.section12_checks("NDF", dict(members=[col()], bases=[base]), cfg)
    rows = [c for c in r["checks"] if c.get("member") == "b"]
    assert rows and r["system"] == "NDF"
    assert all("18.12" not in str(c.get("clause")) for c in rows)
    anchors = (rows[0].get("detail") or {}).get("checks", {}).get("minimum_anchor_count") or {}
    assert anchors.get("required_count") == 6 and anchors.get("ok") is False


def test_secondary_strut_takes_declared_support_stiffeners():
    """15.4.2.2(a): a slender-web secondary strut (the PEB gable rafter acting as the roof-girder chord) can declare its
    support stiffeners; without the declaration the 2026 check is not evaluated."""
    import design_pipeline as DP
    sections.register_welded_I("WI350X160X8X5", 350, 160, 8, 5)
    s_ = {"id": "c", "kind": "strut", "section": "WI350X160X8X5", "L_mm": 7500.0, "LLT_mm": 3000.0,
          "demands": [{"combo": "1.5DL+1.5WL", "P_N": 60e3, "M_Nmm": 8e6, "V_N": 20e3}]}
    cfg = {"is800_edition": "2026", "steel_grade": "E350"}
    assert DP.secondary_strut_checks(cfg, s_)["DC"] is None
    assert isinstance(DP.secondary_strut_checks(cfg, dict(s_, support_stiffeners=True))["DC"], float)
