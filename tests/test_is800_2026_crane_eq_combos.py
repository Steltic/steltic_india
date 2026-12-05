"""IS 800:2026 Table 4 row v (DL+IL+CL+EL), owner ruling R4: the crane-leading and imposed-leading cases are both
generated; the 2007 split 1.05CL+0.6EL / 0.53CL+1.2EL is kept for the 2007 edition and for wind."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "steel_engine"))

import india_combos as IC  # noqa: E402


def _combos(edition):
    plan = {"story_forces": {"EQ_X": {"1": [1000.0, 0, 0]}, "W_X": {"1": [800.0, 0, 0]}},
            "seismic_summary": {"zone": "III", "Z": 0.16, "R": 4.0, "I": 1.0, "system": "OMF"}}
    cfg = {"system": "OMF", "seis": {"R": 4.0, "zone": "III"}, "heights": [9000.0], "SX": 6000.0, "SY": 24000.0,
           "NX": 4, "NY": 1, "load_plan": plan, "notional_loads": False, "is800_edition": edition,
           "crane": {"capacity_kN": 100.0}}
    return IC.expand_combinations(plan, cfg, method="ESM")


def test_2026_crane_eq_rows_follow_row_v():
    cs = _combos("2026")
    eq = [c for c in cs if c.get("lateral_kind") == "EQ" and c.get("crane")]
    assert eq, "crane + EL rows expected"
    assert all(c["fC"] == 1.2 and c["fL"] == 0.0 and abs(c["fE"]) == 1.2 for c in eq)
    assert all("row v" in c["cite"] and "2007" not in c["cite"] for c in eq)
    # imposed-leading case of the envelope: 1.2DL + 1.2LL + 1.2EL without crane
    assert any(c.get("lateral_kind") == "EQ" and not c.get("crane") and c["fL"] == 1.2 and abs(c["fE"]) == 1.2
               for c in cs)
    assert not any(c.get("lateral_kind") == "EQ" and c.get("fC") in (1.05, 0.53) for c in cs)


def test_2026_crane_wind_keeps_split():
    cs = _combos("2026")
    w = {round(c["fC"], 2) for c in cs if c.get("lateral_kind") == "W" and c.get("crane")}
    assert w == {1.05, 0.53}


def test_2007_crane_eq_unchanged():
    cs = _combos("2007")
    eq = {round(c["fC"], 2) for c in cs if c.get("lateral_kind") == "EQ" and c.get("crane")}
    assert eq == {1.05, 0.53}


def test_2026_crane_eq_rows_pass_the_table4_validator():
    """The R4 crane-leading row must not be blocked at preflight (found on the Ex3 crane shed rerun, Dec 2026)."""
    import india_loads as L
    for ed in ("2026", "2007"):
        cs = _combos(ed)
        errs = [m for sev, m in L.validate_table4(cs, {"is800_edition": ed}) if sev == "ERROR"]
        assert not errs, errs[:3]
    row = {"label": "1.2DL+1.2CL+1.2EQ_X", "fD": 1.2, "fL": 0.0, "fC": 1.2, "fE": 1.2, "lateral_ref": "EQ_X"}
    assert [s for s, _ in L.validate_table4([row], {"is800_edition": "2007"})] == ["ERROR"]
    assert not L.validate_table4([row], {"is800_edition": "2026"})
