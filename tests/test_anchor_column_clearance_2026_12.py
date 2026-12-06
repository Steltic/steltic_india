"""Column-base anchors clear of the column steel (Dec 2026 HR issue): the base_plate_design gate
'geometry_anchor_column_clearance' and india_connections.clear_anchor_layout, applied by
india_connection_design.base_entry (design) and the openBIM exporter (drawings / IFC) alike."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import india_connections as C  # noqa: E402

NPB330 = {"shape": "I", "d": 334.0, "bf": 162.0, "tf": 13.5, "tw": 8.5, "r": 18.0}
WI225 = {"shape": "I", "d": 225.0, "bf": 200.0, "tf": 10.0, "tw": 4.0, "r": 0.0}
MB350 = {"shape": "I", "d": 350.0, "bf": 140.0, "tf": 14.2, "tw": 8.1, "r": 14.0}
BOX = {"shape": "box", "d": 400.0, "bf": 400.0, "tf": 20.0, "tw": 20.0}


def _clear(sp, col):
    a = sp["anchors"]
    pts = C.anchor_points(a, sp["B_mm"], sp["L_mm"])
    return min(C.anchor_column_gap(u, v, col) for u, v in pts) >= C.anchor_clearance_mm(a["d_mm"]) - 0.05


def test_gap_geometry():
    assert C.anchor_column_gap(0.0, 0.0, NPB330) == 0.0                    # on the web
    assert C.anchor_column_gap(0.0, 200.0, NPB330) == 200.0 - 167.0        # beyond the flange
    assert C.anchor_column_gap(100.0, 0.0, BOX) == 0.0                     # inside a box counts as steel
    assert abs(C.anchor_column_gap(60.0, 0.0, NPB330) - (60.0 - 4.25)) < 1e-9


def test_rows_on_the_flange_line_move_beyond_it():
    # Ex10 wind post: rows at f = 165 on a 334 deep column (the middle anchor in the flange)
    sp = {"B_mm": 400.0, "L_mm": 450.0, "anchors": {"n_total": 6, "n_tension": 3, "d_mm": 20, "f_mm": 165.0,
                                                    "pitch_mm": 120.0, "edge_mm": 50.0, "n_per_row": 3}}
    assert not _clear(sp, NPB330)
    sp2, note = C.clear_anchor_layout(sp, NPB330)
    assert note and _clear(sp2, NPB330) and sp2["anchors"]["n_total"] == 6
    assert sp2["L_mm"] == 500.0 and sp2["anchors"]["f_mm"] >= 167.0 + C.anchor_clearance_mm(20)
    assert sp["L_mm"] == 450.0                                               # the declared spec is not mutated


def test_pinned_peb_base_goes_either_side_of_the_web():
    # Ex1: 6 anchors declared between the flanges (f 100 on a 225 deep column, one on the web line)
    sp = {"B_mm": 260.0, "L_mm": 400.0, "anchors": {"n_total": 6, "n_tension": 2, "d_mm": 20, "f_mm": 100.0,
                                                    "pitch_mm": 160.0}}
    sp2, note = C.clear_anchor_layout(sp, WI225)
    assert note and "web" in note and _clear(sp2, WI225)
    pts = sp2["anchors"]["points_mm"]
    assert len(pts) == 6 and all(abs(u) >= 2.0 + C.anchor_clearance_mm(20) for u, _ in pts)
    assert all(abs(v) < 112.5 for _, v in pts) and (sp2["L_mm"], sp2["B_mm"]) == (400.0, 260.0)


def test_clear_layout_is_kept():
    sp = {"B_mm": 300.0, "L_mm": 500.0, "anchors": {"n_total": 6, "n_tension": 3, "d_mm": 20, "f_mm": 217.0,
                                                    "pitch_mm": 100.0, "n_per_row": 3}}
    assert C.clear_anchor_layout(sp, MB350) == (sp, None)


def test_gate_row_in_base_plate_design():
    base = dict(B_mm=400.0, L_mm=450.0, t_plate_mm=25.0, fy_plate_MPa=250.0, fck_MPa=25.0, col_d_mm=334.0,
                col_bf_mm=162.0, col_tf_mm=13.5, col_tw_mm=8.5, col_r_mm=18.0, col_shape="I")
    bad = C.base_plate_design(P_N=100e3, anchors={"n_total": 6, "n_tension": 3, "d_mm": 20, "f_mm": 165.0,
                                                  "pitch_mm": 120.0, "edge_mm": 50.0, "n_per_row": 3}, **base)
    assert bad["checks"]["geometry_anchor_column_clearance"]["ok"] is False
    sp2, _ = C.clear_anchor_layout({"B_mm": 400.0, "L_mm": 450.0, "anchors": {
        "n_total": 6, "n_tension": 3, "d_mm": 20, "f_mm": 165.0, "pitch_mm": 120.0, "edge_mm": 50.0,
        "n_per_row": 3}}, NPB330)
    good = C.base_plate_design(P_N=100e3, anchors=sp2["anchors"], **dict(base, L_mm=sp2["L_mm"]))
    assert good["checks"]["geometry_anchor_column_clearance"]["ok"] is True


def test_extra_anchors_fill_the_outer_row_when_an_inner_row_would_meet_the_other_side():
    # Ex2 PEB pinned base: 6 anchors, 2 a row at pitch 150, rows at +/-150 -- a stepped-in row would sit at v = 0 on
    # both sides (coincident holes, invalid plate polygon in the handoff); the extra anchor goes mid-row instead
    pts = C.anchor_points({"n_total": 6, "n_tension": 2, "d_mm": 20, "f_mm": 150.0, "pitch_mm": 150.0,
                           "n_per_row": 2}, 550.0, 400.0)
    assert sorted(pts) == sorted([(-75.0, -150.0), (0.0, -150.0), (75.0, -150.0),
                                  (-75.0, 150.0), (0.0, 150.0), (75.0, 150.0)])
    assert len(set(pts)) == len(pts)
    # an inner row that stays clear of the other side's is kept (rows at +/-290 and +/-140)
    pts = C.anchor_points({"n_total": 8, "n_tension": 3, "d_mm": 30, "f_mm": 290.0, "pitch_mm": 150.0,
                           "n_per_row": 3}, 700.0, 750.0)
    assert {abs(v) for _, v in pts} == {290.0, 140.0} and len(set(pts)) == 8
