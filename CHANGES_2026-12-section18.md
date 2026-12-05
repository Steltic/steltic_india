# IS 800:2026 Section 18: owner rulings S10, R5, R7 and provisions S3–S8

December 2026. Phase 4 of the IS 800:2026 fix, stacked on phase 3.

## Owner rulings

- **S10, 18.12.1 bases.**
  - The 1.2 Zp·fy capacity moment of a fixed SFRS base is paired with the earthquake combinations only. Before, it was paired with every case on the 2026 path, so the maximum gravity axial load met the capacity moment.
  - The 18.12.2 shear (case shear or 1.2 Vd, whichever is higher) still applies in every case, as the clause says.
- **R5, 18.10.4.2 OMF strong column / weak beam.**
  - The ratio passes at 1.0 (≥ instead of the engine's strict >).
  - Roof knees (no column above the joint) are exempt, as IS 18168 8.2.1 already treats roof joints.
- **R7, per-direction R.**
  - On the 2026 path each direction takes the 18.3 R of its own system (`system_x` / `system_y`).
  - A lower declared R (the 2007 Table 9 value carried in the PEB golds, e.g. OMRF 3.0) is superseded and reported.
  - `engine3d.india_seismic_params` uses the resolved per-direction values.
  - A declared V-bar_B (seismic_summary) computed with the superseded R is rescaled to the 18.3 R before the engine takes the larger of its own value and the declared one.
  - `R_declared_governs: true` keeps a declared lower R.

## Provisions

- **S3, 18.3.5 / 18.13 industrial NDF.** The open "industrial NDF" row is replaced by the conditions themselves:
  - single storey and regular configuration (18.13.1);
  - height / span < 1.0 (18.13.1);
  - height / width ≤ 1.0 (18.3.5);
  - connections for full member capacity, plus 50 % in Zone V (18.13.3).

  An NDF-only job now returns a supported result. OEBF stays open: 18.9.1 refers it to specialist literature.
- **S4, 18.10.2.** Where OMF beams of both plan directions frame into a shared column, both directions' beam plastic moments are applied together. They are shared between the columns at the joint and checked with the 16.3.1 conservative interaction, with Mp reduced for the 18.2.3 axial force. This is an engine method: the clause names none.
- **S5, 18.7.2.5 / 18.8.2.6 built-up braces.**
  - Element slenderness between tack fasteners must be ≤ 0.4 × the brace's governing slenderness.
  - Bolted connections are banned anywhere in SCBF braces, and within the middle quarter of OCBF braces.
- **S6, 18.8.4.2 SCBF column splices.** The splice must be within the middle third of the clear height, and its shear strength must be at least the nominal shear strength of the smaller section.
- **S7, 18.11.2.1 reduced beam sections.** The RBS flexural strength must be at least 0.8 Mp of the unreduced section, from a declared `Zp_mm3` or flange cut `c_mm`. Before, this was a no-op.
- **S8, two items:**
  - 18.11.3.3: the 2 % beam-flange restraint force is computed and checked against a declared `lateral_support_capacity_N`.
  - 18.5.1.2: without a declared cap, the 18.2.3 column force is capped by a conservative bound of the force the connecting members can transfer. At the column top and every joint of the column stack above, each beam delivers 1.2 × its nominal shear strength and each brace 1.2 × Ag·fy, taken wholly vertical.

## Tension members without connection geometry

On the 2026 path, any member in tension without declared `tension_inputs` was refused ("Net section and block-shear path required"). Under wind uplift that includes every PEB rafter and column, so no member of any PEB example was evaluated.

The member resistance is now the 13.2 gross-section yield, as on the 2007 path. A flag states that 13.3 rupture and 13.4 block shear are to be checked with the end connection. Declared but incomplete `tension_inputs` are still refused.

## Table 2 web stress under minor-axis moment (existing bug)

`india_is800_2026.section_class` took the minor-axis bending stress of an I-section web at the flange tip (b/2). An I-section web lies on the minor-axis neutral plane, so any minor-axis moment classed the web as uniformly compressed (r1 = 1.0) and usually slender.

The web fibres are now taken at tw/2 from the minor axis. A box's webs stay at b/2, and a channel still uses its full width.

This was found while tracing the Ex1 / Ex3 WI300 gable corner columns (D/C 1.37–1.48 under 2026 against 0.37–0.43 in the 2007 gold). It does not change those D/C values, and they are not an edition effect:

- The current engine gives 1.45 for the same Ex1 column under **2007** too.
- The gold force file has no in-span moments on these columns. The current engine applies the girt wind loads of both walls as in-span moments (minor-axis span moment about 34.6 kNm against the semi-compact Mdy ≈ 27.5 kNm).
- So the gold predates the span-moment loading, and these columns are under-sized for the biaxial girt loads under either edition.

## Found by the re-size (Dec 2026)

- **NDF bases.** An NDF-only job returned the 18.13 rows alone, so the 14.4 column bases were never checked (the connection rows read "column_base not declared"). The bases are now checked as non-SFRS bases: no 18.12 capacity moment or 1.2 Vd. A base whose column carries earthquake forces still needs the 14.4.3 six anchors.
- **Secondary struts and members** now pass a declared `support_stiffeners` to the 2026 check. Before, a slender-web secondary strut (the gable rafter acting as the roof-girder chord) could not be evaluated at all.
- **NDF rafter ends at a PEB knee.** On a frame without Section 18 moment-frame connection rows (NDF, or no seismic system), the rafter's rigid end at a PEB knee went to the gravity-beam branch. It was checked as the job's default beam-end shear tab: on the re-sized Ex1, D/C 2.36 on an 89 kN bolt group under the knee shear.
  - It is now recorded as the knee's end-plate joint. The moment is checked in `conn-peb-knee-*` (1.2 Mp of the face section, which covers the 18.13.3 full member capacity).
  - The shear is checked on the knee spec's declared `shear` bolt group under the V + N resultant, as the 18.10.4.1(d) row checks it on a moment frame. On Ex1 that is D/C 0.30.

## Tests

- `tests/test_is800_2026_section18.py`: 13 tests.
- `tests/test_peb_2026_10.py::test_ndf_rafter_knee_end_is_the_knee_joint_not_a_shear_tab`: the mini portal as an NDF frame.
- `test_normal_member_entry_and_legacy_replay` updated for the tension fallback.
- New cfg and member keys are documented in `contract/IS800_2026.md`.
