"""Native openBIM handoff of a finished PEB job (steel_engine/openbim_physical.py): the mini portal of
tests/_peb_fixture.py with designed knee, apex and splice end plates, run through design_and_report so the handoff
is written at the end of the job. Checks the physical parts against the native selections and the geometry rules
that keep the placed steel clear (sloping tapered flange, column stub above the knee workline, X-brace crossings)."""
import json
import math
import os

import pytest

from _peb_fixture import mini_peb_cfg, stage_rag
from test_peb_2026_10 import _mini_connections

import openbim_handoff as OH


@pytest.fixture(autouse=True)
def _si_units():
    import india_units as IU
    prev = IU.active_unit_system()
    IU.activate_si()
    yield
    if prev != "N-mm":
        IU.activate_kip_in()


@pytest.fixture(scope="module")
def handoff(tmp_path_factory):
    import pipeline as P
    jobs = tmp_path_factory.mktemp("peb_bim_jobs")
    os.environ["STELTIC_TEST_JOBS"] = str(jobs)
    os.environ["STEEL_BUILDER_JOBS"] = str(jobs)
    cfg = _mini_connections(mini_peb_cfg("peb_bim"))
    stage_rag(os.path.join(str(jobs), "peb_bim"))
    out = P.design_and_report("peb_bim", cfg, do_report=True)
    assert "openbim_handoff_error" not in out, out.get("openbim_handoff_error")
    path = out["openbim_handoff"]
    return out["root"], json.load(open(path, encoding="utf-8"))


def _joints(data, kind):
    return [c for c in data["connections"] if c["type"] == kind]


def test_handoff_is_written_and_bound(handoff):
    root, data = handoff
    ev = data["source_evidence"]
    assert ev["producer"] == "steltic_india.openbim_handoff"
    assert ev["bound_elements"] == ev["native_elements"] > 0
    assert ev["selections_checked"] > 0
    assert data["project"]["require_connection_parts"] is True
    # every connection is either drawn with parts or delegated with its native records
    for c in data["connections"]:
        assert c.get("detailing") in ("parts", "delegated"), c["id"]
        assert bool(c.get("parts")) == (c["detailing"] == "parts"), c["id"]
    # the export is reproducible from the saved job
    again = json.load(open(OH.export_handoff(root), encoding="utf-8"))
    assert again["connections"] == data["connections"] and again["members"] == data["members"]


def test_knee_parts_follow_the_native_selection(handoff):
    root, data = handoff
    snap = json.load(open(os.path.join(root, "design", "cfg_snapshot.json"), encoding="utf-8"))
    knees = _joints(data, "portal knee")
    assert knees
    for k in knees:
        parts = {p["id"]: p for p in k["parts"]}
        ep = parts[k["id"] + "-EP1"]
        bolts = [p for p in k["parts"] if p["kind"] == "bolt"]
        sel = {(r["role"], r["field"]): r for r in k["selection"]}
        spec = OH._pointer(snap, sel[("end plate", "thickness_mm")]["source"].rsplit("/end_plate/", 1)[0])
        assert ep["thickness_mm"] == spec["end_plate"]["t_plate_mm"] == sel[("end plate", "thickness_mm")]["value"]
        assert len(bolts) == sel[("bolt", "count")]["value"] == 2 * k["parameters"]["bolt_rows"]
        assert k["parameters"]["bolt_rows"] >= len(spec["end_plate"]["rows"])
        assert {b["diameter_mm"] for b in bolts} == {spec["end_plate"]["d_mm"]}
        assert len(ep["openings"]) == len(bolts)
        assert set(sel[("bolt", "count")]["parts"]) == {b["id"] for b in bolts}
        # bolts are perpendicular to the plate and span it
        nrm = _normal(ep["outline"])
        for b in bolts:
            axis = _unit([q - p for p, q in zip(b["start"], b["end"])])
            assert abs(abs(sum(a * n for a, n in zip(axis, nrm))) - 1.0) < 1e-6


def test_tapered_column_face_and_stub(handoff):
    _, data = handoff
    members = {m["id"]: m for m in data["members"]}
    for k in _joints(data, "portal knee"):
        col = next(members[m] for m in k["members"] if members[m]["role"] == "column")
        ep = next(p for p in k["parts"] if p["id"].endswith("-EP1"))
        nrm = _normal(ep["outline"])
        if col.get("end_profile") and col["end_profile"] != col["profile"]:
            # the plate lies on the sloping flange of the tapered column, not on a vertical plane
            assert abs(nrm[2]) > 1e-4
        top = max(col["start"][2], col["end"][2])
        if max(p[2] for p in ep["outline"]) > top + 1.0:
            ids = {p["id"] for p in k["parts"]}
            assert {k["id"] + s for s in ("-CF1", "-CF2", "-CW", "-CC")} <= ids
            assert k["parameters"]["column_stub_mm"] > 0
        # every column-flange bore lies below the column top
        for v in col.get("member_voids", []):
            if v.get("connection") == k["id"]:
                assert min(v["start"][2], v["end"][2]) - v["diameter_mm"] / 2 < top


def test_stub_cut_keeps_bolt_holes_whole():
    """A prismatic column top is lowered below any knee bolt hole that would straddle it (openbim_physical.stub_cut)."""
    import openbim_physical as OP
    cut = OP.Builder.stub_cut
    rh = 11.0
    assert cut([-200.0, 60.0], rh) == 0.0                  # every hole clear of the workline
    assert cut([5.0, -120.0], rh) == 7.0                   # under the straddling hole, 1 mm clear
    assert cut([5.0, -14.0], rh) == 26.0                   # the next row down straddles the lowered top too
    for levels in ([5.0, -120.0], [5.0, -14.0], [0.0, -45.5, -91.0]):
        c = cut(levels, rh)
        assert c == round(c, 1) and all(s - rh > -c + 0.5 or s + rh < -c - 0.5 for s in levels)


def test_beam_into_flange_tips_stops_at_the_column_web():
    """A member framing into a column's flange-tip side stops at the web face when it fits between the flanges."""
    import openbim_physical as OP
    B = object.__new__(OP.Builder)
    B.data = {"profiles": {"WI500X200X10X6": {"family": "I", "dimensions_mm": {"d": 500, "b": 200, "tf": 10, "tw": 6}},
                           "WI300X150X8X5": {"family": "I", "dimensions_mm": {"d": 300, "b": 150, "tf": 8, "tw": 5}},
                           "WI300X500X8X5": {"family": "I", "dimensions_mm": {"d": 300, "b": 500, "tf": 8, "tw": 5}},
                           "CHS168.3X6": {"family": "CHS", "dimensions_mm": {"diameter": 168.3, "t": 6}}}}
    B.nodes = {1: [0.0, 0.0, 6000.0]}
    B.rows = {"C": {"role": "column", "start": [0, 0, 0], "end": [0, 0, 6000], "profile": "WI500X200X10X6",
                    "ref_direction": [1, 0, 0]},
              "B": {"role": "roof beam", "start": [0, 0, 6000], "end": [6000, 0, 6000], "profile": "WI300X150X8X5"},
              "W": {"role": "roof beam", "start": [0, 0, 6000], "end": [6000, 0, 6000], "profile": "WI300X500X8X5"},
              "R": {"role": "column", "start": [0, 0, 0], "end": [0, 0, 6000], "profile": "CHS168.3X6"}}
    _, X, Y = B.frame_of("C")
    hy, hx, _ = B.half_at("C", 1)
    assert abs(OP.dot(X, [1, 0, 0])) == 1 and hy == 250 and hx == 100
    assert B.web_face("B", 1, "C", Y, hy) == 3.0                      # 75 mm half width < 240 mm between flanges
    assert B.web_face("W", 1, "C", Y, hy) is None                     # too wide: stays at the flange tips
    assert B.circular("R") and not B.circular("C") and not B.tapered("C")


def test_x_braces_cross_without_overlap(handoff):
    _, data = handoff
    crossings = _joints(data, "brace crossing")
    assert crossings, "the mini portal has X-bracing in both long walls"
    members = {m["id"]: m for m in data["members"]}
    for x in crossings:
        cont, a, b = x["members"]
        assert x["detailing"] == "delegated"
        pa, pb = members[a], members[b]
        assert pa["end"] == pb["start"] == x["at"]
        assert pa["source_element"]["tag"] == pb["source_element"]["tag"]
        assert pa["source_element"]["piece_mm"][1] == pb["source_element"]["piece_mm"][0]
        assert pa["end_cutbacks_mm"][1] == pb["end_cutbacks_mm"][0] > 0
        assert "piece_mm" not in members[cont].get("source_element", {})


def test_pieces_must_cover_the_native_element(handoff):
    root, data = handoff
    bad = json.loads(json.dumps(data))
    piece = next(m for m in bad["members"] if "piece_mm" in m.get("source_element", {}))
    piece["source_element"]["piece_mm"][0] += 10.0
    a, b = piece["start"], piece["end"]
    L = math.dist(a, b)
    piece["start"] = [p + 10.0 * (q - p) / L for p, q in zip(a, b)]
    with pytest.raises(ValueError, match="do not cover the native element"):
        OH.export_handoff(root, bad)


def test_selection_pointers_are_checked(handoff):
    root, data = handoff
    bad = json.loads(json.dumps(data))
    knee = _joints(bad, "portal knee")[0]
    row = next(r for r in knee["selection"] if r["field"] == "thickness_mm")
    row["value"] += 2.0
    with pytest.raises(ValueError):
        OH.export_handoff(root, bad)


def _unit(v):
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def _normal(ring):
    o = ring[0]
    n = [0.0, 0.0, 0.0]
    for p, q in zip(ring, ring[1:] + ring[:1]):
        a = [x - y for x, y in zip(p, o)]
        b = [x - y for x, y in zip(q, o)]
        n = [n[0] + a[1] * b[2] - a[2] * b[1], n[1] + a[2] * b[0] - a[0] * b[2], n[2] + a[0] * b[1] - a[1] * b[0]]
    return _unit(n)
