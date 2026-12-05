# IS 800:2026 moment gradient (Table 14), Table 19 Cm and crane + earthquake combinations

December 2026. Phase 1 of the IS 800:2026 fix scope. The owner rulings it applies are R1, R2, R4 and S11.

## Lateral-torsional buckling (15.2.2, Table 14)

Before this change, the 2026 member check used the moment-gradient parameter fm only in one case: the member had end moments only and was unbraced over its full length. Every other member was treated as if under uniform moment. A midspan restraint could therefore lower the computed capacity.

- **Table 14 rows.** `table14_factors` implements all eight rows (fm and kc), including Note 2.
  - Rows 2 to 8 are selected from the moment diagram over the restrained segment.
  - Ruling R2: a diagram that matches no single row takes the lower fm and the higher kc of the rows that bound it. Two examples are unequal hogging ends, and an undeclared load type (distributed or point).
- **Annex E c1.** Ruling R1: McrLT uses the Annex E c1 for the actual diagram (Table 40; same values as 2007 Table 42).
  - Table 40 gives c1 for linear diagrams, the simply supported UDL and central point load, and the fixed-end UDL and point load.
  - Any other diagram takes c1 = 1.0.
- **Diagram of each restrained segment** (`major_diagrams`, `ltb_segment_capacity`):
  - A declared free moment fixes the parabola.
  - Beams carry only in-span extremes. Each interior extreme rebuilds a parabola. A shear equal to the end-moment gradient means a linear diagram. Anything else is bounded between the linear diagram and the fullest admissible parabola (R2).
  - If the restrained length equals the member length, the whole diagram is used.
  - If L / LLT is a whole number, equal segments are used.
  - Otherwise every window of length LLT along the member is evaluated, which bounds the unknown restraint positions.
  - If the restrained length is longer than the element, `member['ltb_segment_diagrams']` supplies the chain diagram (used by phase 2). Without it, fm = c1 = 1.0.
  - The governing segment's ratio M_segment / Md_segment sets the LTB resistance against the member's peak moment.
- **Declared values.** A declared `fm` or `c1` on the member overrides the computed one.
- **Check records** now include fm, kc, c1, the Table 14 row and ratio, the segment basis, Mcr and any note.

## Table 19 Cm in the 16.3 interaction

Cmy, Cmz and CmLT were fixed at 1.0 (0.9 under sway). They are now taken from the diagrams:
- Cmz and Cmy use the uniform-loading column of Table 19. The values match 2007 Table 18, through the shared `cm_factor` and `cm_factor_span_load`.
- CmLT uses the governing restrained segment.
- The sway note still sets 0.9, or the row value where that is higher.

## 15.2.2.2 simplified method

`ltb_simplified` implements λLTc = kc·βc·λc,z for doubly and monosymmetric I sections. It is a standalone function; the main method stays the default.

## Crane + earthquake (Table 4 row v)

On the 2026 edition, the earthquake rows no longer use the 2007 pair 1.05CL + 0.6EL / 0.53CL + 1.2EL. That split now belongs only to wind rows ii and iii. Ruling R4 adds 1.2DL + 1.2CL + 1.2EL with the crane leading and other imposed loads omitted. The existing 1.2DL + 1.2LL + 1.2EL row covers the imposed-load-leading case. Rows under 2007 and the wind rows are unchanged.

## Deliverable joint moment (S11)

On 2026 rigid OMF joints, the PEB "deliverable" option had applied 1.2 twice, in `design_pipeline` and again in `india_is800_s12` (18.10.4.1). The lever now passes the moment itself and its own factor, so the factor is applied once.

## Reports

- On the 2026 path, the PEB ruling text D-T1 and the station-check paragraph cite 15.2.2 with Table 14 fm and Annex E c1, and 16.3 with Table 19.
- The 2007 text is unchanged.

## Tests

- New test files:
  - `tests/test_is800_2026_moment_gradient.py`: 36 tests covering every Table 14 row, the boundaries, Note 2, R2 bounds, restraint monotonicity, a golden hand calculation, Table 19 parity with 2007 and the simplified method.
  - `tests/test_is800_2026_crane_eq_combos.py`: 3 tests.
- One S11 test added to `tests/test_is800_2026_seismic.py`.
- Full suite: 1509 passed, 2 skipped. Baseline on `origin/main`: 1469 passed, 2 skipped.
