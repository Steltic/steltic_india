"""IS 800:2026 Section 18 member inputs (contract/IS800_2026.md) reach the member records through
cfg['member_overrides'] (design_pipeline.member_override / _member_input_record)."""
import design_pipeline as DP

S18 = {"lateral_support_capacity_N": 1.0e5, "splice": {"height_mm": 1200.0, "shear_capacity_N": 2.0e5,
                                                       "smaller_section": "WPB300X300X88.34"},
       "clear_height_mm": 7400.0, "tack_spacing_mm": 600.0, "element_r_min_mm": 15.2, "tack_fastener": "weld",
       "bolts_in_middle_quarter": False, "rbs": {"c_mm": 40.0}}


def test_section18_inputs_are_override_fields():
    for k in S18:
        assert k in DP._OVERRIDE_FIELDS, k


def test_member_override_carries_section18_inputs():
    cfg = {"member_overrides": {"lateral_col:WPB300X300X88.34": dict(S18)}}
    fields, keys = DP.member_override(cfg, 7, "col", "WPB300X300X88.34", "lateral_col")
    for k, v in S18.items():
        assert fields.get(k) == v, k
    assert keys
