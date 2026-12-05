"""IS 800:2026 clause labels (phase 3, S13-S15): rules carried unchanged from the 2007 edition get their 2026 numbers;
anything not verified keeps its 2007 label (and stays in the fourth-revision review); ordinary frames are Section 18
only (owner ruling R6)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steel_engine"))

import is800_edition as E  # noqa: E402
import india_is800_s12 as S12  # noqa: E402


@pytest.mark.parametrize("old,new", [
    ("IS 800:2007 12.7.3.2 / 6.4.1", "IS 800:2026 18.7.3.2 / 13.4.1"),
    ("IS 800:2007 12.7.3.4", "IS 800:2026 18.7.3.4"),
    ("IS 800:2007 12.7.2.3", "IS 800:2026 18.7.2.3"),
    ("IS 800:2007 12.8.2.4", "IS 800:2026 18.8.2.4"),
    ("IS 800:2007 10.3 at 12.7.3.1 force", "IS 800:2026 17.3 at 18.7.3.1 force"),
    ("IS 800:2007 10.5.7.1.2 at 12.7.3.1 force", "IS 800:2026 17.5.7.1 at 18.7.3.1 force"),
    ("IS 800:2007 12.11.2.3 / 8.4.2", "IS 800:2026 18.11.2.3 / 15.4.2"),
    ("IS 800:2007 12.5.2.2", "IS 800:2026 18.5.2.2"),
    ("IS 800:2007 10 / 7.3.4.1 / 6.2", "IS 800:2026 17 / 14.3.4.1 / 13.2"),
    ("IS 800:2007 12.10.2.1 (D-T10) + 6.2 / 6.3.3 / 6.4.1", "IS 800:2026 18.10.4.1(a) (D-T10) + 13.2 / 13.3.3 / 13.4.1"),
    ("IS 800:2007 12.4.2", "IS 800:2026 18.4.2"),
    ("IS 800:2007 9.3.1.2", "IS 800:2026 16.3.1.2"),
])
def test_verified_renumbering(old, new):
    assert E.translate_clause(old) == new


@pytest.mark.parametrize("old,new", [
    ("IS 800:2007 12.8.3.2 / 6.4.1", "IS 18168:2023 10.4.1 / IS 800:2026 13.4.1"),
    ("IS 800:2007 12.8.3.4", "IS 18168:2023 10.4.2 / 10.4.4"),
    ("IS 800:2007 10.3 at 12.8.3.1 force", "IS 800:2026 17.3 at IS 18168:2023 10.4.1 force"),
])
def test_scbf_connections_cite_is18168(old, new):
    """IS 800:2026 has no 18.8.3: SCBF connections are designed to IS 18168:2023 10.4."""
    assert E.translate_clause(old) == new


@pytest.mark.parametrize("label", [
    "IS 800:2007 8.2.2 (LTB) in the 9.3 interaction",       # 2026 rewrote LTB (15.2.2): not a renumbering
    "IS 800:2007 7.4 (7.4.2 gusseted base), 10.3, 10.5.7, 12.12",
    "IS 18168:2023 5.2(a) (governs; IS 800:2007 12.8.2.1)",
    "IS 800 12.5.2.2",
])
def test_unverified_labels_unchanged(label):
    assert E.translate_clause(label) == label


def test_translate_clauses_touches_labels_only():
    pkg = {"a": [{"clause": "IS 800:2007 12.7.3.2 / 6.4.1", "cite": "IS 800:2007 12.7.3.2 text",
                  "reason": "IS 800:2007 6.4.1"}], "limit_state": "IS 800:2007 10.3"}
    E.translate_clauses(pkg)
    assert pkg["a"][0]["clause"] == "IS 800:2026 18.7.3.2 / 13.4.1" and pkg["limit_state"] == "IS 800:2026 17.3"
    assert pkg["a"][0]["cite"].startswith("IS 800:2007") and pkg["a"][0]["reason"] == "IS 800:2007 6.4.1"


def test_section18_review_lists_only_unmapped_labels():
    checks = [dict(id="brace_conn_block_shear", clause="IS 800:2007 12.7.3.2 / 6.4.1", ok=True),
              dict(id="x", clause="IS 800:2007 8.2.2", ok=True)]
    S12._section18_sources(checks, "OCBF", "OMF")
    assert checks[0]["clause"] == "IS 800:2026 18.7.3.2 / 13.4.1"
    review = [c for c in checks if c["id"] == "fourth_revision_detail_review"]
    assert review and "8.2.2" in review[0]["reason"] and "12.7.3.2" not in review[0]["reason"]


def test_ordinary_frames_section18_only():
    md = {"members": [], "is800_edition": "2026", "forces": {}}
    rows = S12.section12_checks("OMF+OCBF", md, {"is800_edition": "2026", "zone": "II"})["checks"]
    row = next(r for r in rows if r["id"] == "ordinary_is18168_scope")
    assert row["ok"] is True and "R6" in row["cite"]
