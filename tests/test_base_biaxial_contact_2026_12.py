"""IS 800:2026 14.4.1 / 14.4.3.2: a column base in partial contact under biaxial bending is checked by the compatible
solution (rigid plate, linearly varying compression-only bearing, anchors elastic in tension) instead of being left
'not evaluated' (Ex6, Ex8, Ex10 HR runs, Dec 2026)."""
import math
import os
import sys
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_connections as C  # noqa: E402

B, L, F = 500.0, 700.0, 290.0
AB = 0.78 * math.pi * 36 ** 2 / 4.0
PTS = [(sx * F, y, 1.0) for sx in (-1.0, 1.0) for y in (-150.0, 0.0, 150.0)]

BASE = dict(B_mm=B, L_mm=L, t_plate_mm=50.0, fy_plate_MPa=250.0, fck_MPa=40.0, col_d_mm=400.0,
            col_bf_mm=300.0, col_tf_mm=20.0, is800_edition="2026",
            anchors=dict(n_total=6, n_tension=3, d_mm=36, grade="8.8", f_mm=F, pitch_mm=150.0, n_per_row=3,
                         f_y_mm=150.0, n_tension_y=2))


def test_uniaxial_limit_matches_the_elastic_compatibility_solution():
    P, M, n = 600e3, 300e6, 8.0
    u = C._bearing_linear(P, M, B, L, F, 3 * AB, n)
    s = C._biaxial_contact_solution(P, M, 0.0, B, L, PTS, AB, n)
    row = sum(t for x, y, t in s["anchors"] if x < 0)
    assert abs(s["fp_max_MPa"] / u["fp_max_MPa"] - 1) < 2e-3
    assert abs(row / u["T_N"] - 1) < 2e-3


def test_full_contact_matches_the_closed_form():
    P, Mz, My = 2000e3, 50e6, 30e6
    s = C._biaxial_contact_solution(P, Mz, My, B, L, PTS, AB, 8.0)
    closed = P / (B * L) + 6 * Mz / (B * L * L) + 6 * My / (L * B * B)
    assert abs(s["fp_max_MPa"] / closed - 1) < 1e-3 and s["T_max_N"] == 0.0


def test_equilibrium_in_partial_contact_and_uplift():
    for P in (300e3, 0.0, -200e3):
        Mz, My = 250e6, 120e6
        s = C._biaxial_contact_solution(P, Mz, My, B, L, PTS, AB, 8.0)
        assert s is not None and s["residual"] < 1e-6
        a, bx, cy = s["plane_MPa"]
        # anchors: tension-only, consistent with the plane (n Ab |s|)
        for x, y, t in s["anchors"]:
            sv = a + bx * x + cy * y
            assert abs(t - 8.0 * AB * max(-sv, 0.0)) < 1e-6 * max(t, 1.0)
        assert s["T_max_N"] > 0 and 0 < s["contact_fraction"] < 1


def test_2026_partial_biaxial_base_is_evaluated():
    r = C.base_plate_design_biaxial(P_N=300e3, Mz_Nmm=150e6, My_Nmm=60e6, V_N=50e3, **BASE)
    assert "biaxial_contact_review" not in r["checks"]
    for k in ("bearing_biaxial", "anchor_tension_biaxial_compatible", "plate_thickness_biaxial"):
        assert r["checks"][k]["dc"] is not None, k
        assert "14.4" in r["checks"][k]["clause"] or k.startswith("anchor")
    # every row is evaluated except the anchorage embedment (no EOR basis in this fixture)
    assert [k for k, c in r["checks"].items() if isinstance(c, dict) and c.get("ok") is None] == ["anchorage_embedment"]
    # the compatible anchor tension is below the superposition estimate the 2007 path keeps
    assert r["checks"]["anchor_tension_biaxial_compatible"]["value"] <= r["checks"]["anchor_tension_biaxial_10_3_5"]["value"]


def test_minor_axis_only_moment_is_evaluated():
    # Ex10: a base whose only moment is about the column minor axis
    r = C.base_plate_design_biaxial(P_N=200e3, Mz_Nmm=0.0, My_Nmm=80e6, V_N=20e3, **BASE)
    assert "biaxial_contact_review" not in r["checks"]
    assert r["checks"]["bearing_biaxial"]["dc"] is not None


def test_without_anchor_rows_the_row_stays_open():
    base = dict(BASE, anchors=dict(n_total=4, d_mm=36, grade="8.8"))
    r = C.base_plate_design_biaxial(P_N=300e3, Mz_Nmm=150e6, My_Nmm=60e6, V_N=50e3, fck_upgrade=False, **base)
    row = r["checks"]["biaxial_contact_review"]
    assert row["ok"] is None and "anchor rows" in row["reason"]


def test_perimeter_ring_anchors_are_all_located():
    # hr_autosize ring layout (Ex6): 3 anchors on each face, corners shared, 8 in total
    a = dict(n_total=8, n_tension=3, n_per_row=3, d_mm=30, f_mm=265.0, pitch_mm=215.0, f_y_mm=215.0,
             n_tension_y=3, note="perimeter ring: 3 anchors on each face (corners shared), 8 in total")
    pts = C._biaxial_anchor_points(a, 650.0, 750.0)
    assert len(pts) == 8
    assert {(x, y) for x, y, _ in pts} >= {(0.0, 215.0), (0.0, -215.0), (265.0, 0.0), (-265.0, 0.0)}
    import openbim_physical as OP
    ring = OP._ring_anchor_points({"layout": "ring"}, a)
    assert len(ring) == 8 and len({(round(u), round(v)) for u, v in ring}) == 8


def test_stalled_residual_is_accepted():
    # Ex7 base-e7 (3b566d6): the Newton residual chatters near 5e-9 (grid points switching) for all iterations;
    # the solution is accepted at the 1e-6 test instead of returning None
    pts = [(-495, -395, 1), (-495, -131.7, 1), (-495, 131.6, 1), (-495, 395, 1), (495, -395, 1), (495, -131.7, 1),
           (495, 131.6, 1), (495, 395, 1), (-165, -395, 1), (165, -395, 1), (-165, 395, 1), (165, 395, 1)]
    a = C._biaxial_contact_solution(199793.3, 173716313.4, 371520000.0, 950.0, 1150.0, pts, 1120.0,
                                    7.302967433402215)
    b = C._biaxial_contact_solution(199793.3, 173716313.4, 371520000.0, 950.0, 1150.0, pts, 1120.0, 7.31)
    assert a is not None and a["residual"] <= 1e-6
    assert abs(a["fp_max_MPa"] / b["fp_max_MPa"] - 1) < 5e-3


# ------------------------------------------------------------------ Ex9 issue 9: per-side scaling of the plate rows
EX9_LEANTO = dict(B_mm=450.0, L_mm=450.0, t_plate_mm=28.0, fy_plate_MPa=240.0, plate_grade="E250 B0", fck_MPa=30.0,
                  col_d_mm=220.0, col_bf_mm=220.0, col_tf_mm=16.0, is800_edition="2026",
                  anchors={"n_total": 6, "n_tension": 3, "d_mm": 36, "grade": "8.8", "f_mm": 165.0, "pitch_mm": 165.0,
                           "edge_mm": 60.0, "n_per_row": 3, "f_y_mm": 165.0, "n_tension_y": 2, "Anb_mm2": 817.0})


def test_ex9_leanto_floor_row_not_scaled_by_pressure():
    # Mz = 0: the major-axis 7.4.3.1 row sits on its ts >= tf floor (16^2 / 28^2) at P/A ~ 0.01 MPa; only ts scales
    r = C.base_plate_design_biaxial(P_N=1897.2, Mz_Nmm=0.0, My_Nmm=4.515e7, V_N=1.1085e6, **EX9_LEANTO)
    p7 = r["checks"]["plate_thickness_7_4_3_1"]
    assert p7["t_req_mm"] == pytest.approx(16.0) and p7["ts_mm"] < 2.0
    rc = r["bearing_biaxial_solution"]["fp_max_MPa"] / r["bearing"]["fp_max_MPa"]
    want = (max(p7["ts_mm"] * math.sqrt(rc), 16.0) / 28.0) ** 2
    pb = r["checks"]["plate_thickness_biaxial"]
    assert pb["dc"] < 1.0 and pb["ok"] is True                       # was 171 (the whole row x 523)
    assert pb["dc"] >= want - 1e-9 and pb["dc"] >= r["checks"]["y:plate_thickness"]["dc"]


def test_ex9_gusset_rows_scale_each_side_by_its_own_ratio():
    sp = dict(B_mm=1200.0, L_mm=1250.0, t_plate_mm=150.0, fy_plate_MPa=210.0, plate_grade="E250 B0", fck_MPa=45.0,
              col_d_mm=340.0, col_bf_mm=300.0, col_tf_mm=40.0, is800_edition="2026",
              stiffeners={"layout": "cross", "n_per_side": 6, "n_per_side_y": 6, "t_mm": 63.0, "h_mm": 400.0,
                          "fy_MPa": 230.0, "weld_column": {"type": "cjp"}, "weld_plate": {"type": "cjp"}},
              anchors={"n_total": 8, "n_tension": 3, "d_mm": 48, "grade": "8.8", "f_mm": 535.0, "pitch_mm": 510.0,
                       "edge_mm": 90.0, "n_per_row": 3, "Anb_mm2": 1473.0, "f_y_mm": 510.0, "n_tension_y": 3,
                       "note": "perimeter ring"})
    r = C.base_plate_design_biaxial(P_N=6981.9, Mz_Nmm=1.7408e9, My_Nmm=1.614e6, V_N=3.7367e6, **sp)
    pb = r["checks"]["plate_thickness_biaxial"]
    assert pb["dc"] < 2.0                                            # was 656 (y-row x tension ratio ~ 8e5)
    # no row is scaled by the other side's ratio: the bound is at least every uniaxial row and finite
    rows = [c["dc"] for k, c in r["checks"].items() if k.split(":")[-1].startswith(("plate_thickness", "gusset_"))
            and k != "plate_thickness_biaxial" and not c.get("gate") and c.get("dc") is not None]
    assert pb["dc"] >= max(rows) - 1e-9
    # a geometric gate is never scaled
    assert "gusset_outstand" not in pb["cite"]
