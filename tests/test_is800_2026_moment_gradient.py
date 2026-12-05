"""IS 800:2026 15.2.2 moment gradient: Table 14 fm / kc, Annex E c1 (owner ruling R1), Table 19 Cm, restrained
segments and the 15.2.2.2 simplified method."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_is800_2026 as new  # noqa: E402
import india_is800 as legacy  # noqa: E402

M = 150e6


def beam(**kw):
    m = dict(id="B1", section="MB450", grade="E250", role="beam", L_mm=6000, Kz=1, Ky=1)
    m.update(kw)
    return m


def check(member, **cf):
    r = new.member_check(member, [dict(combo="C", P_N=cf.pop("P_N", 0), Vy_N=cf.pop("Vy_N", 1e4), **cf)])
    assert r["found"], r.get("reason")
    return r["per_combo"][0]["checks"]


# ------------------------------------------------------------------ Table 14 rows
@pytest.mark.parametrize("psi, fm, kc", [(1.0, 1.0, 1.0), (0.0, 1.25, 1/1.33), (-1.0, 1.2, 1/1.66),
                                         (0.5, 1.25 - 0.05 - 0.0375, 1/(1.33 - 0.165))])
def test_row2_linear(psi, fm, kc):
    t = new.table14_factors(M, psi*M)
    assert t["fm"] == pytest.approx(fm) and t["kc"] == pytest.approx(kc)
    assert t["c1"] == pytest.approx(legacy.c1_from_end_moments(psi))


def test_rows3_and_6_simply_supported():
    d = new.table14_factors(0, 0, M, "distributed")
    p = new.table14_factors(0, 0, M, "point")
    assert (d["fm"], d["kc"], d["c1"]) == pytest.approx((1.05, 0.94, 1.132))
    assert (p["fm"], p["kc"], p["c1"]) == pytest.approx((1.10, 0.86, 1.365))


@pytest.mark.parametrize("r, fm, kc", [(0.5, 1 + 0.675 - 0.33*0.125, 1.0), (1.0, 2.02, 0.9), (2.5, 1.05, 0.9)])
def test_row4_udl_both_ends_hogging(r, fm, kc):
    t = new.table14_factors(-M, -M, r*M, "distributed")
    assert t["fm"] == pytest.approx(fm) and t["kc"] == pytest.approx(kc)


def test_row4_fixed_end_udl_c1():
    assert new.table14_factors(-M, -M, 1.5*M, "distributed")["c1"] == pytest.approx(1.285)


@pytest.mark.parametrize("r, fm, kc", [(0.4, 1.25 + 0.08 - 0.275*0.0256, 0.75), (1.0, 1.475, 0.91),
                                       (1.47, 1.05, 0.91)])
def test_row5_udl_one_end_hogging(r, fm, kc):
    t = new.table14_factors(-M, 0.0, r*M, "distributed")
    assert t["fm"] == pytest.approx(fm) and t["kc"] == pytest.approx(kc)


def test_rows7_and_8_point_load():
    assert new.table14_factors(-M, -M, M, "point")["fm"] == pytest.approx(1.95)
    assert new.table14_factors(-M, -M, M, "point")["kc"] == pytest.approx(0.77)
    t8 = new.table14_factors(0.0, -M, M, "point")
    assert t8["fm"] == pytest.approx(1.4) and t8["kc"] == pytest.approx(0.82)
    assert new.table14_factors(0.0, -M, 2*M, "point")["fm"] == pytest.approx(1.10)


def test_row_boundaries_continuous():
    for fam, edge in ((lambda r: new._t14_two_hogging(r, False)[0], 2.0),
                      (lambda r: new._t14_one_hogging(r, False)[0], 1.47),
                      (lambda r: new._t14_two_hogging(r, True)[0], 2.0),
                      (lambda r: new._t14_one_hogging(r, True)[0], 1.5)):
        assert fam(edge - 1e-6) == pytest.approx(fam(edge), abs=0.015)


def test_note2_same_sign_end_is_unity():
    t = new.table14_factors(0.5*M, -M, M, "distributed")
    assert t["fm"] == 1.0 and t["kc"] == 1.0 and "Note 2" in t["row"]


def test_unequal_hogging_ends_bounded_minimum():
    t = new.table14_factors(-M, -0.5*M, M, "distributed")
    r = 1.0
    assert t["fm"] == pytest.approx(min(new._t14_two_hogging(r, False)[0], new._t14_one_hogging(r, False)[0]))
    assert t["row"].startswith("bounded")


def test_undeclared_load_takes_lower_family():
    t = new.table14_factors(-M, -M, M)
    assert t["fm"] == pytest.approx(1.95)            # point row 7 (1.95) < UDL row 4 (2.02)
    assert t["kc"] == pytest.approx(0.9)
    assert "undeclared" in t["note"]


# ------------------------------------------------------------------ member check wiring
def test_full_length_end_moments_use_fm_and_c1():
    c = check(beam(), Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert c["fm"] == pytest.approx(1.25) and c["c1"] == pytest.approx(1.879)
    assert c["table14_row"].startswith("2")


def test_simply_supported_udl_member():
    c = check(beam(span_load_type="distributed"), Mz_i_Nmm=0, Mz_j_Nmm=0, Mz_free_Nmm=M)[0]
    assert c["fm"] == pytest.approx(1.05) and c["c1"] == pytest.approx(1.132)


@pytest.mark.parametrize("cf", [dict(Mz_i_Nmm=M, Mz_j_Nmm=0), dict(Mz_i_Nmm=M, Mz_j_Nmm=-0.5*M),
                                dict(Mz_i_Nmm=0, Mz_j_Nmm=0, Mz_free_Nmm=M),
                                dict(Mz_i_Nmm=-M, Mz_j_Nmm=-M, Mz_free_Nmm=1.5*M)])
def test_adding_restraints_never_lowers_capacity(cf):
    prev = None
    for n in (1, 2, 3, 4):
        m = beam(LLT_sag_mm=6000/n, LLT_hog_mm=6000/n)
        checks = check(m, **dict(cf))
        md = min(c["Mdz_LTB_Nmm"] for c in checks)
        if prev is not None:
            assert md >= prev - 1e-6
        prev = md


def test_restraint_positions_unknown_bound_all_windows():
    m = beam(LLT_sag_mm=2500, LLT_hog_mm=2500)
    c = check(m, Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert "unknown" in c["segment_basis"]
    # the governing window is the one at the high-moment end: psi = M(2500)/M(0)
    psi = 1 - 2500/6000
    assert c["fm"] == pytest.approx(new._t14_linear(psi)[0], rel=1e-6)


def test_segment_longer_than_element_without_chain_diagram_is_uniform():
    c = check(beam(LLT_sag_mm=9000, LLT_hog_mm=9000), Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert c["fm"] == 1.0 and c["c1"] == 1.0


def test_chain_segment_diagram_supplied():
    m = beam(LLT_sag_mm=9000, LLT_hog_mm=9000,
             ltb_segment_diagrams={"C": {"sagging": [(M, 0.0, 0.0)]}})
    c = check(m, Mz_i_Nmm=M, Mz_j_Nmm=0.33*M)[0]
    assert c["fm"] == pytest.approx(1.25)


def test_declared_fm_and_c1_win():
    c = check(beam(fm=1.0, c1=1.0), Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert c["fm"] == 1.0 and c["c1"] == 1.0


def test_beam_linear_detected_from_shear():
    # beam record: sag max at an end, shear equal to the gradient -> linear, not bounded
    c = check(beam(), Mz_i_Nmm=M, Mz_j_Nmm=0, Mz_mid_Nmm=M, Vy_N=M/6000)[0]
    assert c["fm"] == pytest.approx(1.25) and "table14_note" not in c


def test_beam_with_span_load_and_no_interior_extreme_is_bounded():
    c = check(beam(), Mz_i_Nmm=M, Mz_j_Nmm=0, Mz_mid_Nmm=M, Vy_N=2*M/6000)[0]
    assert c["fm"] == 1.0 and "bounded" in c["table14_note"]


def test_beam_interior_extreme_rebuilds_parabola():
    # fixed-end UDL: ends -M, sag max 0.5M at midspan -> free 1.5M, r = 1.5
    c = [x for x in check(beam(span_load_type="distributed"), Mz_i_Nmm=-M, Mz_j_Nmm=-M, Mz_mid_Nmm=0.5*M)
         if x["moment_sign"] == "hogging"][0]
    assert c["table14_ratio"] == pytest.approx(1.5)
    assert c["fm"] == pytest.approx(new._t14_two_hogging(1.5, False)[0])


def test_golden_hand_calculation_psi0():
    """MB450, E250, LLT 6 m, end moments M and 0: chi_LT by the printed 15.2.2 formulas."""
    import sections
    p = sections.props("MB450", unit_system="N-mm")
    full = new.member_check(beam(), [dict(combo="C", P_N=0, Vy_N=1e4, Mz_i_Nmm=M, Mz_j_Nmm=0)])
    E, G, fy = legacy.E_DEFAULT_MPA, legacy.G_DEFAULT_MPA, full["fy_MPa"]     # lower of Table 1 and IS 2062
    L = 6000.0
    c1 = 1.879
    Mcr = c1*math.sqrt((math.pi**2*E*p["Iy"]/L**2)*(G*p["J"] + math.pi**2*E*p["Cw"]/L**2))
    lam = math.sqrt(min(p["Zx"], 1.2*p["Sx"])*fy/Mcr)
    lam_y = (L/p["ry"])/math.pi*math.sqrt(fy/E)
    scale, cap = (0.12, 0.34) if p["d"]/p["bf"] > 1.2 and p["tf"] <= 40 else (0.16, 0.49)
    a = min(cap, scale*math.sqrt(p["Sx"]/p["Sy"]))
    fm = 1.25
    phi = 0.5*(1 + fm*((lam/lam_y)**2*a*(lam_y - 0.2) + lam**2))
    chi = min(1.0, fm/(phi + math.sqrt(phi**2 - fm*lam**2)))
    c = check(beam(), Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert c["chi_LT"] == pytest.approx(chi, rel=1e-9)
    assert c["Mcr_Nmm"] == pytest.approx(Mcr, rel=1e-3)


# ------------------------------------------------------------------ Table 19 in the interaction
def test_table19_cm_used_in_interaction():
    c = check(beam(role="column"), P_N=200e3, Mz_i_Nmm=M, Mz_j_Nmm=0)[0]
    assert c["Cmz"] == pytest.approx(0.6)
    assert c["CmLT"] == pytest.approx(0.6)
    assert c["interaction_factors"]["Kzz"] < new.interaction_factors(
        0.5, 0.5, 0.1, 0.1, 1.0, 1.0, 1.0, plastic=True, hollow=False, susceptible=True)["Kzz"] + 1.0


def test_table19_matches_2007_table18_values():
    for mi, mj, f in ((M, 0.0, 0.0), (M, -0.5*M, 0.0), (-M, -M, 1.5*M), (0.0, 0.0, M)):
        cmz, _ = new._table19_factors({}, [(mi, mj, f)], {})
        ref = legacy.cm_factor_span_load(mi, mj, f) if f else legacy.cm_factor(mi, mj)
        assert cmz["Cm"] == pytest.approx(ref["Cm"])


def test_sway_sets_cm_09():
    c = check(beam(role="column", sway=True), P_N=200e3, Mz_i_Nmm=M, Mz_j_Nmm=-M)[0]
    assert c["Cmz"] == pytest.approx(0.9)


# ------------------------------------------------------------------ 15.2.2.2 simplified method
def test_simplified_method_kc_lowers_slenderness():
    import sections
    p = sections.props("MB450", unit_system="N-mm")
    a = new.ltb_simplified(p, 6000, 250, kc=1.0)
    b = new.ltb_simplified(p, 6000, 250, kc=0.75)
    assert a["found"] and b["found"]
    assert b["lambda_LTc"] == pytest.approx(0.75*a["lambda_LTc"])
    assert b["chi_LTc"] > a["chi_LTc"]
    h, tf = p["d"], p["tf"]
    assert a["beta_c"] == pytest.approx(math.sqrt(0.06*(h/tf)/(a["lambda_cz"] + 1.0)))


def test_simplified_method_monosymmetric_keys():
    import sections
    p = dict(sections.props("MB450", unit_system="N-mm"), bf_top=200.0, tf_top=20.0, tf_bot=10.0)
    r = new.ltb_simplified(p, 6000, 250, load_position="compression flange")
    assert r["found"] and r["A_c_mm2"] == pytest.approx(200*20 + p["d"]*p["tw"]/2)
