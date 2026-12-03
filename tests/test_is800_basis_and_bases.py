import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "steel_engine")]
from steltic import agent, config
from steltic.india_collections import stem_for_collection
from steltic.job_tools import JobWorkspace
from india_connections import base_plate_design_biaxial
from is800_edition import apply_job_edition


def test_new_and_resumed_design_basis(tmp_path):
    job = tmp_path / "job"
    assert agent._job_edition(job, "design a shed", False) == "2026"
    assert agent._job_edition(job, "", True) == "2026"
    legacy = tmp_path / "older"
    assert agent._job_edition(legacy, "", True) == "2007"
    assert agent._job_edition(legacy, "use IS 800:2007", False) == "2007"
    assert stem_for_collection("IS 800:2007") == "IS_800_2007"
    assert stem_for_collection("IS 800") == "IS_800_2026"


def test_unverified_edition_is_rejected_on_the_wire(tmp_path, monkeypatch):
    ws = JobWorkspace(tmp_path)
    monkeypatch.setattr(config, "RAG_API_URL", "http://localhost/query")
    with patch("urllib.request.urlopen") as opened:
        response = opened.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"found": True, "results": [
            {"source": "IS_800_2007", "text": "legacy test fixture"}]}).encode()
        result, error = ws._rag_post("15.2.2", "engineering_standards_IS800")
        assert error is None and not result["found"] and result["results"] == []
        assert json.loads(opened.call_args.args[0].data)["stem"] == "IS_800_2026"


def test_governing_edition_is_consistent_across_job_units(tmp_path):
    job = tmp_path / "complex"
    unit = job / "units" / "A"
    unit.mkdir(parents=True)
    agent._job_edition(job, "Design the buildings to IS 800:2026", False)
    assert apply_job_edition({}, unit) == "2026"
    assert apply_job_edition({"is800_edition": "2007"}, unit) == "2007"
    agent._job_edition(unit, "Use IS 800:2007", False)
    assert apply_job_edition({}, unit) == "2007"
    with pytest.raises(ValueError, match="one governing edition"):
        agent._job_edition(job, "Use both IS 800:2007 and IS 800:2026", False)
    (job / "is800_basis.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing IS 800 edition"):
        agent._job_edition(job, "", True)


def base(**fields):
    kwargs = dict(P_N=960000, B_mm=400, L_mm=600, t_plate_mm=50, fy_plate_MPa=250,
                  fck_MPa=40, col_d_mm=300, col_bf_mm=220, col_tf_mm=10, anchors={"n_total":4})
    return base_plate_design_biaxial(**{**kwargs, **fields})


def test_bearing_and_anchor_boundaries():
    assert base()["checks"]["bearing"]["limit"] == 24
    kw = dict(is800_edition="2026", grout_fck_MPa=30)
    plain = base(**kw)
    assert plain["checks"]["bearing"]["limit"] == 9
    assert plain["checks"]["minimum_anchor_count"]["ok"]
    capped = base(**kw, pedestal_area_mm2=16 * 400 * 600, transfers_earthquake=True)
    assert capped["checks"]["bearing"]["limit"] == 27
    assert not capped["checks"]["minimum_anchor_count"]["ok"]
    assert base(**kw, transfers_earthquake=True, anchors={"n_total":6})["checks"]["minimum_anchor_count"]["ok"]
    assert base(**kw, anchors={})["checks"]["minimum_anchor_count"]["ok"] is None
    with pytest.raises(ValueError):
        base(**kw, pedestal_area_mm2=120000)
    with pytest.raises(ValueError):
        base(**kw, anchors={"n_total":4.5})


def test_concurrent_corner_pressure_uses_current_bearing_strength():
    checks = base(is800_edition="2026", pedestal_area_mm2=4*400*600, grout_fck_MPa=30,
                  Mz_Nmm=12e6, My_Nmm=6e6)["checks"]
    assert checks["bearing_biaxial"]["value"] == pytest.approx(4 + .5 + .375)
    assert checks["bearing_biaxial"]["limit"] == 18
    assert checks["bearing_biaxial"]["clause"] == "IS 800:2026 14.4.1"


@pytest.mark.parametrize(("provided", "expected_dc", "expected_ok"), [
    (16, 0.375, True), (6, 1.0, True), (4, 1.5, False), (0, None, False), (None, None, None),
])
def test_seismic_anchor_count_uses_required_over_provided(provided, expected_dc, expected_ok):
    anchors = {} if provided is None else {"n_total": provided}
    check = base(is800_edition="2026", transfers_earthquake=True, anchors=anchors)["checks"]["minimum_anchor_count"]
    assert (check["value"], check["limit"]) == (6, provided)
    assert (check["dc"], check["ok"]) == (expected_dc, expected_ok)
