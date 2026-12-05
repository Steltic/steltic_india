"""IS 800:2026 path for stepped elements of web-tapered members (owner rulings D-T1 / R3, Dec 2026): the element is
checked, not refused; in-plane buckling uses the member's governing section; Table 14 fm and Annex E c1 come from
the restrained-segment diagram along the member chain."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_is800_2026 as new  # noqa: E402
import india_is800_s12 as seismic  # noqa: E402
import peb_levers as PL  # noqa: E402
import sections  # noqa: E402

SEG, SMALL = "WI550X250X16X12", "WI400X250X16X12"
SLENDER = "WI900X250X16X6"
for _n, _d, _tw in ((SEG, 550, 12), (SMALL, 400, 12), (SLENDER, 900, 6)):
    sections.register_welded_I(_n, _d, 250, 16, _tw)
M = 300e6


def element(**kw):
    m = dict(id="R1@e3", section=SEG, buckling_section=SMALL, grade="E350", role="beam", L_mm=1500, Kz=1, Ky=1,
             Lz_mm=12000, Ly_mm=1500,
             LLT_sag_mm=3000, LLT_hog_mm=3000, welded=True)
    m.update(kw)
    return m


def run(member, **cf):
    r = new.member_check(member, [dict(combo="C", P_N=cf.pop("P_N", 0), Vy_N=cf.pop("Vy_N", 1e4), **cf)])
    return r


def test_tapered_element_is_evaluated():
    r = run(element(), P_N=100e3, Mz_i_Nmm=M, Mz_j_Nmm=0.8*M)
    assert r["found"], r.get("reason")
    assert any("D-T1" in f for f in r["flags"])
    comp = r["capacities"]["compression"]
    assert comp["buckling_section"] == SMALL
    own = new.compression_capacity(sections.props(SEG, unit_system="N-mm"), r["fy_MPa"], KLz_mm=12000, KLy_mm=1500,
                                   welded=True)
    assert comp["Pdz_N"] < own["Pdz_N"]                    # in-plane buckling of the member's smaller section
    assert comp["axes"]["y"]["Pd_N"] == pytest.approx(own["axes"]["y"]["Pd_N"])


def test_chain_segment_diagram_drives_fm():
    pts = [(0.0, M), (0.5, 0.5*M), (1.0, 0.0)]                    # linear over the 3 m restrained length, psi = 0
    m = element(ltb_segment_diagrams={"C": {"sagging": [{"points": pts}]}})
    c = run(m, Mz_i_Nmm=M, Mz_j_Nmm=0.75*M)["per_combo"][0]["checks"][0]
    assert c["fm"] == pytest.approx(1.25) and c["c1"] == pytest.approx(1.879)
    assert "chain" in c["segment_basis"]
    # the element's own moment is checked against the resistance (no rescaling to the segment peak)
    assert c["Mdz_LTB_Nmm"] == pytest.approx(new.ltb_moment_capacity(
        sections.props(SEG, unit_system="N-mm"), 3000, c and run(m, Mz_i_Nmm=M, Mz_j_Nmm=0.75*M)["fy_MPa"],
        section_class=c["section_class"], welded=True, fm=1.25, c1=1.879)["Md_Nmm"])


def test_chain_parabola_recognised():
    # simply supported UDL over the segment, sampled at element ends
    pts = [(t, 4*M*t*(1 - t)) for t in (0.0, 0.25, 0.5, 0.75, 1.0)]
    fits, _ = new.segment_candidates(pts)
    assert fits and fits[0][2] == pytest.approx(M)
    m = element(span_load_type="distributed", ltb_segment_diagrams={"C": {"sagging": [{"points": pts}]}})
    c = run(m, Mz_i_Nmm=0.75*M, Mz_j_Nmm=M)["per_combo"][0]["checks"][0]
    assert c["fm"] == pytest.approx(1.05) and c["c1"] == pytest.approx(1.132)


def test_chain_shape_outside_table_is_unity():
    pts = [(0.0, 0.0), (0.2, M), (0.4, 0.0), (0.6, M), (0.8, 0.0), (1.0, M)]
    fits, _ = new.segment_candidates(pts)
    assert not fits
    m = element(ltb_segment_diagrams={"C": {"sagging": [{"points": pts}]}})
    c = run(m, Mz_i_Nmm=M, Mz_j_Nmm=M)["per_combo"][0]["checks"][0]
    assert c["fm"] == 1.0 and "not a Table 14 shape" in c["table14_note"]


def test_segment_points_follow_the_chain():
    import static_model as SM
    n = len(SM.REC_FIELDS)

    def rec(mi, mj):
        r = [0.0]*n
        r[4], r[5] = mi, mj
        return r
    chain = [("a", 0.0, 1000.0), ("b", 1000.0, 2000.0), ("c", 2000.0, 3000.0)]
    recs = {"a": {"C": rec(300.0, 200.0)}, "b": {"C": rec(200.0, 100.0)}, "c": {"C": rec(100.0, 0.0)}}
    pts = PL._segment_points(chain, lambda t: recs[t], "C", 500.0, 2500.0)
    assert pts[0] == (0.0, pytest.approx(250.0)) and pts[-1] == (1.0, pytest.approx(50.0))
    assert PL._segment_points(chain, lambda t: recs[t], "C", 500.0, 3500.0) is None


def test_section18_tapered_column_strength_is_evaluated():
    col = dict(id="C1", role="column", section=SEG, buckling_section=SMALL, grade="E350", L_mm=6000, Kz=1.0,
               Ky=1.0, Lz_mm=6000, Ly_mm=1500, welded=True, sfrs=True)
    md = {"members": [col], "is800_edition": "2026",
          "forces": {"C1": [dict(family="table4", lateral_kind="EQ", P_N=200e3)]}}
    cfg = {"is800_edition": "2026", "zone": "III"}
    rows = [r for r in seismic.section12_checks("OMF", md, cfg)["checks"] if "column" in str(r.get("id"))]
    assert not any("separate fourth-revision analysis" in str(r.get("reason")) for r in rows)


def test_slender_web_flanges_resist_moment():
    """15.2.1.1(a): a web that buckles in shear before yielding carries shear only; the flanges carry the moment."""
    m = element(section=SLENDER, buckling_section=SLENDER)
    r = run(m, Mz_i_Nmm=M, Mz_j_Nmm=0.5*M, Vy_N=150e3)
    assert r["found"], r.get("reason")
    c = r["per_combo"][0]["checks"][0]
    p = sections.props(SLENDER, unit_system="N-mm")
    mfd = 250*16*(900 - 16)*r["fy_MPa"]/1.1
    assert c["Mfd_Nmm"] == pytest.approx(mfd) and c["Mdz_LTB_Nmm"] <= mfd + 1e-6
    assert c["web_method"].startswith("15.2.1.1(a)") and c["tau_b_MPa"] < r["fy_MPa"]/3**0.5
    assert any("knee/apex end plates" in f for f in r["flags"])
    assert p["d"]/p["tw"] > 67


def test_slender_web_prismatic_needs_declared_stiffeners():
    m = element(section=SLENDER, buckling_section=None)
    r = run(m, Mz_i_Nmm=M, Mz_j_Nmm=0.5*M)
    assert not r["found"] and "support_stiffeners" in r["reason"]
    assert run(dict(m, support_stiffeners=True), Mz_i_Nmm=M, Mz_j_Nmm=0.5*M)["found"]
