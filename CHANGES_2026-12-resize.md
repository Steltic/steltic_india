# IS 800:2026 re-size of the PEB golds: sizer class screen and the two seismic routes

December 2026. Stacked on phase 4 (`fix/is800-2026-section18`). The branch also carries the purlin and girt change (`feat/purlins-girts-by-others`, PR #46), because the re-size needs both.

The owner asked for each PEB gold (Ex1–Ex5) to be re-sized under IS 800:2026 on both seismic routes. The owner then picks a route per job from the kg/m² comparison:

- **NDF** (18.3.5, R 1.5): no 18.4–18.12 class or material rules. The 18.13 conditions (single storey, regular, height/span < 1, height/width ≤ 1, full-strength connections) are declared per job in `scripts/peb_resize_2026.py`.
- **OMF/SMF** (ductile): 18.10.3 requires OMF members to be plastic or compact. 18.11.3.1 and 18.8.4.1 require SMF members and SCBF columns to be plastic. 18.11.1 requires E250 B0 for SMF.

Results are in `IS800-2026-R1/RESULTS-IS800-2026-resize-Ex1-Ex5.md`.

## Sizer (`steel_engine/peb_autosize.py`)

- **`route_2026(spec, route)`** gives the overrides, cfg patch, rules and waivers of a route:
  - NDF: R 1.5 in both directions, system NDF, and the 18.13 declaration.
  - Ductile: E250 B0 for SMRF jobs.
- **2026 class screen.** `LocalModel` reads the Section 18 class rows of the last full run (`CLASS26_ROWS`). It refuses a candidate section whose class falls short. Each element is classed in its own section (the section at the element's mid-length on a tapered member), using that element's earthquake records with concurrent N, Mz and My. This is the full run's rule (`india_is800_s12._seismic_class_2026`).
- **Repair of an infeasible start.**
  - A geometry failure keeps a numeric violation: 100 per failing group, plus the distance from the required class (the plate ratios over the limits), plus the d/tw or flange excess. A thicker web that comes closer to compact therefore counts as progress.
  - Rules the plate ratios do not measure (tf < tw, minimum web, fabrication range, base fit) take the full half-group penalty.
- **`compact_start`.** Before the descent, each class-screened welded or tapered member gets the lightest tw/tf raise, at the gold depths and flange width, that meets the screen. The descent then also moves depths and widths.
- **14.4.3 anchors** (`raise_anchor_minimum`). A slab base that transfers earthquake forces gets at least 6 anchors.
- **Secondary struts.** `declare_strut_support_stiffeners` declares 15.4.2.2(a) support stiffeners on welded secondary struts, such as the gable rafter that acts as the roof-girder chord.
- **Catalogue members** (`reselect_catalogue`). A failing brace, strut or CHS column is re-picked as the lightest section in its family that does not lose area or r_min, passing every element at D/C ≤ 0.95.
- **Base re-detail.** Bases that no longer work under the re-sized columns are re-detailed. The changes are written to the cfg (`peb_levers_plan_widened`) and listed in the results:
  - **Shear key** (`widen_for_key`). The 18.12.2 base shear (case shear or 1.2 Vd) of a minor-axis SFRS base can need more key than the declared plate allows (key b ≤ the smaller plan side). The concrete grade under the key rises first (IS 456, up to M50). Then the smaller side widens in 20 mm steps, up to square.
  - **Slab plates** (`widen_for_plate`). When no plate thickness and anchor diameter pass, both plan sides grow in 20 mm steps, up to 200 mm. Plate bearing already includes the engine's concrete grade rule, below.
  - **Stiffened fixed bases.** The plate, gussets and anchors stay as declared. When bearing still fails at M50 under the 18.12.1 capacity moment of the candidate column, the plan grows (`stiffened_plans`): L and B each by up to 400 mm in 20 mm steps, smallest plate area first. The sizer's margin applies to the bearing rows only (`stiffened_base_ok`).
    - The plate may also thicken by up to four IS plate sizes where the plan alone fails on a plate row (`stiffened_search`).
    - Where no plan passes, the candidate fails, graded by the bearing excess at the declared plan. The capacity moment follows the column, so this moves the descent to a column the base can carry. Before, a soft failure let the descent run on to columns no base could take (Ex4: the base section grew to WI470X240X22X20, a 1210 kNm capacity moment, and every full run failed at the base).
    - The cases of a slot's bases are de-duplicated and taken heaviest first (`worst_first`), so a failing plan fails on its first calls.
    - A wider plate alone can fail: on Ex4 the 70 mm plate's cantilever beyond the column flange fails plate thickness from about B 700. A longer plate adds lever arm to the bearing block. So both sides are searched together; on Ex4 the fixed bases go from 1100 × 500 to about 1300 × 600 at the sizer's margin.
  - **Sizer margin on bearing.** The engine's grade rule stops at the lowest grade where bearing passes, so bearing comes back at D/C close to 1. Against a sizer margin below 1, every base then failed locally. The sizer now passes its margin to the rule (`fck_bearing_target`), so the grade is raised until bearing is within the margin.
- **Base clear height** (`declare_base_clear_height`, rule `_base_hc_mm`). On the 2026 path the IS 18168 base shear needs a declared Hc for an SFRS base under a subdivided column: 9.3 for a fixed base (2.2 Ry Mpc / Hc) and 9.4 for a pinned one (1.1 Ry Mpc / Hc). The SMRF golds Ex2 and Ex4 declare none, so every candidate failed "Declare the column base clear height Hc_mm". On the ductile route the driver declares the column height less the rafter depth above it:
  - Ex4 fixed bases: 9 900 mm (eave 10 500 − knee 600).
  - Ex2 fixed bases: 12 400 mm (eave 13 000 − knee 600).
  - Ex2 SCBF ridge-line columns on pinned bases: 14 900 mm (apex 15 400 − RAF_S 500).

  These are reported as declarations for the owner to confirm.
- **Waivers.** The pass criterion is still `design_status` with no blocking reason. Three kinds of reason are waived and reported separately:
  - Edition notes: the open fourth-revision review row, and the 14.1.2.1 print note.
  - Declarations the sizer cannot make: capacity-design rows that were not evaluated, and connection rows that were not evaluated.
  - Re-detail items for the fabricator's connection design: catalogue member connections, beam-end shear connections, and beam-end bolt slip.

## Engine: base concrete grade rule (`india_connections.base_plate_design_biaxial`)

Owner instruction (Dec 2026): the concrete bearing strength may be increased, and the rule belongs in the engine.

- When a plate bearing row (14.4.1, or 7.4.1 on the 2007 path) fails at the declared `fck_MPa`, the base is checked again at the next IS 456 grades, up to M50. The lowest grade at which every bearing row passes is taken.
- The base row reports `fck_required_MPa` and `fck_declared_MPa`, with a `concrete_grade` row: a requirement on the foundation design. A declared grout is raised with the concrete.
- `fck_bearing_target` (a function argument, used by the sizer): the grade is raised until bearing is at D/C ≤ the target instead of 1.
- `base_concrete_upgrade: false` (cfg), or `fck_upgrade: false` on a base, checks the declared grade only. `base_fck_max_MPa` or `fck_max_MPa` sets a different maximum.
- Tests: `tests/test_base_concrete_grade_2026_12.py`. Documented in `contract/IS800_2026.md`.

## Also merged from phase 4 (#49)

The NDF knee fix: on a frame without Section 18 moment-frame connection rows, the rafter's rigid end at a PEB knee is the knee's end-plate joint, not the default beam-end shear tab.

## Driver (`scripts/peb_resize_2026.py`)

`--jobs-root --work [--job ...] [--routes 2007,ndf,ductile] [--max-runs 8]`. The `2007` route re-sizes the same job under IS 800:2007 with the same engine and sizer (the gold's declared systems and R, no 2026 rule), so the comparison is not against a gold sized by an older engine. Ex5 is sized as Ex1 plus PV, strengthening only (floor). It writes `resize_2026.json` and `resize_2026.md`. Each passing row lists its re-detail items, declarations, anchors raised, base plans widened and concrete grades raised.

## Reading of Table 2 that drives the ductile route

The 2026 Table 2 web rows (with Note 5 r1 and r2) are implemented in `india_is800_2026.section_class` with r1 taken from the **elastic** stress distribution. So any compressed web at an element end with a small earthquake moment (a pinned base, an inflection point) classes close to uniform compression. Compact then needs d/tw ≤ 33ε, about 28 at E350.

That reading sets the compact webs of the ductile route. Note 5 defines r1 as the depth under compression over the overall depth, and r2 as a ratio of stresses. It does not say on which distribution, elastic or plastic, the depth under compression is taken:

- **Elastic (the engine).** Note 5 introduces both as stress ratios, which points to a stress distribution. It is the conservative reading.
- **Plastic.** With a small axial force r1 ≈ 0.5, so the same IS 800 formula gives compact 182ε / (6.53 × 0.5 − 1) ≈ 80ε, about 68 at E350. This is an interpretation by analogy with Eurocode 3, which uses the plastic depth for Classes 1 and 2. IS 800 does not state it, and the limits stay IS 800's own.

This is listed as an open owner ruling (or a question for BIS). The sizer follows the engine as it is.

## Tests

- `tests/test_resize_2026.py`: 14 tests.
- `tests/test_base_concrete_grade_2026_12.py`: 5 tests.
