# IS 800:2026 clause labels and ordinary-frame scope (S13–S15, R6)

December 2026. Phase 3 of the IS 800:2026 fix, stacked on phase 2.

## Problem

Many checks on the 2026 path still cited IS 800:2007 clause numbers. Examples:
- Section 12 brace tension share, block shear, net rupture and gusset buckling.
- Bolts and welds (Section 10).
- Column splices.
- The panel zone.
- The truss knee rows.

The Section 18 package put every such label into an open `fourth_revision_detail_review` row, which kept every 2026 job partial. Ordinary frames (OMF, OCBF) also carried a permanently open `ordinary_is18168_scope` row.

## Changes

- **`is800_edition.translate_clause` / `translate_clauses`.** This is a table of 2007 clause numbers whose 2026 text was compared against the IS 800:2026 corpus and found to carry the same rule, renumbered:

  | 2007 | 2026 |
  |---|---|
  | 6.2, 6.3.x, 6.4.x (tension, block shear) | 13.2, 13.3.x, 13.4.x |
  | 7.3.4.1 | 14.3.4.1 |
  | 8.4.2 | 15.4.2 |
  | 9.3.1.2 | 16.3.1.2 |
  | 10.2.x, 10.3.x, 10.4.x (fasteners, bearing and friction grip bolts) | 17.2.x, 17.3.x, 17.4.x |
  | 10.5.7, 10.5.7.1.x, 10.5.10.x (weld design stresses) | 17.5.7, 17.5.7.1, 17.5.10.x |
  | 10.6, 10.7 | 17.6, 17.7 |
  | 12.2.3, 12.4.1–12.4.3, 12.5.2.x | 18.2.3, 18.4.1–18.4.3, 18.5.2.x |
  | 12.7.2.3, 12.7.2.5, 12.7.3.x | 18.7.2.3, 18.7.2.5, 18.7.3.x |
  | 12.8.2.4 | 18.8.2.4 |
  | 12.10.2.1–12.10.2.5 (OMF connections) | 18.10.4.1(a)–(e) |
  | 12.11.2.3, 12.11.2.4 (panel zone) | 18.11.2.3, 18.11.2.4 |
  | SCBF connections 12.8.3.1–12.8.3.4 (2026 has no 18.8.3) | IS 18168:2023 10.4.1, 10.4.1, 10.4.3(a), 10.4.2 / 10.4.4 |

  - A label is translated only when every clause number in it maps.
  - Anything else keeps its 2007 label and stays in the fourth-revision review. An example is the 2007 LTB 8.2.2, which 2026 rewrote rather than renumbered.
  - Only label keys (`clause`, `limit_state`, `cited`) are changed. Cites, notes and reasons are left as written.
- **Section 18 checks** (`_section18_sources`) translate their rows before listing what stays open.
- **The design pipeline** translates the whole calc package on the 2026 path. This covers connections, splices, truss knees, bases and member records.
- **Column splice label** (gravity columns): "(member forces)" moved from the clause into the cite so the whole label translates.
- **Owner ruling R6.** `ordinary_is18168_scope` is now a passing row: ordinary frames are designed to IS 800:2026 Section 18 only, and the IS 18168 system provisions apply to SMF, SCBF and EBF (18.1.2).

## Effect (gold Ex1/Ex2 cfgs run on 2026)

- No 2007 label remains in the Section 18 package.
- Ex1's open Section 18 rows fall from 212 to 62.

## Tests

- `tests/test_is800_2026_labels.py`: 22 tests.
- Full suite: 1539 passed, 2 skipped.
