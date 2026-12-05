# steltic-india — 2026-12 purlins and girts by others (D-T5 rewritten)

Branch `feat/purlins-girts-by-others`, from main e5bb834 (PR #44). It applies the owner's decision of 2026-12: the
PEB purlins and girts are no longer sent to the CFS engine (`steltic_CFS_india`, IS 801 / IS 811). Engineers size them
from manufacturer load-span tables, so this engine only positions them and leaves their design to others. The IS 800
LTB / seismic modules (`india_is800_2026.py`, `india_is800_s12.py`, `india_combos.py`, `india_seismic_gates.py`) are
not touched.

## 1. Purlins and girts are positioned only

- **Ruling D-T5, rewritten** (`peb_report.OWNER_RULINGS` / `TRUSS_RULINGS`, `report_public.RULINGS`): purlins and
  girts positioned at the declared spacing with the declared section; their design is by others (manufacturer
  load-span tables); their positions are assumed to restrain the frame and their self-weight is included.
- **The record** (`design_pipeline.peb_secondary_record`): `{id, kind, section, span_mm, spacing_mm, continuity,
  mass_kg (nominal), design 'by others', design_basis 'by others (manufacturer load-span tables)', by_others True,
  restraint_assumption}`. No check rows, no D/C, no pass / fail. The CFS result import (sha256 provenance) is gone.
- **Old cfgs.** A `cfg['peb_secondary']` record that still carries the CFS engine's `checks`, `file`, `sha256` or an
  IS 801 `design_basis` does not crash: those keys are ignored (the file is never opened) and the record's `note`
  says so.
- **Status neutrality.** The records go to `calc_package['secondary_by_others']`, not to `secondary_members`. The
  design status (`india_seismic_gates.design_status`) reads `secondary_members` through `entry_findings`, where a
  record without numeric checks, or with found:false / DC None rows, is an open reason ("has no check with numeric
  demand and capacity", "not evaluated (found:false / DC None)"). So before, a missing or changed CFS result file made
  the job PARTIAL. Now the by-others records are not read by the status at all: not a failure, not an open item.
  Declared `secondary_members` (struts, lean-to columns) keep their IS 800 checks and still gate the status.
- **Report** (`peb_report`): a "Purlins and girts: design by others" section lists them as by-others scope (declared
  section, span, spacing, continuity, nominal mass). The restraints table is followed by the restraint assumption:
  the restraint the purlins / girts and the fly braces give the frame is an assumption of this design, to be
  confirmed by the purlin / girt designer. The IS 801 / IS 811 row is dropped from the standards table
  (`report_india._codes_table`).

## 2. Take-off: a separate nominal line, outside the designed kg/m2

- `peb_checks.tonnage`: the `secondary` group is gone from `kg`, `kg_per_m2` and `total_kg` (the designed steel). The
  purlin / girt mass from the declared sections is `tonnage['secondary_by_others'] = {label 'secondary – by others
  (nominal)', kg, kg_per_m2, items, basis}`.
- Consumers:
  - `peb_report`: the take-off table ends with "TOTAL (designed steel)", then the by-others line. A package made
    before 2026-12 (purlins in the `secondary` group) is shown the same way, its total recomputed without them.
  - `peb_outputs.write_bom`: the purlin / girt rows are listed apart ("design by others"), outside the BOM TOTAL,
    with a "secondary - by others (nominal)" subtotal; the category take-off adds the line "not in TOTAL". The
    return value carries `secondary_by_others_kg`.
  - `report_first_wave.premium_note`: the designed kg/m2, then "the purlins and girts, designed by others, add about
    X kg/m²". The "purlins limited to the IS 811 range" item is removed.
  - `peb_autosize` (`frame_worker` result): `tonnage_kg` is the designed steel (unchanged code: it sums
    `tonnage['kg']`), plus `secondary_by_others_kg` and the by-others records.
  - `scripts/peb_lever_study.py`: `GROUPS` has no `secondary`; `kgm2()` puts the purlins / girts in a separate
    `secondary_by_others` column (CSV, HTML table), not in the total. A published gold made before 2026-12 (its
    `secondary` group) is read the same way, so the gold and the re-sized variants compare on one basis. Older
    `study.json` files re-rendered with `--render` keep the totals they were written with.
  - `report_india` / `report_public` print no take-off of their own (they include `peb_report`).

## 3. Frame interaction unchanged

The purlin / girt / fly-brace positions still set the rafter and column LTB lengths (`cfg['flange_braces']`, D-T1,
`peb_levers` restraint sets) and their declared self-weight stays in the dead load. Only the statement that this
restraint is an assumption for the purlin / girt designer is new (report, `restraint_assumption` of each record).

## 4. Eave struts, collectors, declared struts

Unchanged: the hot-rolled eave struts and collectors (IS 800, the `bracing` group) and the declared `strut`
secondary members (`secondary_strut_checks`, lean-to columns, roof-girder chords) are designed as before.

## 5. The auto-sizer no longer runs the CFS engine

- `peb_autosize`: step 1 'secondary' is removed with `design_secondary`, `secondary_candidates`, `secondary_gold`,
  the CFS child worker (`SECONDARY_WORKER`), `CFS_PY` and `cfs_python()`. Nothing imports or executes the CFS engine
  or a job's `secondary/` scripts. `autosize()` still accepts `cfs_root`, `resize_secondary`, `secondary_cache`,
  `free_flange` and `extra_pv` (ignored; `cfs_root` is optional now), so callers do not break. Its result's
  `secondary` is `{design 'by others ...', records, kg}`.
- `scripts/peb_lever_study.py`: `--cfs-python` and `--cfs-root` are accepted and ignored with a deprecation note
  (`check_cfs_python` removed); the contract reports `options.cfs_python: false` and `purlins_girts: 'by_others'`;
  the on-disk secondary cache is gone. The `thin_purlins` lever is always `n/a` (kept in the variant order so older
  studies render), so the last compliant cumulative step of IN_Ex1 is now `cum:sway_H150_dado`. The market bundle no
  longer sets `purlin_free_flange`.
- `scripts/peb_lever_jobs.py`: the `secondary` entries of the job specs and the template are removed (a spec that
  still has one is accepted). `scripts/peb_lever_infer.py` no longer asks for a `secondary/*.py` script or the frame
  spacing.
- `peb_levers`: the `purlins` ('IS811_Fy240' | 'thin_G350') and `purlin_free_flange` switches are still accepted
  (old cfgs do not raise `LeverError`) and have no effect; `describe()` labels a non-default value "no effect",
  `is_default()` ignores them, and the market-practice bundle drops `purlin_free_flange`.

## 6. Docs

`contract/AGENT_START.md` (the `peb_secondary` contract, the `peb_rules` list), `docs/PEB_LIMITATIONS.md` (restraints,
tonnage, the IS 801 rows, D-T5) and a superseded note in `docs/PEB_TAPERED_SCOPE.md` 5.5.

## Tests

- New `tests/test_purlins_by_others_2026_12.py` (13 tests): the record shape; a legacy record with CFS rows and a
  missing result file (the file is never opened); the records in `secondary_by_others`, not in the designed records;
  status neutrality (the same `design_status` reasons with and without them, where the old placement added open
  reasons); the take-off separation (designed kg/m2 excludes the nominal line), the BOM, the report (by-others
  section, restraint assumption, designed total, an old package), D-T5, the standards table, the premium note; the
  purlin switches are no-ops; the study's kg/m2; and the auto-sizer with every old secondary argument set and
  `subprocess.run` / `Popen` / `run_child` made to fail: no child process starts and the job's `secondary/` script is
  never run.
- Updated: `test_peb_2026_10` (tonnage), `test_peb_levers_2026_10` (compliant alias), `test_peb_levers_second_wave`
  (short ladder; the CFS-worker tests removed), `test_peb_lever_third_wave` (inference without a secondary script,
  the contract, the CFS-interpreter tests replaced by a check that the hooks are gone).
- An end-to-end run of the mini PEB portal with one legacy and one new `peb_secondary` record: no PEB errors, the
  designed total without the 700 kg nominal line, no status reason about the purlins / girts, the report section and
  the BOM as above, no "IS 801" / "CFS" in the report.

## Open

- The PEB gold job folders (outside this repo) still hold their `secondary/secondary_is801.py` scripts and CFS
  results; the engine no longer runs or reads them. Their published packages keep the old `secondary` group until
  they are re-run.
- The lever study's published numbers (CHANGES_2026-10-peb-variations.md) included CFS-resized purlins and a
  `thin_purlins` lever; they are not re-run here.
