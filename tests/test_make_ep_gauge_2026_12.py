"""Sizer fix 2026-12 (warehouse1 and the Ex2-Ex4 Gemini runs): peb_autosize.make_ep builds a joint's end plate at the
joint spec's declared gauge (spec gauge_mm), the gauge peb_checks.end_plate_geometry_limits checks it with.  It used
the bolt-size default (110 below M30) unless gauge_fixed, so a knee re-sized from M30 to M24 under a declared 120 mm
gauge carried lv 45 where the engine takes 49 and noted the replacement in the design of record.  ep_dict also rounds
be down and lv up to 0.1 mm, so a ratio pitch (80.85) never comes out wider than the rows allow."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "steel_engine"))

import peb_autosize as A            # noqa: E402
import peb_checks as P              # noqa: E402
import sections as S                # noqa: E402

RAF = "WI975X260X14X6"              # warehouse1 optimised knee face (tf 14, tw 6)


@pytest.fixture(autouse=True)
def _sections():
    S.register_custom_sections({"custom_sections": {RAF: {"type": "welded_I", "D_mm": 975.0, "bf_mm": 260.0,
                                                          "tf_mm": 14.0, "tw_mm": 6.0, "source": "test fixture"}}})


def _par(**kw):
    par = {"t": 45.0, "d": 24, "grade": "10.9", "plate_grade": "E250", "n_out": 2, "n_in": 4,
           "pitch_rule": ("abs", 100.0), "b_plate": 300.0, "web_doubler": 10.0, "member_fy": 350.0, "gauge": 120.0}
    par.update(kw)
    return par


def test_declared_gauge_used_below_m30():
    ep = A.make_ep(_par(), RAF)
    assert ep["lv_mm"] == pytest.approx(49.0)                   # 120/2 - 6/2 - 8, not 110/2 - 3 - 8 = 44 -> 45
    used, notes = P.checked_end_plate(ep, RAF, {"plate_b_mm": 300.0, "gauge_mm": 120.0}, {"steel_grade": "E350"})
    assert notes == [] and used is ep


@pytest.mark.parametrize("d, g, lv", [(24, None, 45.0), (30, None, 49.0), (30, 140.0, 59.0), (20, 100.0, 45.0)])
def test_default_only_when_undeclared(d, g, lv):
    ep = A.make_ep(_par(d=d, gauge=g), RAF)
    assert ep["lv_mm"] == pytest.approx(lv)
    spec = {"plate_b_mm": 300.0}
    if g:
        spec["gauge_mm"] = g
    assert P.checked_end_plate(ep, RAF, spec, {"steel_grade": "E350"})[1] == []


def test_ratio_pitch_be_rounded_down():
    # a ratio pitch (hf - 120)/k can land on a 0.05 edge (80.85): round(80.85, 1) = 80.9 > the row pitch
    ep = A.ep_dict(RAF, t=30.0, d_bolt=24, n_out=2, n_in=2, pitch=80.85, b_plate=300.0, gauge=120.0)
    assert ep["be_mm"] == pytest.approx(80.8)
    assert P.checked_end_plate(ep, RAF, {"plate_b_mm": 300.0, "gauge_mm": 120.0}, {"steel_grade": "E350"})[1] == []


def test_lv_rounded_up():
    assert A._ceil1(49.44) == pytest.approx(49.5) and A._ceil1(49.0) == pytest.approx(49.0)
    assert A._floor1(80.85) == pytest.approx(80.8) and A._floor1(90.0) == pytest.approx(90.0)
