# 2026-12: declared end-plate geometry is checked; PEB resize instruction

## Engine: end-plate strip geometry

A review of an engineer's PEB job (an IN_Ex1-type shed) found the knee end plate passing at D/C 0.95 only because its
cfg.py typed IS 800 10.4.7 strip values the joint does not have. It used be 120 mm over a 90 mm row pitch, and an lv
shorter than the bolt-to-weld-toe distance. The engine took `be_mm`, `lv_mm`, `le_mm` and `web_fy_MPa` as given.

`peb_checks.checked_end_plate` now derives the strip from the declared rows, plate width (`plate_b_mm`) and gauge
(`gauge_mm`), using the same rule as the PEB golds' `bolted_end_plate` helper and `peb_autosize.ep_dict`:

| value | limit |
|---|---|
| `be_mm` | at most the row pitch (the closest two rows on the same side of a flange) and b/2 |
| `le_mm` | at most the edge distance (b - g)/2 (10.4.7: the end distance bounds le) |
| `lv_mm` | at least the bolt centre to the weld toe: the larger of row 1's distance from the flange centre - tf/2 - weld and g/2 - tw/2 - weld |

A typed value more favourable than the limit is replaced by the derived value. The joint record's cite and notes name
the joint and give the typed and derived values. Values on the safe side are kept.

The check applies to:
- the knee end plate (`knee_records`);
- the apex, rafter splice and canopy root (`splice_records`);
- the S12 / capacity-design end plate (`india_connection_design.beam_column_connection`).

The column flange T-stub at the knee and the canopy root is also bounded by the column flange: be <= bf_c/2 and
le <= (bf_c - g)/2. A typed `column_flange_lv_mm` shorter than the gauge gives is replaced in the same way.

The splice check uses the section the plate is built on: the one whose d - tf is the plate's `hf_mm`, else the
smaller section.

The sizer's local joint checks (`peb_autosize.knee_rows` and `splice_fixed`) apply the same rules, so the sizer and
the full run agree.

`tests/test_peb_2026_10.py::test_knee_reverse_and_column_flange_rows` is updated. Its mini fixture types lv 45 where
the weld toe gives 47, so the test now expects the checked plate and the note.

A `web_fy_MPa` above the thickness-weighted IS 2062 Table 3 band of the member web and its doubler (E250 unless
`doubler_grade` is declared) is reported, not replaced. The PEB golds take the member fy (350) for the whole strip
with an 8 mm doubler of undeclared grade. Weighting it as E250 would move the IN_Ex1 knee from 0.969 to 1.067 and the
IN_Ex3 knee from 0.918 to 1.003. That is an owner decision on the golds (declare the doubler E350, or re-detail), not
a silent change.

### Regression

- PEB golds IN_Ex1-Ex5 run on main and on this branch: all 41,120 D/C values in the five calc packages are identical.
  The web-fy note is the only change.
- The engineer's job (scratch copy) on this branch:
  - knee end plate 0.953 -> 1.291 (be 120 -> 90, lv 42 -> 44);
  - knee column flange 0.917 -> 1.071;
  - apex 0.875 -> 1.100 (be 100 -> 85, lv 40 -> 44.5).
- Tests: `tests/test_end_plate_geometry_2026_12.py`, including every gold end plate from
  `tests/fixtures/peb_gold_end_plates.json`.

## PEB resize instruction

`docs/PEB_RESIZE_AGENT.md` explains how to take any PEB job to minimum steel with the published sizer. It covers:
- the cfg.py rules that stop the sizer (systems and R constants, no `is800_edition` in cfg.py, `LR` / `DADO_H`,
  end plates from `peb_autosize.ep_dict`, starting joints that pass);
- the size, rebuild and deliver steps;
- the acceptance list and the report.

It comes with two scripts:
- `scripts/peb_resize_job.py`: sizes a job folder on one route (ndf, ductile or 2007) without touching it;
- `scripts/peb_make_job.py`: rebuilds the best run as a complete job and checks that its member D/C matches the
  sizer's.
