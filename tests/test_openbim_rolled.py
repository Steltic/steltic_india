"""Native openBIM handoff of a finished rolled (non-PEB) HR job (steel_engine/openbim_physical.py, rolled branch):
the IN_Ex13 five-storey SCBF fixture with its declared bases, beam shear plates, brace ends and column splices, run
through design_and_report so the handoff is written at the end of the job."""
import json
import math
import os

import pytest

from _ex1_fixture import ex1_cfg_is, stage_ex1_rag

import openbim_handoff as OH
import openbim_physical as OP

EMBEDMENT = {"capacity_N": 900e3, "source": "EOR input (foundation engineer)",
             "cite": "EOR anchorage design (declared input for the test)"}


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
    jobs = tmp_path_factory.mktemp("rolled_bim_jobs")
    os.environ["STELTIC_TEST_JOBS"] = str(jobs)
    os.environ["STEEL_BUILDER_JOBS"] = str(jobs)
    cfg, _ = ex1_cfg_is(design=True, embedment=EMBEDMENT)
    stage_ex1_rag(os.path.join(str(jobs), "rolled_bim"))
    out = P.design_and_report("rolled_bim", cfg, do_report=True)
    assert "openbim_handoff_error" not in out, out.get("openbim_handoff_error")
    return out["root"], json.load(open(out["openbim_handoff"], encoding="utf-8"))


def test_rolled_job_is_exported_and_bound(handoff):
    root, data = handoff
    assert OP.supported(root)
    ev = data["source_evidence"]
    assert ev["bound_elements"] == ev["native_elements"] > 0
    assert ev["selections_checked"] > 0
    for c in data["connections"]:
        assert c.get("detailing") in ("parts", "delegated"), c["id"]
        assert bool(c.get("parts")) == (c["detailing"] == "parts"), c["id"]
    again = json.load(open(OH.export_handoff(root), encoding="utf-8"))
    assert again["connections"] == data["connections"] and again["members"] == data["members"]


def test_columns_are_continuous_between_section_changes(handoff):
    _, data = handoff
    cols = [m for m in data["members"] if m["role"] == "column"]
    # five storeys of columns: every physical column spans its whole section run, at least one more than a storey
    assert any(len(m.get("source_elements", [])) > 1 for m in cols)
    for m in cols:
        assert m["start"][2] < m["end"][2]
        refs = m.get("source_elements") or [m["source_element"]]
        assert {r["source_profile"] for r in refs} == {m["profile"]}
    # rolled catalogue profiles are declared with their IS 808 dimensions
    for m in cols:
        assert {"d", "b", "tw", "tf"} <= set(data["profiles"][m["profile"]]["dimensions_mm"])


def test_fin_plates_follow_the_beam_shear_selection(handoff):
    root, data = handoff
    snap = json.load(open(os.path.join(root, "design", "cfg_snapshot.json"), encoding="utf-8"))
    members = {m["id"]: m for m in data["members"]}
    shear = [c for c in data["connections"] if c["type"] == "beam shear connection"]
    assert shear
    for c in shear:
        fins = [p for p in c["parts"] if p["id"].endswith("-FP")]
        assert fins
        for fp in fins:
            pre = fp["id"][:-3]
            bolts = [p for p in c["parts"] if p["kind"] == "bolt" and p["id"].startswith(pre + "-B")]
            row = next(r for r in c["selection"] if r["role"] == "fin plate" and r["field"] == "thickness_mm"
                       and fp["id"] in r["parts"])
            spec = OH._pointer(snap, row["source"].rsplit("/", 1)[0])
            assert fp["thickness_mm"] == spec["t_plate_mm"]
            assert len(bolts) == spec["bolts"]["n_bolts"] == len(fp["openings"])
            assert {b["diameter_mm"] for b in bolts} == {spec["bolts"]["d_mm"]}
            beam = members[pre.split("-")[-1]]
            bores = [v for v in beam.get("member_voids", []) if v["id"].startswith(pre + "-H")]
            assert len(bores) == len(bolts)


def test_base_anchor_holes_follow_the_engine_layout(handoff):
    root, data = handoff
    bases = [c for c in data["connections"] if c["type"] == "column base" and c.get("parts")]
    assert bases
    for c in bases:
        plate = c["parts"][0]
        centres = [[sum(p[i] for p in ring) / len(ring) for i in range(2)] for ring in plate["openings"]]
        d0 = max(math.dist(ring[0][:2], ring[len(ring) // 2][:2]) for ring in plate["openings"])
        for i, a in enumerate(centres):
            for b in centres[i + 1:]:
                assert math.dist(a, b) > d0, c["id"]          # no two anchor holes overlap


def test_braces_and_splices_are_delegated_with_their_records(handoff):
    _, data = handoff
    kinds = {c["type"] for c in data["connections"]}
    assert {"brace end", "column base", "beam shear connection"} <= kinds
    for c in data["connections"]:
        if c["type"] in ("brace end", "column splice", "brace crossing"):
            assert c["detailing"] == "delegated"
