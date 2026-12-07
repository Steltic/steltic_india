"""Engine fix 2026-12 (the warehouse1 review): a declared extended end plate's IS 800 10.4.7 strip values are checked
against the geometry its rows, plate width and gauge allow (peb_checks.checked_end_plate).  A typed be wider than the
row pitch, an le beyond the edge distance or an lv shorter than the bolt-to-weld-toe distance is replaced by the
derived value, with a note naming the joint and both values; values on the safe side are kept.  A web strip fy above
the IS 2062 band of the web (and doubler) is reported only.  The PEB golds (IN_Ex1-Ex5, end plates from their
bolted_end_plate helper) are unchanged."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "steel_engine"))

import india_connections as C       # noqa: E402
import peb_checks as P              # noqa: E402
import sections as S                # noqa: E402

GOLDS = os.path.join(ROOT, "tests", "fixtures", "peb_gold_end_plates.json")

# warehouse1 knee (the review): rafter face 1042 x 250 x 8 x 6 (hf 1034), plate 280 x 40, gauge 110, M24 10.9,
# rows at 1184 / 1094 (outside the flange, 90 mm pitch) and 974 / 874 / 774 (inside, 100 mm pitch)
KNEE = "WI1042X250X8X6"
COL = "WI800X200X12X8"


def _reg(label, D_mm, bf_mm, tf_mm, tw_mm):
    S.register_custom_sections({"custom_sections": {label: {"type": "welded_I", "D_mm": D_mm, "bf_mm": bf_mm, "tf_mm": tf_mm,
                                                            "tw_mm": tw_mm, "source": "test fixture"}}})


@pytest.fixture(autouse=True)
def _sections():
    _reg(KNEE, 1042.0, 250.0, 8.0, 6.0)
    _reg(COL, 800.0, 200.0, 12.0, 8.0)


def _typed_knee(**kw):
    ep = {"rows": [{"h_mm": h, "n_pairs": 1} for h in (1184.0, 1094.0, 974.0, 874.0, 774.0)], "d_mm": 24,
          "grade": "10.9", "t_plate_mm": 40.0, "fy_plate_MPa": 240.0, "plate_grade": "E250", "be_mm": 120.0,
          "lv_mm": 42.0, "le_mm": 55.0, "pretensioned": True, "bolt_type": "HSFG", "web_t_mm": 6.0,
          "web_fy_MPa": 350.0, "hf_mm": 1034.0}
    ep.update(kw)
    return ep


SPEC = {"plate_b_mm": 280.0, "gauge_mm": 110.0}


def test_limits_from_rows_plate_and_gauge():
    lim = P.end_plate_geometry_limits(_typed_knee(), KNEE, SPEC, {"steel_grade": "E350"})
    assert lim["be_mm"] == pytest.approx(90.0)                  # the 90 mm pitch of the outer rows (< b/2 = 140)
    assert lim["le_mm"] == pytest.approx(85.0)                  # (280 - 110)/2
    assert lim["lv_mm"] == pytest.approx(48.0)                  # max(60 - 8/2 - 8, 55 - 6/2 - 8)
    assert lim["web_fy_MPa"] == pytest.approx(350.0)            # 6 mm E350 web, no doubler


def test_typed_be_over_pitch_and_short_lv_are_replaced():
    ep = _typed_knee()
    used, notes = P.checked_end_plate(ep, KNEE, SPEC, {"steel_grade": "E350"}, "knee end plate")
    assert used["be_mm"] == pytest.approx(90.0) and used["lv_mm"] == pytest.approx(48.0)
    assert used["le_mm"] == pytest.approx(55.0)                 # within (b - g)/2: kept
    assert ep["be_mm"] == 120.0                                 # the declared dict is not mutated
    assert len(notes) == 1 and "knee end plate" in notes[0] and KNEE in notes[0]
    assert "be_mm 120 -> 90.0" in notes[0] and "lv_mm 42 -> 48.0" in notes[0]
    cap_typed = C.end_plate_moment_capacity(**ep)["capacity_Nmm"]
    cap_used = C.end_plate_moment_capacity(**used)["capacity_Nmm"]
    assert cap_used < 0.85 * cap_typed                          # the typed geometry overstated the joint


def test_safe_side_values_are_kept():
    ep = _typed_knee(be_mm=80.0, lv_mm=55.0, le_mm=40.0)
    used, notes = P.checked_end_plate(ep, KNEE, SPEC, {"steel_grade": "E350"})
    assert used is ep and notes == []


def test_le_beyond_the_edge_distance_is_replaced():
    used, notes = P.checked_end_plate(_typed_knee(be_mm=90.0, lv_mm=48.0, le_mm=95.0), KNEE, SPEC,
                                      {"steel_grade": "E350"})
    assert used["le_mm"] == pytest.approx(85.0) and "le_mm 95 -> 85.0" in notes[0]


def test_web_strip_fy_is_reported_not_replaced():
    # 6 mm E350 web + 8 mm doubler of undeclared grade (E250): (6 x 350 + 8 x 250)/14 = 292.9 MPa
    ep = _typed_knee(be_mm=90.0, lv_mm=48.0, web_t_mm=14.0, web_fy_MPa=350.0)
    used, notes = P.checked_end_plate(ep, KNEE, SPEC, {"steel_grade": "E350"})
    assert used["web_fy_MPa"] == 350.0
    assert len(notes) == 1 and "292.9" in notes[0] and "informative" in notes[0]
    used2, notes2 = P.checked_end_plate(ep, KNEE, dict(SPEC, doubler_grade="E350"), {"steel_grade": "E350"})
    assert notes2 == []                                         # an E350 doubler: 350 MPa is right


def test_undeclared_plate_width_and_gauge_defaults():
    # no plate_b_mm: the flange + 2 x 25 (peb_outputs draws the plate so); M24: gauge 110
    lim = P.end_plate_geometry_limits(_typed_knee(), KNEE, {}, None)
    assert lim["plate_b_mm"] == pytest.approx(300.0) and lim["gauge_mm"] == pytest.approx(110.0)
    assert lim["le_mm"] == pytest.approx(95.0)


def test_column_flange_strip_is_bounded_by_the_column_flange():
    e = P.column_flange_strip(_typed_knee(be_mm=120.0, le_mm=55.0), S.props(COL), 110.0)
    assert e["be_mm"] == pytest.approx(100.0) and e["le_mm"] == pytest.approx(45.0)


def test_sizer_ep_dict_passes_unchanged():
    """peb_autosize.ep_dict applies the same rule: its be / lv / le are never replaced."""
    import peb_autosize as A
    for kw in ({"n_out": 2, "n_in": 3, "pitch": 90.0, "b_plate": 280.0, "d_bolt": 24, "t": 40.0},
               {"n_out": 1, "n_in": 5, "pitch": 100.0, "b_plate": 260.0, "d_bolt": 30, "t": 45.0},
               {"n_out": 1, "n_in": 1, "pitch": 160.0, "b_plate": 200.0, "d_bolt": 20, "t": 20.0}):
        ep = A.ep_dict(KNEE, **kw)
        used, _notes = P.checked_end_plate(ep, KNEE, {"plate_b_mm": kw["b_plate"]}, {"steel_grade": "E350"})
        for k in ("be_mm", "lv_mm", "le_mm"):
            assert used[k] == ep[k], (kw, k)


def test_beam_column_connection_uses_the_derived_geometry():
    import india_connection_design as CD
    cfg = {"steel_grade": "E350", "connections": {"beam_column": {KNEE: {
        "type": "end_plate", "end_plate": _typed_knee(), "plate_b_mm": 280.0, "gauge_mm": 110.0}}}}
    p = S.props(KNEE)
    out = CD.beam_column_connection(cfg, {"section": KNEE, "role": "beam"}, p, 350.0)
    exp = C.end_plate_moment_capacity(**dict(_typed_knee(), be_mm=90.0, lv_mm=48.0, plate_grade="E250"))
    assert out["moment_capacity_Nmm"] == pytest.approx(exp["capacity_Nmm"])
    assert out["geometry_notes"] and "be_mm 120 -> 90.0" in out["moment"]["cite"]


def _gold_cases():
    return json.load(open(GOLDS, encoding="utf-8"))


@pytest.mark.parametrize("case", _gold_cases(), ids=lambda c: "%s-%s-%s" % (c["job"], c["kind"], c["key"]))
def test_peb_golds_end_plates_unchanged(case):
    """Every end plate of the PEB golds IN_Ex1-Ex4 (IN_Ex5 runs the IN_Ex1 cfg as built): be / lv / le as declared
    (their helper applies the rule), and the column flange strip of the knees and the canopy root unchanged."""
    _reg(case["section"], **case["dims"])
    ep = case["end_plate"]
    used, notes = P.checked_end_plate(ep, case["section"], case["spec"], {"steel_grade": "E350"}, case["kind"])
    for k in ("be_mm", "lv_mm", "le_mm"):
        assert used[k] == ep[k], k
    assert not any("strip geometry" in n for n in notes)
    if case.get("column_section"):
        _reg(case["column_section"], **case["column_dims"])
        cf = P.column_flange_strip(used, S.props(case["column_section"]), case["spec"].get("gauge_mm"))
        assert cf["be_mm"] == used["be_mm"] and cf["le_mm"] == used["le_mm"]
