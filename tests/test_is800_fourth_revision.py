"""Numerical and dispatch regressions for the fourth revision. Inputs are synthetic."""
import math
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "steel_engine"))
import india_is800 as old
import india_is800_2026 as new
import is800_edition


def i_section(h=300.0, b=150.0, tw=8.0, tf=12.0):
    d = h-2*tf
    area = 2*b*tf+d*tw
    iz = (b*h**3-(b-tw)*d**3)/12
    iy = 2*tf*b**3/12+d*tw**3/12
    return dict(section_type="I", A=area, Ix=iz, Iy=iy, Sx=2*iz/h, Sy=2*iy/b,
                Zx=b*tf*(h-tf)+tw*d**2/4, Zy=tf*b**2/2+d*tw**2/4,
                d=h, bf=b, tw=tw, tf=tf, rx=math.sqrt(iz/area), ry=math.sqrt(iy/area),
                J=(2*b*tf**3+d*tw**3)/3, Cw=b**3*tf*(h-tf)**2/24)


def test_independent_uniform_ltb_example():
    r = new.ltb_moment_capacity(i_section(), 4000, 250, section_class="plastic")
    assert r["Mcr_Nmm"] == pytest.approx(168854105.78)
    assert r["alpha_LT"] == pytest.approx(.3073407527)
    assert r["lambda_y"] == pytest.approx(1.3193135995)
    assert r["phi_LT"] == pytest.approx(1.0946847791)
    assert r["chi_LT"] == pytest.approx(.6461117688)
    assert r["Md_Nmm"]/1e6 == pytest.approx(98.49562753)
    assert new.ltb_moment_capacity(i_section(), 0, 250, section_class="plastic")["found"] is False


def test_material_boundaries_and_special_products():
    assert new.material({"tf": 19}, "E250")["fy_MPa"] == 240  # product minimum
    assert new.material({"tf": 20}, "E450S")["fy_MPa"] == 430
    assert new.material({"tf": 41}, "IS 15962 E450S")["fy_MPa"] == 420
    assert new.material({"tf": 41}, "FR-Fe490")["fy_MPa"] == 290
    assert new.material({"tf": 10}, "E650")["found"] is False
    assert new.material({"tf": 10}, "E350D")["found"] is False


def test_revised_classes_and_curve_change_at_actual_yield():
    p = i_section(h=538, b=189, tw=7, tf=10)
    assert new.section_class(p, 250)["section_class"] == "compact"
    assert new.section_class(p, 250, loading="axial")["section_class"] == "slender"
    combined = new.section_class(p, 250, P_N=10000, Mz_Nmm=1e8)
    assert combined["web_row"] == "stress gradient" and 0.5 < combined["r1"] < 1.0
    tube = dict(section_type="CHS", d=180, tw=2)
    assert new.section_class(tube, 250)["section_class"] == "slender"
    assert new.buckling_curve(tube, 450, "y", "ERW") == "c"
    assert new.buckling_curve(p, 420, "z") == "a"
    assert new.buckling_curve(p, 420.01, "z") == "a0"
    assert new.buckling_curve(p, 420.01, "y") == "a"
    assert new.buckling_curve(dict(p, tf=40), 420, "z", welded=True) == "b"
    assert new.buckling_curve(dict(p, tf=40.001), 420, "z", welded=True) == "c"
    assert new.buckling_curve(dict(p, d=1.2*p["bf"]), 420, "z") == "b"


def test_printed_compression_equation_and_conflicting_tabulated_curve():
    p = i_section()
    # Set the major-axis nondimensional slenderness to exactly one, curve a.
    lz = p["rx"]*math.pi*math.sqrt(200000/250)
    r = new.compression_capacity(p, 250, KLz_mm=lz, KLy_mm=100)
    axis = r["axes"]["z"]
    assert axis["lambda"] == pytest.approx(1.)
    phi = 1.084
    assert axis["chi"] == pytest.approx(1/(phi+math.sqrt(phi**2+1)))
    tabular = 1/(phi+math.sqrt(phi**2-1))
    assert .66 < tabular < .67 and axis["chi"] < tabular
    assert r["axes"]["y"]["chi"] <= 1.
    assert "Table 8" in r["note"]


def test_table18_interaction_changes_at_class_and_slenderness_boundaries():
    pl = new.interaction_factors(1.2, 1.1, .2, .3, 1., 1., 1., plastic=True, hollow=False, susceptible=True)
    assert pl == pytest.approx(dict(Kzz=1.16, Kyy=1.42, Kzy=.9372, Kyz=.96))
    el = new.interaction_factors(.8, .5, .2, .3, 1., 1., 1., plastic=False, hollow=True, susceptible=False)
    assert el == pytest.approx(dict(Kzz=1.096, Kyy=1.09, Kzy=1.09, Kyz=.8768))
    short = new.interaction_factors(.8, .3, .2, .3, 1., 1., 1., plastic=True, hollow=False, susceptible=True)
    assert short["Kyz"] == pytest.approx(.18)


def test_normal_member_entry_and_legacy_replay():
    m = dict(section="HB150", grade="E250", L_mm=3000, Kz=1, Ky=1, role="column")
    forces = [dict(combo="G", P_N=80000, Mz_i_Nmm=10e6, Mz_j_Nmm=10e6)]
    legacy = old.member_check_is800(m, forces)
    assert old.member_check_is800(m, forces, cfg=dict(is800_edition=2007)) == legacy
    result = old.member_check_is800(m, forces, cfg=dict(is800_edition=2026))
    assert result["found"] and result["dc"] != pytest.approx(legacy["dc"])
    assert "14.1.2.1" in " ".join(result["flags"])
    check = result["per_combo"][0]["checks"][0]
    assert "interaction_factors" in check and check["Mdz_LTB_Nmm"] > 0
    assert "2026" in result["clause"]
    # Dec 2026: with no end-connection geometry the member takes the 13.2 gross yield (as the 2007 path) and flags
    # 13.3 / 13.4 to the end connection; declared but incomplete geometry is still refused
    gross = old.member_check_is800(m, [dict(combo="T", P_N=-5000)], cfg=dict(is800_edition=2026))
    assert gross["found"] and any("13.3 rupture" in f for f in gross["flags"])
    pending = old.member_check_is800(dict(m, tension_inputs={"member": "plate"}), [dict(combo="T", P_N=-5000)],
                                     cfg=dict(is800_edition=2026))
    assert not pending["found"] and pending["dc"] is None
    with pytest.raises(ValueError, match="is800_edition"):
        old.member_check_is800(m, forces, cfg=dict(is800_edition="2025"))


def test_table3_checks_both_beam_flange_and_compression_and_qualifies_lateral_limit():
    member = dict(section="HB150", grade="E250", role="beam", L_mm=500, Kz=1, Ky=1,
                  LLT_sag_mm=30000, LLT_hog_mm=500)
    cases = [dict(combo="1.5DL+1.5W", P_N=10, Mz_i_Nmm=1e5)]
    check = new.member_check(member, cases)
    table3 = check["table3_slenderness"]
    assert table3["limit"] == 300 and table3["dc"] > 1
    assert table3["governing_combo"] == cases[0]["combo"]
    cases = [dict(combo="1.5DL+1.5WL_X", P_N=100)]
    assert new.member_check(member, cases)["table3_slenderness"]["limit"] == 180
    member["lateral_compression_deformation_verified"] = True
    assert new.member_check(member, cases)["table3_slenderness"]["limit"] == 250


def test_global_status_cannot_certify_legacy_worksheets():
    import india_seismic_gates as gates
    import design_pipeline as pipeline
    import india_is18168 as seismic

    cfg = dict(is800_edition="2026", system="SMF", apply_is18168=False)
    pkg = dict(is800_edition="2026", members=[], connections=[])
    status = gates.design_status(cfg, pkg)
    assert not status["complete_allowed"] and is800_edition.REVIEW in status["reasons"]
    assert pipeline.section12_cfg(cfg)["is800_edition"] == "2026"
    assert seismic.applies_for_cfg("SMF", "II", cfg)["mandatory"]
    assert not seismic.applies_for_cfg("SMF", "II", {"apply_is18168": False})["applies"]


def test_job_sidecar_overrides_only_unversioned_models(tmp_path):
    assert is800_edition.apply_job_edition({}, tmp_path) == "2007"
    path = tmp_path / "is800_basis.json"
    path.write_text('{"is800_edition":"2026"}', encoding="utf-8")
    cfg = {}
    assert is800_edition.apply_job_edition(cfg, tmp_path) == "2026" and cfg["is800_edition"] == "2026"
    assert is800_edition.apply_job_edition({"is800_edition": "2007"}, tmp_path) == "2007"
    path.write_text('{}', encoding="utf-8")
    with pytest.raises(ValueError, match="identify"):
        is800_edition.apply_job_edition({}, tmp_path)


def test_frame_stability_boundaries_and_missing_combinations():
    test = is800_edition.second_order_method
    assert test(20, 2, clad=True, includes_cladding_stiffness=False)["method"] == "first-order permitted"
    assert test(4.6, 1, clad=True, includes_cladding_stiffness=False)["method"].startswith("amplification")
    assert test(5.74, 1, clad=False, includes_cladding_stiffness=False)["method"] == "second-order analysis required"
    basis = dict(clad=True, includes_cladding_stiffness=True, load_factors_by_combo={"A": {"lambda_cr": 20, "lambda_p": 1}})
    audit = is800_edition.analysis_review({"is800_second_order": basis}, [("A",), ("B",)])
    assert audit["stability"]["by_combination"]["A"]["ratio"] == 20
    assert audit["stability"]["missing"] == ["B"]
    assert audit["fire"]["imposed_factor_storage"] == 1. and audit["fire"]["imposed_factor_other"] == .5


def test_class4_compression_and_eccentric_angle():
    p = i_section(h=700, b=120, tw=8, tf=9)
    r = new.compression_capacity(p, 250, KLz_mm=2000, KLy_mm=2000)
    assert r["found"] and r["section_class_axial"] == "slender"
    assert r["effective_section"]["A_eff_mm2"] == p["A"] - (682-37*8)*8
    m = new.supported_moment(p, 250, "slender")
    assert 0 < m["Md_Nmm"] < p["Sx"]*250/1.1
    assert m["Md_Nmm"] == pytest.approx(2*r["effective_section"]["Ix"]/700*250/1.1)
    angle = dict(section_type="angle", d=80, bf=80, tw=8, A=1216, ry=24, rx=24, rv=15)
    r = new.compression_capacity(angle, 250, KLz_mm=1000, KLy_mm=1000, angle_connection=dict(n_bolts=2, fixity="fixed"))
    assert r["found"] and 0 < r["axes"]["v"]["Kf"] < 2
    assert r["Pd_N"] <= angle["A"]*250/1.1
    unequal = dict(angle, bf=65)
    assert not new.compression_capacity(unequal, 250, KLz_mm=1000, KLy_mm=1000,
                                        angle_connection=dict(n_bolts=2, fixity="fixed"))["found"]


def test_table4_seismic_service_and_2007_replay():
    import india_combos as combos
    import india_loads as loads
    from _peb_fixture import mini_peb_cfg

    cfg = mini_peb_cfg("test_revision_uls")
    cfg["is800_edition"] = "2026"
    cases = combos.expand_combinations(cfg["load_plan"], cfg)
    service = [c for c in cases if c.get("service") and c.get("fE") and c.get("fL")]
    assert service and all(abs(c["fE"]) == 1 and c["fL"] == .8 and "2026" in c["cite"] for c in service)
    assert {c["sign"] for c in service} == {-1, 1}
    assert all(c["fLr"] == .8 for c in service)
    assert not loads.validate_table4(cases, cfg)
    cfg["is800_edition"] = "2007"
    assert loads.validate_table4(service, cfg)


def test_specialist_inputs_do_not_fall_through_to_flat_web_or_standard_grade():
    import sections
    m = dict(section="HB150", grade="E250", role="beam", L_mm=3000, web_type="corrugated")
    r = old.member_check_is800(m, [{"combo": "G", "P_N": 0}], cfg=dict(is800_edition=2026))
    assert not r["found"] and "Annex G" in r["reason"]
    with pytest.raises(ValueError, match="Annex G"):
        sections.register_custom_sections({"custom_sections": {"CG": {"type": "welded_I", "corrugated_web": True}}})
    for grade in ("WR-Fe 480A", "WR-Fe 480B", "WR-Fe 500"):
        material = new.material(i_section(), grade)
        assert not material["found"] and "mill certificate" in material["note"]
    p = i_section()
    flex = new.compression_capacity(p, 250, KLz_mm=1000, KLy_mm=1000)
    tf = new.compression_capacity(p, 250, KLz_mm=1000, KLy_mm=1000,
                                  torsional_buckling={"fcrTF_MPa": 50, "dy_mm": 50})
    assert tf["Pd_N"] == tf["Ptf_N"] < flex["Pd_N"]
    unknown = new.compression_capacity(p, 250, KLz_mm=1000, KLy_mm=1000, torsional_buckling={"fcrTF_MPa": 50})
    assert unknown["found"] is False
