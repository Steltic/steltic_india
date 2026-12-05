"""Base concrete grade rule (owner, Dec 2026): when the plate bearing fails at the declared fck, the engine checks the
base again at the next IS 456 grades up to M50 and states the grade required instead of failing the base."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_connections as C  # noqa: E402

BASE = dict(B_mm=400.0, L_mm=500.0, t_plate_mm=40.0, fy_plate_MPa=240.0, fck_MPa=20.0, col_d_mm=300.0,
            col_bf_mm=200.0, col_tf_mm=12.0, is800_edition="2026",
            anchors=dict(n_total=6, n_tension=3, d_mm=24, grade="8.8", f_mm=190.0, pitch_mm=120.0))


def _bearing(r):
    return {k: r["checks"][k] for k in ("bearing", "y:bearing", "bearing_biaxial") if k in r["checks"]}


def test_declared_grade_kept_when_bearing_passes():
    r = C.base_plate_design_biaxial(P_N=300e3, **BASE)
    assert all(c.get("ok") is not False for c in _bearing(r).values())
    assert "fck_required_MPa" not in r and "concrete_grade" not in r["checks"]


def test_grade_raised_to_the_lowest_that_bears():
    P = 1.4e6                                         # 7 MPa on 400 x 500: fails 0.3 fck at M20 (6 MPa)
    off = C.base_plate_design_biaxial(P_N=P, fck_upgrade=False, **BASE)
    assert any(c.get("ok") is False for c in _bearing(off).values())
    r = C.base_plate_design_biaxial(P_N=P, **BASE)
    assert r["fck_required_MPa"] == 25.0 and r["fck_declared_MPa"] == 20.0
    assert all(c.get("ok") is not False for c in _bearing(r).values())
    assert r["checks"]["concrete_grade"]["ok"] is True and "M25" in r["checks"]["concrete_grade"]["cite"]
    # a lower cap leaves the declared result, with the note
    capped = C.base_plate_design_biaxial(P_N=P, fck_max_MPa=20.0, **BASE)
    assert any(c.get("ok") is False for c in _bearing(capped).values())


def test_beyond_m50_the_base_still_fails():
    r = C.base_plate_design_biaxial(P_N=4.0e6, **BASE)             # 20 MPa: beyond 0.3 x 50
    assert r["fck_required_MPa"] is None and "M50" in r["note"]
    assert any(c.get("ok") is False for c in _bearing(r).values())


def test_grout_raised_with_the_concrete():
    r = C.base_plate_design_biaxial(P_N=1.4e6, grout_fck_MPa=20.0, **BASE)
    assert r["fck_required_MPa"] == 25.0 and "grout" in r["checks"]["concrete_grade"]["cite"]


def test_bearing_target_raises_the_grade_to_a_margin():
    # 7 MPa: M25 bears at D/C 7 / 7.5 = 0.93; a sizer margin of 0.85 needs M30 (D/C 0.78)
    r = C.base_plate_design_biaxial(P_N=1.4e6, **BASE)
    assert r["fck_required_MPa"] == 25.0
    m = C.base_plate_design_biaxial(P_N=1.4e6, fck_bearing_target=0.85, **BASE)
    assert m["fck_required_MPa"] == 30.0
    assert all(c["dc"] <= 0.85 for c in _bearing(m).values() if c.get("dc") is not None)
    # at a bearing already below the target, nothing is raised
    low = C.base_plate_design_biaxial(P_N=300e3, fck_bearing_target=0.85, **BASE)
    assert "fck_required_MPa" not in low
