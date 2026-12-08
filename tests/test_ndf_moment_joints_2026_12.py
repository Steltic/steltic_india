"""Engine fix 2026-12 (the Gemini Ex7/Ex8 review): on the IS 800:2026 industrial NDF route (18.3.5 / 18.13) the
moment joints of a hot-rolled frame are checked for the full member capacity, joint by joint (18.13.3; owner ruling
D-T7: 1.2 Mp of the beam, x 1.5 in Zone V), with the shear of the gravity load plus 2 Mdem / L'.  Before, only the
declared connection_strength_ratio was read, so an NDF portal knee was never checked for moment.  PEB jobs are
skipped (peb_checks designs their knees at D-T7)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "steel_engine"))

import india_is800_s12 as S12       # noqa: E402
import sections as S                # noqa: E402

BEAM = "NPB500X200X79.36"
CFG = {"is800_edition": "2026", "zone": "III", "system": "NDF", "steel_grade": "E250 B0",
       "ndf": {"storeys": 1, "regular": True, "height_mm": 9600.0, "span_mm": 24000.0, "width_mm": 24000.0,
               "connection_strength_ratio": 1.0}}


def _md(conn=None, peb=False):
    m = {"id": "e1", "role": "beam", "section": BEAM, "grade": "E250 B0", "sfrs": True, "is800_edition": "2026"}
    j = {"id": "J10-Y", "node": 10, "columns": [{"member_id": "e2"}],
         "beams": [{"member_id": "e1", "L_clear_mm": 23000.0, "V_gravity_N": 60000.0}]}
    if conn is not None:
        j["connection"] = conn
    return {"members": [m, {"id": "e2", "role": "column", "section": "WPB400X400X219.67", "sfrs": True}],
            "joints": [j], "bases": [], "peb_job": peb}


def _Mp():
    import india_is800_2026 as R
    p = S.props(BEAM)
    return p["Zx"] * R.material(p, "E250 B0")["fy_MPa"]


def test_moment_and_shear_rows_against_declared_capacity():
    cap = 1.3 * _Mp()
    rows = S12.ndf_joint_checks(_md({"moment_capacity_Nmm": cap, "shear_capacity_N": 400e3}), CFG)
    mom = next(r for r in rows if r["id"] == "ndf_connection_moment")
    assert mom["value"] == pytest.approx(1.2 * _Mp()) and mom["ok"] is True
    assert mom["dc"] == pytest.approx(1.2 / 1.3, rel=1e-6)
    sh = next(r for r in rows if r["id"] == "ndf_connection_shear")
    assert sh["value"] == pytest.approx(60000.0 + 2 * 1.2 * _Mp() / 23000.0)


def test_weak_joint_fails_and_undeclared_is_not_evaluated():
    rows = S12.ndf_joint_checks(_md({"moment_capacity_Nmm": 1.0 * _Mp()}), CFG)
    assert next(r for r in rows if r["id"] == "ndf_connection_moment")["ok"] is False
    rows = S12.ndf_joint_checks(_md(None), CFG)
    assert {r["id"]: r["ok"] for r in rows} == {"ndf_connection_moment": None, "ndf_connection_shear": None}


def test_zone_v_and_peb_skip():
    rows = S12.ndf_joint_checks(_md({"moment_capacity_Nmm": 3 * _Mp()}), dict(CFG, zone="V"))
    assert next(r for r in rows if r["id"] == "ndf_connection_moment")["value"] == pytest.approx(1.8 * _Mp())
    assert S12.ndf_joint_checks(_md(None, peb=True), CFG) == []


def test_section12_ndf_carries_the_joint_rows():
    out = S12.section12_checks("NDF", _md({"moment_capacity_Nmm": 1.0 * _Mp(), "shear_capacity_N": 1e6}), CFG)
    assert out["system"] == "NDF" and out["ok"] is False
    assert any(c["id"] == "ndf_connection_moment" and c["ok"] is False for c in out["checks"])


def test_top_level_ndf_declaration_reaches_section12():
    import design_pipeline as DP
    nd = dict(CFG["ndf"])
    s = DP.section12_cfg({"ndf": nd, "zone": "III", "Z": 0.16, "is800_edition": "2026"})
    assert s["ndf"] == nd
    s = DP.section12_cfg({"ndf": nd, "section12_inputs": {"ndf": {"storeys": 1}}, "Z": 0.16})
    assert s["ndf"] == {"storeys": 1}                 # an explicit section12_inputs declaration wins


def test_ndf_brace_connection_full_member_capacity():
    """18.13.3 on braces: an NDF brace end connection carries fy Ag / gamma_m0 (x 1.5 Zone V), cited to 18.13.3; the
    NDF system string no longer raises in brace_connection_checks (the Ex7 sizer KeyError)."""
    import india_is800 as I8
    br = {"id": "e9", "role": "brace", "section": "CHS127X4.5", "grade": "YSt 310", "process": "HFS", "is800_edition": "2026"}
    md = {"members": [br], "joints": [], "bases": []}
    p = S.props("CHS127X4.5")
    d = S12.brace_connection_force("NDF", br, md, cfg=CFG)
    fy = d["fy_MPa"]
    assert d["clause"] == "IS 800:2026 18.13.3"
    assert d["demand_N"] == pytest.approx(fy * p["A"] / I8.GAMMA_M0_DEFAULT)
    dV = S12.brace_connection_force("NDF", br, md, cfg=dict(CFG, zone="V"))
    assert dV["demand_N"] == pytest.approx(1.5 * d["demand_N"])
    rows = S12.brace_connection_checks("NDF", br, None, md, CFG)
    assert rows[0]["clause"] == "IS 800:2026 18.13.3" and rows[0]["ok"] is None


def test_ndf_brace_connection_has_no_ductile_brace_end_rows():
    """The 18.7.3.3 / IS 18168 10.4.3 brace-end moment and rotation rows are ductile-brace provisions: an NDF brace
    connection is not held open on them (the Ex7 sizer's 'brace_connection_rotation not evaluated')."""
    br = {"id": "e9", "role": "brace", "section": "CHS127X4.5", "grade": "YSt 310", "process": "HFS",
          "is800_edition": "2026"}
    md = {"members": [br], "joints": [], "bases": []}
    ids = {r.get("id") for r in S12.brace_connection_checks("NDF", br, {}, md, CFG)}
    assert "brace_connection_force" in ids
    assert not ids & {"brace_connection_rotation", "brace_conn_1p2Mp"}
    ids_o = {r.get("id") for r in S12.brace_connection_checks("OCBF", br, {}, md, CFG)}
    assert "brace_connection_rotation" in ids_o


def test_ndf_bolted_brace_end_has_no_critical_zone_bolt_row():
    """18.4.1 critical-zone bolt qualification is a ductile-system rule: on NDF a bolted HSFG brace end is not held
    open for an undeclared 'fully_tensioned' (the R5 Ex2 PEB rebuild: 24 brace ends 'not evaluated')."""
    br = {"id": "e9", "role": "brace", "section": "CHS127X4.5", "grade": "YSt 310", "process": "HFS",
          "is800_edition": "2026"}
    md = {"members": [br], "joints": [], "bases": []}
    conn = {"kind": "brace_end", "bolt_type": "HSFG", "bolts": {"n_bolts": 8, "d_mm": 20, "grade": "10.9"}}
    row = [r for r in S12.brace_connection_checks("NDF", br, conn, md, CFG) if r.get("id") == "12.4.1_bolt_type"]
    assert len(row) == 1 and row[0]["ok"] is True and row[0].get("not_applicable") is True
    row_o = [r for r in S12.brace_connection_checks("OCBF", br, conn, md, CFG) if r.get("id") == "12.4.1_bolt_type"]
    assert len(row_o) == 1 and row_o[0]["ok"] is None
