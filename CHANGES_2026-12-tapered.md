# IS 800:2026 tapered (stepped) PEB members and the 15.2.1.1(a) slender-web method

December 2026. Phase 2 of the IS 800:2026 fix scope, stacked on phase 1 (moment gradient). It applies owner rulings D-T1 and R3.

## Before

On the 2026 path, any stepped element of a web-tapered member (`buckling_section` declared and different from the element's own section) was refused with "separate fourth-revision analysis". The refusal happened in `india_is800_2026.member_check` and in the Section 18 column check (`india_is800_s12`). No PEB frame could reach a 2026 result.

## What changed

- **Tapered elements are evaluated** (`tapered_buckling`, ruling D-T1 / R3):
  - Each D-T1 station element is checked with its own section.
  - In-plane (z-axis) column buckling uses the member's governing `buckling_section`. Its Pd is scaled to the element by area.
  - Out-of-plane (y-axis) buckling uses the element itself between restraints.
  - The result carries a D-T1 flag: IS 800:2026 has no clause for nonprismatic stability.
  - The same function is used by the Section 18 column strength check in place of the refusal.
- **Table 14 fm and Annex E c1 from the chain diagram:**
  - `peb_levers.segment_diagram_map` gives the moment points along the member chain over each restrained segment, for each combination and for sagging and hogging. The data comes from the element records.
  - `design_pipeline` stores this map on each 2026 member as `ltb_segment_diagrams`.
  - `segment_candidates` recognises a linear or parabolic segment (within 10 %). Shapes outside Table 14 take fm = c1 = 1.0 and are flagged.
  - Where several candidate diagrams exist, the lowest Md governs, and it is checked against the element's own moment.
- **15.2.1.1(a) when the web buckles in shear:**
  - On I sections whose web is shear-buckling (d/tw > 67ε, unstiffened), the flanges resist the moment and axial force: Mfd = bf·tf·(d − tf)·fy/γm0, with the flange element class.
  - The web resists shear only, by the 15.4.2.2(a) post-critical method (τb recorded).
  - Before this change, the 2026 path refused such members. That held the PEB rafters and columns of Ex1 at stocky webs.
  - **Assumption (flagged).** 15.4.2.2(a) requires transverse stiffeners at the supports.
    - On a member with a `buckling_section` (a PEB tapered member), the knee and apex end plates and knee stiffeners are taken as those stiffeners, and every such result carries a flag asking for confirmation on the connection drawings.
    - On a prismatic member, `support_stiffeners: true` must be declared, otherwise the member stays open with the reason given.
    - A declared value always governs.

## Tests

- `tests/test_is800_2026_tapered.py`: 8 tests:
  - the tapered element is evaluated (with its buckling section);
  - chain-diagram fm and c1;
  - parabola recognition;
  - a shape outside the table;
  - segment points along the chain;
  - the Section 18 tapered column strength check;
  - the slender-web flanges-only method;
  - the stiffener requirement for a prismatic slender web.
