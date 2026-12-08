# Engine fix 2026-12: IS 800:2026 18.13.3 connections on the hot-rolled NDF route

Found in the review of Gemini's Ex7 and Ex8, which were designed on the industrial NDF route (18.3.5 / 18.13,
R = 1.5). On that route a hot-rolled frame's connections were never checked against 18.13.3:

> Connections in lateral force resisting systems to resist earthquake shall be designed for full member capacity
> except those in earthquake zone V, where the connections shall be designed for 50 percent extra force.

Before this fix, `section12_checks` returned the NDF qualification rows (18.3.5 / 18.13.1 / 18.13.2) and the 14.4
column bases only. The engine read the declared `ndf.connection_strength_ratio` but checked no joint: on Ex8, 26
moment joints showed as "not evaluated" once the rows existed. A further gap: `section12_cfg` and
`peb_autosize.s12_cfg` dropped a top-level `cfg['ndf']`. A job that declared `ndf` at the top level, as the cfg
template does, got "not evaluated" NDF qualification rows unless it also copied the block into `section12_inputs`.

## What changed

1. **Moment joints** (`india_is800_s12.ndf_joint_checks`, called from the NDF branch of `section12_checks`).
   - **Moment.** Every moment joint of a non-PEB NDF frame gets `ndf_connection_moment`: demand 1.2 Mp of the beam
     at the joint (owner ruling D-T7, as for the PEB knees), ×1.5 in Zone V. It is checked against the joint's
     designed moment capacity (end plate, cover plate or CJP, from `india_connection_design.beam_column_connection`).
   - **Shear.** `ndf_connection_shear` checks the 1.2DL+0.5LL shear + 2 Mdem / L' against the fin-plate capacity.
   - **Undeclared joints.** A joint with no declared capacity is "not evaluated" with the reason, never passed.
   - **PEB jobs** are skipped: `peb_checks` already designs their knees, apexes and splices at D-T7
     (`model_data['peb_job']`, set by `design_pipeline`).
   - **Row ids** contain `connection_moment` / `connection_shear`, so `hr_autosize` treats them as connection rows:
     a failing joint steps up its cover plate or shear plate (`joint_bumps`), not the beam. Upsizing the beam would
     raise the 1.2 Mp demand with it; the first Ex8 sizer run cycled for that reason.
2. **Brace end connections.**
   - **Demand** (`brace_connection_force` / `brace_connection_checks`): on `"NDF"` the demand is the brace's full
     member capacity fy Ag / γm0 (6.2), ×1.5 in Zone V, cited to 18.13.3. The NDF branch of `section12_checks` now
     runs these rows for every brace.
   - **Crash fix.** The `"NDF"` system string used to raise `KeyError` in the clause map; it stopped the Ex7 sizer.
   - **Ductile-only rows not applied.** The 18.7.3.3 / IS 18168 10.4.3 brace-end moment and rotation rows belong to
     ductile braces and are no longer applied on NDF. They had held the Ex7 sizer open on "not evaluated" rotation
     rows.
3. **Top-level `ndf` passed through.** `design_pipeline.section12_cfg` and `peb_autosize.s12_cfg` now carry a
   top-level `cfg['ndf']` into the Section 12 config. An explicit `section12_inputs['ndf']` still wins.

## Effect

- **PEB jobs:** unchanged.
- **Ductile routes (OMF / SMF / OCBF / SCBF / EBF):** unchanged.
- **Hot-rolled NDF jobs:** gain the 18.13.3 joint and brace-connection rows.
  - Ex7 at the gold sizes on NDF: 36 joint rows, worst D/C 0.87.
  - Ex8 at the gold sizes on NDF: 76 joint rows, worst D/C 0.87.
  - The Ex7 CHS127 / CHS152 brace gussets fail at the full brace capacity (D/C 1.57 / 1.89); the sizer re-details
    them.

## Tests

`tests/test_ndf_moment_joints_2026_12.py` (8 tests):
- moment and shear rows against the declared capacity;
- a weak joint fails, and an undeclared one is not evaluated;
- the Zone V factor, and PEB jobs skipped;
- the NDF section12 path carries the rows;
- a top-level `ndf` reaches section12, and `section12_inputs` wins;
- the NDF brace connection force is fy Ag / γm0 (×1.5 in Zone V) at 18.13.3;
- NDF braces have no ductile brace-end rows, while OCBF braces keep them.
- an NDF bolted brace end has no 18.4.1 critical-zone bolt row, while OCBF keeps it.

## Follow-up: NDF brace-end bolts (R5 Ex2)

The R5 Ex2 PEB rebuild on #62 left 24 rows open as "not evaluated". The cause was a 2026 brace end bolted with HSFG and no
`fully_tensioned` declaration, which was put through the 18.4.1 critical-zone bolt qualification. That rule belongs to the
dissipative zones of a ductile system. The NDF route (18.3.5 / 18.13) has no such zones, because its connections carry
the full member capacity (18.13.3). On NDF the row is now not applicable, with that reason. Ductile systems are
unchanged.
