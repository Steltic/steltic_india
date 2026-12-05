from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "steel_engine"))

import india_is800_s12 as seismic
import india_seismic_gates as gates
import india_units
import sections


EDITION = {"is800_edition": "2026", "zone": "II"}
SECTION = "NPB400X180X57.38"


@pytest.fixture(autouse=True)
def metric_job_units():
    previous = india_units.active_unit_system()
    india_units.activate_si()
    yield
    if previous == "kip-in":
        india_units.activate_kip_in()


def test_section12_base_knows_when_its_column_is_only_a_mesh_piece(monkeypatch):
    import design_pipeline as design
    import peb_build

    nodes = {0: (0., 0., 0.), 8000000: (0., 0., 1250.), 100000: (0., 0., 5000.)}
    reg = {1: ("col", SECTION, 0, 8000000), 2: ("col", SECTION, 8000000, 100000)}
    pieces = {1: {"member": "portal", "f": (0., .25), "n1": 0, "n2": 8000000},
              2: {"member": "portal", "f": (.25, 1.), "n1": 8000000, "n2": 100000}}
    monkeypatch.setattr(design.ops, "nodeCoord", nodes.__getitem__)
    monkeypatch.setattr(peb_build, "element", pieces.get)
    cfg = dict(EDITION, units="N-mm", heights=[5000.], steel_grade="E250B0",
               connections={"column_base": {"default": {"fixed": True, "B_mm": 700., "L_mm": 700.}}})
    model = design.section12_model_data(cfg, reg, {1: 1250., 2: 3750.},
                                        {1: "lateral_col", 2: "lateral_col"}, {}, {"records": {}}, [], {})
    base, = model["bases"]
    assert base["analysis_column_segment_of"] == "portal"
    assert base["column_member_id"] == "e1"


@pytest.mark.parametrize("moment,braced,beam_check", [("OMRF", "OCBF", "frame_member_class"),
                                                       ("SMRF", "SCBF", "smf_beam_class")])
def test_mixed_axes_keep_shared_column_and_exclude_pinned_collector(moment, braced, beam_check, monkeypatch):
    import design_pipeline as design
    nodes = {0: (0, 0, 0), 100000: (0, 0, 3000), 100: (6000, 0, 0),
             100100: (6000, 0, 3000), 1: (0, 6000, 0), 100001: (0, 6000, 3000), 8000000: (0, 0, 1500)}
    reg = {1: ("col", SECTION, 0, 8000000), 2: ("col", SECTION, 100, 100100),
           3: ("col", SECTION, 1, 100001), 4: ("beam", SECTION, 100000, 100100),
           5: ("beam", SECTION, 100000, 100001), 6: ("brace", SECTION, 1, 100000),
           7: ("col", SECTION, 8000000, 100000)}
    info = {"beam_rel": {4: ("none", "none"), 5: ("both", "both")},
            "moment_nodes": {100000, 100100}}
    assert design.braced_bay_beams(reg) == {5}
    assert design.sfrs_beam_tags(reg, info) == {4, 5}
    job_cfg = dict(EDITION, heights=[3000], system_x=moment, system_y=braced, steel_grade="E250B0",
                   brace_grade="E250B0", seis={"zone": "II", "I": 1}, brace_config="X")
    cfg = design.section12_cfg(job_cfg)
    monkeypatch.setattr(design.ops, "nodeCoord", nodes.__getitem__)
    roles = {tag: {"col": "lateral_col", "beam": "roof", "brace": "brace"}[v[0]] for tag, v in reg.items()}
    tags = {"records": {}, "lateral_beams": design.sfrs_beam_tags(reg, info)}
    model = design.section12_model_data(job_cfg, reg, dict.fromkeys(reg, 3000), roles, {}, tags, [], info)
    model["joints"] = seismic.joints_from_model(nodes, model["members"])
    def rows_for(code):
        return seismic.section12_checks(moment + "+" + braced, model, dict(cfg, is800_edition=code))["checks"]
    rows = rows_for("2026")
    def members_for(check):
        return {r.get("member") for r in rows if r["id"] == check}
    assert "e4" in members_for(beam_check) and "e5" not in members_for(beam_check)
    if moment == "SMRF":
        assert members_for("smf_column_class") == {"e1", "e2", "e7"}
        assert members_for("scbf_column_plastic") == {"e1", "e3", "e7"}
        assert "e5" not in members_for("is18168_6_2_beam_bracing")
        for m in model["members"]:
            if m["id"] == "e2":
                m["grade"] = "E350B0"
        reversed_rows = seismic.section12_checks(braced + "+" + moment, model, cfg)["checks"]
        assert any(r["id"] == "material_E250B" and r.get("member") == "e2" and r["ok"] is False and
                   "18.11.1" in r["clause"] for r in reversed_rows)
        assert not any(r["id"] == "scbf_column_plastic" for r in rows_for("2007"))
    assert "frame_participation" not in {r["id"] for r in rows}
    assert all("section18_systems" not in m for m in model["members"])
    cfg.pop("system_y")
    open_rows = rows_for("2026")
    assert any(r["id"] == "frame_participation" and r["member"] == "e5" and r["ok"] is None for r in open_rows)


def test_edition_and_zone_are_preserved_in_seismic_results():
    assert seismic.zone_gate("OMF", dict(EDITION, zone="III"))["ok"] is False
    assert seismic.is18168_status("SCBF", dict(EDITION, apply_is18168=False))["mandatory"]
    assert not seismic.is18168_status("SCBF", {"zone": "II"})["applies"]
    assert "2007" in seismic.section12_checks("OMF", {}, {})["cite"]
    current = seismic.section12_checks("OMF", {}, EDITION)
    assert "2026" in current["cite"] and current["blocks_complete"]
    assert "18.2.3" in next(r for r in current["checks"] if r["id"] == "12.2.3_combinations")["clause"]
    assert "18.13" in seismic.section12_checks("NDF", {}, EDITION)["cite"]


@pytest.mark.parametrize("grade, expected", [("E250B0", True), ("E250C", False), ("E350B0", False),
                                             ("E250BR", None)])
def test_smf_uses_the_published_grade_rule(grade, expected):
    member = dict(id="B", grade=grade, fy_MPa=250, fu_MPa=410)
    row = seismic.material_gate(member, clause="12.11.1", cfg=EDITION, system="SMF")
    assert row["ok"] is expected and "18.11.1" in row["clause"]
    if grade == "E250BR":
        member.update(elongation_percent=22, charpy_at_0c_J=27)
        assert seismic.material_gate(member, clause="12.11.1", cfg=EDITION, system="SMF")["ok"]


def test_ocbf_joint_rotation_and_scbf_connection_force_use_different_rules():
    brace = dict(id="B", role="brace", section=SECTION, grade="E250 B0", fy_MPa=250, fu_MPa=410,
                 L_mm=3400, An_mm2=5000)
    conn = dict(member_id="B", kind="brace_end", moment_capacity_Nmm=1e9, rotation_capacity_rad=0.019,
                bolt_type="HSFG", fully_tensioned=True)
    md = {"members": [brace], "forces": {"B": [{"family": "12.2.3", "P_N": 230e3}]}}
    ordinary = seismic.brace_connection_force("OCBF", brace, md, conn=conn, cfg=EDITION)
    assert ordinary["demand_N"] == 230e3
    assert ordinary["clause"] == "IS 800:2026 18.7.3.1"
    rows = {r["id"]: r for r in seismic.brace_connection_checks("OCBF", brace, conn, md, EDITION)}
    assert rows["brace_connection_rotation"]["ok"] is False
    assert rows["brace_connection_rotation"]["dc"] == pytest.approx(0.02 / 0.019)
    conn["rotation_capacity_rad"] = 0.02
    assert next(r for r in seismic.brace_connection_checks("OCBF", brace, conn, md, EDITION)
                if r["id"] == "brace_connection_rotation")["ok"]
    special = seismic.brace_connection_force("SCBF", brace, md, conn=conn, cfg=EDITION)
    area = sections.props(SECTION)["A"]
    assert special["demand_N"] == pytest.approx(max(1.1 * 1.4 * 250 * area, 1.2 * 410 * 5000))
    assert special["clause"] == "IS 18168:2023 10.4.1"
    conn["system_max_force_N"] = 420e3
    assert seismic.brace_connection_force("SCBF", brace, md, conn=conn, cfg=EDITION)["demand_N"] == 420e3


def test_moment_joint_critical_region_and_semi_rigid_rotation():
    beam = dict(id="B", role="beam", section=SECTION, grade="E250B0", fy_MPa=250)
    md = {"members": [beam], "is800_edition": "2026"}
    conn = dict(connection_rigidity="semi_rigid", bolt_type="HSFG", fully_tensioned=False,
                distance_from_max_moment_mm=800, member_depth_mm=400, semi_rigid_in_analysis=True,
                max_deliverable_moment_Nmm=1e10, moment_capacity_Nmm=1e10,
                rotation_at_design_moment_rad=0.011)
    joint = dict(id="J", beams=[{"member_id": "B", "L_clear_mm": 6000, "V_gravity_N": 0}], connection=conn)
    def evaluated():
        return {r["id"]: r for r in seismic.smf_joint_checks(joint, md, EDITION, system="OMF")}
    rows = evaluated()
    assert rows["connection_moment"]["value"] == pytest.approx(0.5 * 250 * sections.props(SECTION)["Zx"])
    assert rows["12.4.1_bolt_type"]["ok"] is False
    assert rows["omf_rotation_at_moment"]["ok"] is False
    conn.update(distance_from_max_moment_mm=801, rotation_at_design_moment_rad=0.01)
    rows = evaluated()
    assert rows["12.4.1_bolt_type"]["not_applicable"] and rows["omf_rotation_at_moment"]["ok"]


def test_special_brace_rules_flow_through_the_system_check():
    brace = dict(id="B1", section=SECTION, grade="E250B0", role="brace", L_mm=3400,
                 sfrs=True, Ky=1.0, Kz=1.0, An_mm2=5000)
    model = dict(members=[brace], forces={"B1": [dict(family="table4", lateral_kind="EQ", P_N=40000)]},
                 connections=[dict(member_id="B1", kind="brace_end", moment_capacity_Nmm=1e9,
                                   rotation_capacity_rad=0.035, buckling_rotation_demand_rad=0.04)],
                 combos_12_2_3_present=True, combos_is18168_5_5_present=True)
    result = seismic.section12_checks("SCBF", model, dict(EDITION, brace_config="X", apply_is18168=False))
    rows = {r["id"]: r for r in result["checks"]}
    assert rows["material_E250B"]["ok"]
    assert rows["brace_compression"]["clause"] == "IS 800:2026 18.8.2.3"
    assert rows["brace_connection_force"]["clause"] == "IS 18168:2023 10.4.1"
    assert rows["brace_connection_rotation"]["ok"] is False and result["blocks_complete"]


def test_2026_fixed_base_uses_full_section_moment_at_high_compression():
    column = dict(id="c", section=SECTION, grade="E250B0", role="column", L_mm=4000)
    props = sections.props(SECTION)
    base = dict(id="b", column_member_id="c", type="embedded", fixed=True, P_N=0.8 * 250 * props["A"],
                capacity_Nmm=1e12, capacity_N=1e9, source="calculation", cite="socket design")
    result = seismic.base_checks("OMF", dict(members=[column], bases=[base]), EDITION)[0]
    assert result["per_case"][0]["Mz_Nmm"] == pytest.approx(1.2 * 250 * props["Zx"])
    assert "18.12.1" in result["detail"]["checks"]["12.12.1_moment_demand"]["clause"]


@pytest.mark.parametrize("system, factor, provision", [("OMRF", 4, "18.3.3"), ("OEBF", 4.5, "18.3.2"),
    ("ordinary eccentrically braced frame", 4.5, "18.3.2"), ("SEBF", 5, "Table 9"),
    ("NDF", 1.5, "18.3.4"), ("non-ductile frame", 1.5, "18.3.4")])
def test_published_response_factors_and_eligibility(system, factor, provision):
    cfg = dict(EDITION, system=system, R=factor)
    design = gates.resolve_system_R(cfg)
    assert design["R_code"] == factor and provision in design["cite"]
    assert not any(sev == "ERROR" for sev, _ in gates.validate_R(cfg))
    assert any(sev == "ERROR" for sev, _ in gates.validate_R(dict(cfg, R=factor + 0.1)))
    assert gates.resolve_system_R(dict(system="OMRF"))["R_table9"] == 3
    if system in ("NDF", "OEBF"):
        assert seismic.section12_checks(system, {}, cfg)["blocks_complete"]


def test_parameters_used_by_esm_and_rsa_respect_the_edition_and_directions():
    pytest.importorskip("openseespy.opensees")
    import engine3d
    cfg = dict(EDITION, system="OMF+SCBF", system_x="OMF", system_y="SCBF", Z=0.10, I=1.0,
               soil="II", R_x=4, R_y=4.5)
    p = engine3d.india_seismic_params(cfg)
    assert (p["R"], p["R_x"], p["R_y"]) == (4, 4, 4.5)
    assert "18.3.3" in p["R_basis"]
    with pytest.raises(ValueError, match="response factor"):
        engine3d.india_seismic_params(dict(cfg, R_x=4.5))
    assert seismic.is18168_status("SEBF", cfg)["component_system"] == "EBF"
    assert seismic.is18168_status("OMF", cfg)["general_provisions_required"]


def test_rigid_omf_deliverable_moment_factored_once():
    """S11 (Dec 2026): 18.10.4.1 applies 1.2 to the deliverable moment once; the PEB lever hands over the moment
    itself with its own factor (1.2 default, 1.0 allowed)."""
    beam = dict(id="B", role="beam", section=SECTION, grade="E250B0", fy_MPa=250)
    md = {"members": [beam], "is800_edition": "2026"}
    Mj = 0.3 * 250 * sections.props(SECTION)["Zx"]
    for factor in (1.2, 1.0):
        conn = dict(connection_rigidity="rigid", max_deliverable_moment_Nmm=Mj, deliverable_factor=factor,
                    moment_capacity_Nmm=1e12)
        joint = dict(id="J", beams=[{"member_id": "B", "L_clear_mm": 6000, "V_gravity_N": 0}], connection=conn)
        rows = {r["id"]: r for r in seismic.smf_joint_checks(joint, md, EDITION, system="OMF")}
        assert rows["connection_moment"]["value"] == pytest.approx(factor * Mj)
