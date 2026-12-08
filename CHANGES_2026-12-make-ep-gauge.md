# Sizer: end plates at the declared gauge (2026-12)

`peb_autosize.make_ep` builds a joint's end plate from the sizer's joint parameters. It dropped the joint spec's
declared gauge (`gauge_mm`) unless `gauge_fixed` was set and used the bolt-size default (120 for M30 and above, 110
below). The engine checks the strip geometry at the declared gauge (`peb_checks.end_plate_geometry_limits`, PR #59),
so a knee the sizer moved from M30 to M24 under a declared 120 mm gauge carried lv 45 where the engine takes 49, and
the design of record noted "declared end-plate strip geometry more favourable than ..." on the sizer's own joints.

- `make_ep` passes the declared gauge whenever the spec has one; the bolt-size default applies only when it has none.
- `ep_dict` rounds be down and lv up to 0.1 mm (`_floor1`, `_ceil1`), so a ratio pitch on a 0.05 edge (80.85) is
  never written wider than the rows allow (it was rounded to 80.9 and replaced by the engine).

The sizer's local joint checks already took the engine's derived values (`checked_end_plate`), so no sizing result
changes: only the typed values now match what the engine checks.

Evidence (frame worker, this branch):
- Gemini's optimised warehouse1, Ex2, Ex3 and Ex4: geometry notes 2 / 204 / 2 / 68 -> 0; every D/C value identical
  (4224 / 18054 / 4522 / 7345) and kg/m2 unchanged (26.33 / 31.14 / 41.67 / 41.33).
- PEB golds Ex1-Ex5: 41,209 D/C values identical to main, no geometry notes.
- Tests: `tests/test_make_ep_gauge_2026_12.py` (7); full suite 1650 passed, 1 skipped.
